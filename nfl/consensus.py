"""No-vig market consensus scanner for NFL game and player prop lines."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from statistics import median

EXCHANGES = {"kalshi", "polymarket", "polymarket_us"}


def _finite(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def implied(odds):
    num = _finite(odds)
    if num is None or abs(num) < 100:
        raise ValueError("American odds must be at least +100 or at most -100.")
    return 100.0 / (num + 100.0) if num > 0 else -num / (-num + 100.0)


def decimal_odds(odds):
    num = _finite(odds)
    if num is None or abs(num) < 100:
        raise ValueError("American odds must be at least +100 or at most -100.")
    return 1.0 + num / 100.0 if num > 0 else 1.0 + 100.0 / -num


def no_vig(prob_a, prob_b):
    a, b = _finite(prob_a), _finite(prob_b)
    if a is None or b is None or a <= 0 or b <= 0:
        raise ValueError("Probabilities must be positive and finite.")
    total = a + b
    return a / total, b / total


def _is_stale(stamp, now, max_age_seconds=180):
    if not stamp:
        return True
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return True
        return (now - parsed).total_seconds() > max_age_seconds
    except ValueError:
        return True


def _pair_outcomes(market_key, outcomes):
    valid = [o for o in outcomes if isinstance(o, dict) and _finite(o.get("price")) is not None and abs(_finite(o.get("price"))) >= 100]
    pairs = []
    if market_key == "h2h":
        if len(valid) == 2 and valid[0].get("name") != valid[1].get("name"):
            a, b = valid[0], valid[1]
            pairs.append((("h2h", a["name"], None, None), a, ("h2h", b["name"], None, None), b))
    elif market_key == "spreads":
        used = set()
        for i, a in enumerate(valid):
            if i in used:
                continue
            pa = _finite(a.get("point"))
            if pa is None:
                continue
            for j in range(i + 1, len(valid)):
                if j in used:
                    continue
                b = valid[j]
                pb = _finite(b.get("point"))
                if pb is None or a.get("name") == b.get("name"):
                    continue
                if abs(pa + pb) < 1e-6:
                    used.update((i, j))
                    pairs.append((("spreads", a["name"], pa, None), a, ("spreads", b["name"], pb, None), b))
                    break
    elif market_key == "totals" or market_key.startswith("player_"):
        is_prop = market_key.startswith("player_")
        by_group = {}
        for o in valid:
            pt = _finite(o.get("point"))
            if pt is None:
                continue
            player = (o.get("description") or o.get("player")) if is_prop else None
            if is_prop and not player:
                continue
            by_group.setdefault((pt, player), {})[str(o.get("name", "")).lower()] = o
        for (pt, player), sides in by_group.items():
            if "over" in sides and "under" in sides:
                pairs.append((
                    (market_key, "Over", pt, player), sides["over"],
                    (market_key, "Under", pt, player), sides["under"],
                ))
    return pairs


def _selection_key(market_key, outcome):
    name = outcome.get("name")
    pt = _finite(outcome.get("point"))
    if market_key == "h2h":
        return ("h2h", name, None, None)
    if market_key == "spreads":
        return ("spreads", name, pt, None) if pt is not None else None
    if market_key == "totals" or market_key.startswith("player_"):
        if pt is None:
            return None
        is_prop = market_key.startswith("player_")
        player = (outcome.get("description") or outcome.get("player")) if is_prop else None
        if is_prop and not player:
            return None
        side = "Over" if str(name).lower() == "over" else "Under" if str(name).lower() == "under" else name
        return (market_key, side, pt, player)
    return None


def _label(market_key, name, point, player):
    if market_key == "h2h":
        return str(name)
    if market_key == "spreads":
        sign = "+" if point > 0 else ""
        return f"{name} {sign}{point:g}"
    if market_key == "totals":
        return f"{name} {point:g}"
    return f"{player} {name} {point:g}"


def scan_events(events, target="hardrockbet_fl", min_books=2, ev_threshold=0.02, now=None):
    """Compare target sportsbook quotes against peer sportsbook no-vig consensus across Odds API events."""
    now = now or datetime.now(timezone.utc)
    all_rows = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        event_id = event.get("id")
        matchup = f"{event.get('away_team', '')} at {event.get('home_team', '')}".strip()
        peer_probs = {}
        target_outcomes = []
        for book in event.get("bookmakers") or []:
            book_key = book.get("key")
            if not book_key or book_key in EXCHANGES:
                continue
            for market in book.get("markets") or []:
                market_key = market.get("key")
                stamp = market.get("last_update") or book.get("last_update")
                if _is_stale(stamp, now):
                    continue
                outcomes = market.get("outcomes") or []
                if book_key == target:
                    for o in outcomes:
                        price = _finite(o.get("price"))
                        if price is None or abs(price) < 100:
                            continue
                        key = _selection_key(market_key, o)
                        if key is not None:
                            target_outcomes.append((key, price))
                    continue
                for key_a, out_a, key_b, out_b in _pair_outcomes(market_key, outcomes):
                    fair_a, fair_b = no_vig(implied(out_a["price"]), implied(out_b["price"]))
                    peer_probs.setdefault(key_a, []).append((book_key, fair_a))
                    peer_probs.setdefault(key_b, []).append((book_key, fair_b))
        seen_target = set()
        for key, target_price in target_outcomes:
            if key in seen_target:
                continue
            seen_target.add(key)
            by_book = {bk: prob for bk, prob in peer_probs.get(key, [])}
            if len(by_book) < min_books:
                continue
            fair = median(by_book.values())
            dec = decimal_odds(target_price)
            ev = fair * (dec - 1.0) - (1.0 - fair)
            market_key, name, point, player = key
            is_int = point is not None and float(point).is_integer()
            all_rows.append({
                "eventId": event_id,
                "matchup": matchup,
                "market": market_key,
                "selection": _label(market_key, name, point, player),
                "name": name,
                "player": player,
                "point": point,
                "targetBook": target,
                "targetPrice": target_price,
                "fairProbability": fair,
                "impliedProbability": implied(target_price),
                "ev": ev,
                "flag": ev >= ev_threshold,
                "booksUsed": sorted(by_book),
                "bookCount": len(by_book),
                "warning": "Integer line: push probability is ignored in two-way EV." if is_int else None,
            })
    all_rows.sort(key=lambda item: item["ev"], reverse=True)
    return all_rows
