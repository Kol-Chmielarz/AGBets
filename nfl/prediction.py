"""Free, read-only Kalshi NFL game-winner market snapshots (KXNFLGAME)."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

BASE = "https://external-api.kalshi.com/trade-api/v2"
ET = ZoneInfo("America/New_York")
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
KALSHI_CODES = {
    "ARI", "ATL", "BAL", "BUF", "CAR", "CHI", "CIN", "CLE",
    "DAL", "DEN", "DET", "GB", "HOU", "IND", "JAC", "KC",
    "LAC", "LAR", "LV", "MIA", "MIN", "NE", "NO", "NYG",
    "NYJ", "PHI", "PIT", "SEA", "SF", "TB", "TEN", "WAS",
}
ESPN_ALIASES = {"JAX": "JAC", "WSH": "WAS", "LA": "LAR"}


def _value(raw):
    if raw is None or isinstance(raw, bool):
        return None
    try:
        result = float(raw)
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError):
        return None


def _price(raw):
    result = _value(raw)
    return result if result is not None and 0 <= result <= 1 else None


def _timestamp(raw):
    try:
        result = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return result if result.tzinfo else None
    except ValueError:
        return None


def _team_code(abbr):
    code = ESPN_ALIASES.get(str(abbr or "").upper(), str(abbr or "").upper())
    return code if code in KALSHI_CODES else None


def event_identity(event):
    start = _timestamp((event or {}).get("date"))
    home = _team_code(((event or {}).get("home") or {}).get("abbreviation"))
    away = _team_code(((event or {}).get("away") or {}).get("abbreviation"))
    if not start or not home or not away or home == away:
        return None
    day = start.astimezone(ET).date()
    stamp = f"{day.year % 100:02d}{MONTHS[day.month - 1]}{day.day:02d}"
    return f"KXNFLGAME-{stamp}{away}{home}", {away, home}


class PredictionService:
    def __init__(self, cache):
        self.cache = cache

    def for_game(self, event):
        result = {
            "configured": True,
            "source": "Kalshi public API",
            "contracts": [],
            "sources": [],
            "warnings": [],
            "message": "Free NFL game-winner contract snapshots, cached for 60 seconds. Ask prices exclude fees and may move; verify settlement rules and liquidity.",
        }
        identity = event_identity(event)
        if not identity:
            result["warnings"].append("No verified Kalshi NFL identity for this game; no contracts were matched.")
            return result
        if (event or {}).get("status_state") == "post" or (event or {}).get("completed") is True:
            result["message"] = "This game has finished; current purchase prices are withheld."
            return result
        event_ticker, teams = identity
        result["eventTicker"] = event_ticker
        markets = []
        cursor, cursors = "", set()
        for page in range(4):
            params = {"event_ticker": event_ticker, "status": "open", "limit": 200}
            if cursor:
                params["cursor"] = cursor
            url = BASE + "/markets?" + urlencode(params)
            envelope = self.cache.fetch_json(url, "Kalshi public markets", ttl=60)
            meta = dict(envelope.get("meta") or {})
            result["sources"].append(meta)
            if meta.get("stale") or meta.get("error"):
                result["warnings"].append("Kalshi data is stale or unavailable; purchase quotes are withheld.")
                return result
            data = envelope.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("markets"), list):
                result["warnings"].append("Kalshi returned an unexpected response; no prices are shown.")
                return result
            markets.extend((m, meta.get("fetched_at")) for m in data["markets"] if isinstance(m, dict))
            cursor = data.get("cursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors or page == 3:
                result["warnings"].append("Kalshi pagination was incomplete; matching is unverified and prices are withheld.")
                return result
            cursors.add(cursor)
        matched = {}
        now = datetime.now(timezone.utc)
        for market, observed in markets:
            if market.get("event_ticker") != event_ticker:
                continue
            ticker = market.get("ticker", "")
            if ticker not in {f"{event_ticker}-{team}" for team in teams}:
                result["warnings"].append("Unexpected contract identity for the matched event; prices are withheld.")
                return result
            if ticker in matched:
                result["warnings"].append("Duplicate contract identity makes this response ambiguous; prices are withheld.")
                return result
            matched[ticker] = None
            opened, closed = _timestamp(market.get("open_time")), _timestamp(market.get("close_time"))
            if (market.get("status") != "active" or market.get("result") or
                    market.get("market_type") != "binary" or
                    (opened and opened > now) or (closed and closed <= now)):
                continue
            yes = _price(market.get("yes_ask_dollars"))
            no = _price(market.get("no_ask_dollars"))
            yes_size = _value(market.get("yes_ask_size_fp"))
            no_size = _value(market.get("yes_bid_size_fp"))
            if yes is None or yes <= 0 or yes_size == 0:
                yes = None
            if no is None or no <= 0 or no_size == 0:
                no = None
            volume = _value(market.get("volume_fp"))
            last = _price(market.get("last_price_dollars")) if volume != 0 else None
            matched[ticker] = {
                "title": market.get("title") or market.get("yes_sub_title") or ticker,
                "subtitle": market.get("yes_sub_title"),
                "ticker": ticker,
                "eventTicker": event_ticker,
                "yesAsk": yes,
                "noAsk": no,
                "yesAskSize": yes_size,
                "noAskSize": no_size,
                "lastPrice": last,
                "volume": volume,
                "openInterest": _value(market.get("open_interest_fp")),
                "closeTime": market.get("close_time"),
                "updatedAt": None,
                "marketUpdatedAt": market.get("updated_time"),
                "observedAt": observed,
                "stale": False,
                "url": f"https://kalshi.com/markets/kxnflgame/pro-football/{event_ticker.lower()}",
                "rules": "\n\n".join(str(market[k]) for k in ("rules_primary", "rules_secondary") if market.get(k)),
            }
        result["contracts"] = sorted((m for m in matched.values() if m), key=lambda m: m["ticker"])
        if not result["contracts"]:
            result["warnings"].append("No active Kalshi contracts matched this exact NFL matchup and Eastern kickoff date.")
        else:
            result["warnings"].append("Quote update time is not provided. Observed time is when the app retrieved the snapshot.")
            if any(m["yesAsk"] is None or m["noAsk"] is None for m in result["contracts"]):
                result["warnings"].append("Some sides have no valid ask or displayed liquidity; missing prices are not replaced by last trades.")
        return result
