"""Automated NFL injury classification (new vs ongoing) and position-aware touch reallocation."""
from __future__ import annotations

from collections import defaultdict
import statistics

from nfl.injury_history import GROUPS, person_key, team_key
from nfl.model import num

RB_POSITIONS = {"RB", "HB", "FB"}
WRTE_POSITIONS = {"WR", "TE"}
QB_POSITIONS = GROUPS["qb"]
OL_POSITIONS = GROUPS["ol"]

MIN_VACATED_CARRIES_TRAP = 6.0
MIN_VACATED_TARGETS_TRAP = 4.5
MAX_RB_MULT = 1.22
MAX_WRTE_MULT = 1.18


def _norm_status(value):
    text = str(value or "").strip().casefold()
    if "out" in text or "ir" == text or "injured reserve" in text or "inactive" in text or "suspend" in text:
        return "Out"
    if "doubt" in text:
        return "Doubtful"
    if "question" in text or "day-to-day" in text:
        return "Questionable"
    if "prob" in text:
        return "Probable"
    return str(value or "Unknown").strip() or "Unknown"


def load_nfl_team_injuries(espn_injuries=None, official_entries=None, teams=None):
    """Merge official NFL injury entries (preferred when present) with live ESPN injuries per team."""
    wanted = {team_key(t) for t in teams} if teams is not None else None
    merged = defaultdict(dict)

    for item in espn_injuries or []:
        t = team_key(item.get("team") or item.get("team_abbr") or (item.get("team_info") or {}).get("abbreviation"))
        if not t or (wanted is not None and t not in wanted):
            continue
        name = item.get("player") or item.get("name") or item.get("displayName") or ""
        pk = person_key(name)
        if not pk:
            continue
        merged[t][pk] = {
            "player": name,
            "personKey": pk,
            "playerId": str(item.get("player_id") or item.get("playerId") or ""),
            "team": t,
            "position": str(item.get("position") or "").upper(),
            "status": _norm_status(item.get("status")),
            "detail": item.get("detail") or item.get("comment") or "",
            "source": "espn",
        }

    for item in official_entries or []:
        t = team_key(item.get("team"))
        if not t or (wanted is not None and t not in wanted):
            continue
        name = item.get("player") or item.get("name") or ""
        pk = person_key(name)
        if not pk:
            continue
        prev = merged[t].get(pk, {})
        merged[t][pk] = {
            "player": name,
            "personKey": pk,
            "playerId": str(item.get("player_id") or prev.get("playerId") or ""),
            "team": t,
            "position": str(item.get("position") or prev.get("position") or "").upper(),
            "status": _norm_status(item.get("status")),
            "detail": item.get("injury") or item.get("detail") or prev.get("detail") or "",
            "source": "official_nfl",
        }

    all_teams = set(merged) | (wanted or set())
    return {t: list(merged.get(t, {}).values()) for t in sorted(all_teams)}


def classify_nfl_team_absences(team, injury_entries, team_recent_player_rows):
    """Classify each Out/Doubtful teammate as new vs ongoing using the team's last 4 completed games."""
    t = team_key(team)
    recent_dates = sorted({str(r.get("date") or "") for r in (team_recent_player_rows or []) if r.get("date")}, reverse=True)[:4]
    last_date = recent_dates[0] if recent_dates else None
    recent_date_set = set(recent_dates)

    profiles = {}
    for r in team_recent_player_rows or []:
        day = str(r.get("date") or "")
        if day not in recent_date_set:
            continue
        pk = person_key(r.get("name") or r.get("player_name") or "")
        pid = str(r.get("player_id") or "")
        key = pk or pid
        if not key:
            continue
        prof = profiles.setdefault(key, {
            "playerId": pid,
            "name": r.get("name") or r.get("player_name") or "",
            "position": str(r.get("position") or "").upper(),
            "gamesInLast4": 0,
            "playedLastGame": False,
            "carries": [],
            "targets": [],
            "snapPcts": [],
        })
        st = r.get("stats") or {}
        usage = r.get("usage") or {}
        car = num(st.get("rushing_attempts"))
        tgt = num(st.get("targets"))
        spct = num(usage.get("offense_pct"))
        if (car or 0) > 0 or (tgt or 0) > 0 or (spct or 0) > 0 or (num(st.get("passing_attempts")) or 0) > 0:
            prof["gamesInLast4"] += 1
            if day == last_date:
                prof["playedLastGame"] = True
            prof["carries"].append(car or 0.0)
            prof["targets"].append(tgt or 0.0)
            if spct is not None:
                prof["snapPcts"].append(spct)

    new_out_rb, new_out_wrte, ongoing_out, questionable_key = [], [], [], []
    qb_out = False
    ol_out_count = 0
    by_key = {}

    for entry in injury_entries or []:
        pk = entry.get("personKey") or person_key(entry.get("player"))
        status = _norm_status(entry.get("status"))
        prof = profiles.get(pk)
        pos = str(entry.get("position") or (prof["position"] if prof else "")).upper()
        g4 = prof["gamesInLast4"] if prof else 0
        played_last = prof["playedLastGame"] if prof else False
        avg_car = statistics.fmean(prof["carries"]) if prof and prof["carries"] else 0.0
        avg_tgt = statistics.fmean(prof["targets"]) if prof and prof["targets"] else 0.0
        avg_snap = statistics.fmean(prof["snapPcts"]) if prof and prof["snapPcts"] else 0.0

        rec = {
            "player": entry.get("player") or (prof["name"] if prof else "Unknown"),
            "personKey": pk,
            "playerId": entry.get("playerId") or (prof["playerId"] if prof else ""),
            "position": pos,
            "status": status,
            "detail": entry.get("detail") or "",
            "gamesInLast4": g4,
            "playedLastGame": played_last,
            "avgCarries": round(avg_car, 2),
            "avgTargets": round(avg_tgt, 2),
            "avgSnapPct": round(avg_snap, 3),
        }
        if pk:
            by_key[pk] = rec

        if status in ("Out", "Doubtful"):
            is_new = (g4 >= 2) or (played_last and (avg_car >= 5.0 or avg_tgt >= 3.5 or avg_snap >= 0.35))
            if pos in QB_POSITIONS and (g4 >= 1 or played_last):
                qb_out = True
            if pos in OL_POSITIONS:
                ol_out_count += 1
            if is_new and pos in RB_POSITIONS:
                new_out_rb.append(rec)
            elif is_new and pos in WRTE_POSITIONS:
                new_out_wrte.append(rec)
            else:
                ongoing_out.append(rec)
        elif status == "Questionable":
            if avg_car >= 6.0 or avg_tgt >= 4.0 or avg_snap >= 0.50 or pos in QB_POSITIONS:
                questionable_key.append(rec)

    return {
        "team": t,
        "newOutRb": sorted(new_out_rb, key=lambda r: r["avgCarries"], reverse=True),
        "newOutWrTe": sorted(new_out_wrte, key=lambda r: r["avgTargets"], reverse=True),
        "ongoingOut": ongoing_out,
        "questionableKey": questionable_key,
        "qbOut": qb_out,
        "olOutCount": ol_out_count,
        "byKey": by_key,
    }


