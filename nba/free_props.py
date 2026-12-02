"""Free ESPN Core DraftKings NBA propBets and Pickcenter game-odds parser."""
import re
import time

from nba.analytics import american_implied
from nba.util import finite_number

CORE_NBA = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"
ATHLETE_RE = re.compile(r"/athletes/(\d+)")


def _american_int(value):
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text in ("EVEN", "EV"):
        return 100
    try:
        num = int(round(float(text)))
    except ValueError:
        return None
    return num if num != 0 and abs(num) >= 100 else None


def _athlete_id_from_ref(item):
    ref = str((item.get("athlete") or {}).get("$ref") or "")
    match = ATHLETE_RE.search(ref)
    return match.group(1) if match else ""


def _is_three_point_prop(item):
    prop_type = item.get("type") or {}
    return str(prop_type.get("id") or "") == "4" or "3-point" in str(prop_type.get("name") or "").casefold()


def _resolve_over_under(items_pair, milestones):
    """Identify which item in a 2-way half-line pair is Over vs Under."""
    first, second = items_pair[0], items_pair[1]
    target = first["line"]
    milestone_k = int(target + 0.5)
    m_odds = milestones.get(milestone_k)
    if m_odds is not None:
        m_prob = american_implied(m_odds)
        p1 = american_implied(first["odds"])
        p2 = american_implied(second["odds"])
        return (first, second) if abs(p1 - m_prob) <= abs(p2 - m_prob) else (second, first)

    open1 = first.get("openLine")
    open2 = second.get("openLine")
    o_open1 = _american_int(first.get("openOdds"))
    o_open2 = _american_int(second.get("openOdds"))
    if open1 is not None and open1 == open2 and open1 != target and o_open1 is not None and o_open2 is not None:
        d1 = american_implied(first["odds"]) - american_implied(o_open1)
        d2 = american_implied(second["odds"]) - american_implied(o_open2)
        if target > open1:
            return (first, second) if d1 <= d2 else (second, first)
        return (first, second) if d1 >= d2 else (second, first)

    return first, second


def parse_free_3pm_props(data):
    """Parse ESPN Core DraftKings two-way Total 3-Point Field Goals props per athlete."""
    two_way_groups = {}
    milestones_by_athlete = {}

    for item in (data or {}).get("items", []):
        if not isinstance(item, dict) or not _is_three_point_prop(item):
            continue
        athlete_id = _athlete_id_from_ref(item)
        if not athlete_id:
            continue
        cur_target = finite_number(((item.get("current") or {}).get("target") or {}).get("value"))
        if cur_target is None:
            cur_target = finite_number(((item.get("odds") or {}).get("total") or {}).get("value"))
        if cur_target is None:
            continue
        open_target = finite_number(((item.get("open") or {}).get("target") or {}).get("value"))
        if open_target is None:
            open_target = finite_number(((item.get("odds") or {}).get("total") or {}).get("open"))
        amer = (item.get("odds") or {}).get("american") or {}
        cur_odds = _american_int(amer.get("value"))
        open_odds = _american_int(amer.get("open"))
        if cur_odds is None:
            continue

        frac = abs((cur_target % 1.0) - 0.5)
        if frac < 1e-6:
            two_way_groups.setdefault((athlete_id, round(cur_target, 1)), []).append({
                "athleteId": athlete_id,
                "line": round(cur_target, 1),
                "openLine": round(open_target, 1) if open_target is not None else None,
                "odds": cur_odds,
                "openOdds": open_odds,
                "lastUpdated": item.get("lastUpdated"),
            })
        elif abs(cur_target - round(cur_target)) < 1e-6:
            milestones_by_athlete.setdefault(athlete_id, {})[int(round(cur_target))] = cur_odds

    props_by_athlete = {}
    for (athlete_id, line), entries in two_way_groups.items():
        if len(entries) != 2:
            continue
        over_item, under_item = _resolve_over_under(entries, milestones_by_athlete.get(athlete_id, {}))
        over_odds = over_item["odds"]
        under_odds = under_item["odds"]
        over_implied = american_implied(over_odds)
        under_implied = american_implied(under_odds)
        total_implied = over_implied + under_implied
        no_vig_over = over_implied / total_implied if total_implied > 0 else None
        no_vig_under = under_implied / total_implied if total_implied > 0 else None
        open_over = over_item.get("openOdds")
        open_under = under_item.get("openOdds")
        open_line = over_item.get("openLine")
        candidate = {
            "athleteId": athlete_id,
            "line": line,
            "openLine": open_line,
            "lineMoved": open_line is not None and open_line != line,
            "overOdds": over_odds,
            "underOdds": under_odds,
            "openOverOdds": open_over,
            "openUnderOdds": open_under,
            "overImplied": round(over_implied, 6) if over_implied is not None else None,
            "underImplied": round(under_implied, 6) if under_implied is not None else None,
            "noVigOver": round(no_vig_over, 6) if no_vig_over is not None else None,
            "noVigUnder": round(no_vig_under, 6) if no_vig_under is not None else None,
            "hold": round((over_implied + under_implied) - 1.0, 6) if over_implied and under_implied else None,
            "lastUpdated": over_item.get("lastUpdated") or under_item.get("lastUpdated"),
            "milestones": sorted(
                [{"line": k, "odds": v} for k, v in milestones_by_athlete.get(athlete_id, {}).items()],
                key=lambda row: row["line"],
            ),
        }
        # Prefer primary balanced market if ESPN lists multiple half-lines for one athlete.
        existing = props_by_athlete.get(athlete_id)
        if existing is None or abs((over_implied or 0.5) - 0.5) < abs((existing.get("overImplied") or 0.5) - 0.5):
            props_by_athlete[athlete_id] = candidate

    return sorted(props_by_athlete.values(), key=lambda p: int(p["athleteId"]) if p["athleteId"].isdigit() else 0)