def evaluate_nfl_injury_adjustment(player_id, player_name, position, market, base_volume, team_absences):
    """Evaluate target player status, Under-trap block, and capped volume multiplier."""
    pk = person_key(player_name)
    pos = str(position or "").upper()
    own = (team_absences or {}).get("byKey", {}).get(pk)
    status = own["status"] if own else "Healthy"
    withhold = status in ("Out", "Doubtful")
    base_vol = num(base_volume) or 0.0

    warnings = []
    if withhold:
        warnings.append(f"Player is listed {status}; projection withheld.")
    elif status == "Questionable":
        warnings.append(f"Player is Questionable ({own.get('detail', 'monitor actives')}).")

    vacated_carries = 0.0
    vacated_targets = 0.0
    volume_mult = 1.0
    new_absence_under_trap = False
    trap_reason = None

    if not withhold and market == "rushing_yards" and pos in RB_POSITIONS:
        other_rbs = [r for r in (team_absences or {}).get("newOutRb", []) if r.get("personKey") != pk]
        vacated_carries = round(sum(r["avgCarries"] for r in other_rbs), 2)
        if vacated_carries >= MIN_VACATED_CARRIES_TRAP:
            new_absence_under_trap = True
            names = ", ".join(f"{r['player']} ({r['avgCarries']:.1f} car)" for r in other_rbs[:2])
            trap_reason = f"New RB absence ({names}) -> {vacated_carries:.1f} vacated carries; auto-pass Unders."
            warnings.append(trap_reason)
            if base_vol >= 5.0:
                volume_mult = round(min(MAX_RB_MULT, 1.0 + 0.45 * vacated_carries / max(base_vol, 8.0)), 4)

    if not withhold and market in ("receptions", "receiving_yards") and pos in WRTE_POSITIONS:
        other_wrte = [r for r in (team_absences or {}).get("newOutWrTe", []) if r.get("personKey") != pk]
        vacated_targets = round(sum(r["avgTargets"] for r in other_wrte), 2)
        if vacated_targets >= MIN_VACATED_TARGETS_TRAP:
            new_absence_under_trap = True
            names = ", ".join(f"{r['player']} ({r['avgTargets']:.1f} tgt)" for r in other_wrte[:2])
            trap_reason = f"New WR/TE absence ({names}) -> {vacated_targets:.1f} vacated targets; auto-pass Unders."
            warnings.append(trap_reason)
            if base_vol >= 3.0:
                volume_mult = round(min(MAX_WRTE_MULT, 1.0 + 0.35 * vacated_targets / max(base_vol, 4.0)), 4)

    qb_out = bool((team_absences or {}).get("qbOut")) and pos not in QB_POSITIONS
    ol_alert = int((team_absences or {}).get("olOutCount") or 0) >= 2
    if qb_out:
        warnings.append("Starting QB Out/Doubtful; elevated passing/script uncertainty.")
    if ol_alert:
        warnings.append(f"{team_absences['olOutCount']} OL listed Out/Doubtful; rushing/protection risk.")

    return {
        "playerStatus": status,
        "withhold": withhold,
        "volumeMultiplier": volume_mult,
        "vacatedCarries": vacated_carries,
        "vacatedTargets": vacated_targets,
        "newAbsenceUnderTrap": new_absence_under_trap,
        "trapReason": trap_reason,
        "qbOut": qb_out,
        "olInjuryAlert": ol_alert,
        "warnings": warnings,
    }