def parse_pickcenter_odds(summary):
    """Extract DraftKings (or first listed) spread, total, and moneylines from ESPN summary pickcenter."""
    picks = summary.get("pickcenter") or []
    if not picks:
        return None
    dk = next(
        (p for p in picks if "draftkings" in str((p.get("provider") or {}).get("name") or "").casefold()
         or str((p.get("provider") or {}).get("id") or "") == "100"),
        picks[0],
    )
    home_ml = _american_int(((dk.get("homeTeamOdds") or {}).get("moneyLine")))
    away_ml = _american_int(((dk.get("awayTeamOdds") or {}).get("moneyLine")))
    return {
        "provider": (dk.get("provider") or {}).get("name") or "ESPN Pickcenter",
        "details": dk.get("details"),
        "homeSpread": finite_number(dk.get("spread")),
        "overUnder": finite_number(dk.get("overUnder")),
        "homeMoneyline": home_ml,
        "awayMoneyline": away_ml,
        "homeSpreadOdds": _american_int((dk.get("homeTeamOdds") or {}).get("spreadOdds")),
        "awaySpreadOdds": _american_int((dk.get("awayTeamOdds") or {}).get("spreadOdds")),
        "overOdds": _american_int(dk.get("overOdds")),
        "underOdds": _american_int(dk.get("underOdds")),
    }


def fetch_free_props(store, event_id, provider_id=100, ttl=120):
    """Fetch and parse free DraftKings 3PM propBets from ESPN Core with one retry."""
    url = (
        f"{CORE_NBA}/events/{event_id}/competitions/{event_id}"
        f"/odds/{provider_id}/propBets?limit=1000"
    )
    warnings = []
    envelope = None
    last_error = None
    for attempt in range(2):
        try:
            envelope = store.get_json(url, ttl=ttl, source="DraftKings (ESPN Core)")
            break
        except RuntimeError as exc:
            last_error = str(exc)
            if attempt == 0:
                time.sleep(0.25)
    if envelope is None:
        return {
            "eventId": str(event_id),
            "provider": "DraftKings (ESPN Core)",
            "providerId": int(provider_id),
            "props": [],
            "count": 0,
            "warnings": [last_error or "ESPN Core DraftKings props unavailable."],
            "sources": [],
        }

    if envelope.get("error"):
        warnings.append(envelope["error"])
    props = parse_free_3pm_props(envelope.get("data"))
    return {
        "eventId": str(event_id),
        "provider": "DraftKings (ESPN Core)",
        "providerId": int(provider_id),
        "props": props,
        "count": len(props),
        "warnings": warnings,
        "sources": [{
            "name": envelope.get("source"),
            "url": envelope.get("url"),
            "fetchedAt": envelope.get("fetchedAt"),
            "stale": bool(envelope.get("stale")),
        }],
    }
