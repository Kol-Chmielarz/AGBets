"""Automated NFL injury classification (new vs ongoing) and position-aware touch reallocation."""
from __future__ import annotations

from collections import defaultdict
import re
import statistics

from nfl.injury_history import GROUPS, TEAMS, clean, person_key, team_key
from nfl.model import num

RB_POSITIONS = {"RB", "HB", "FB"}
WRTE_POSITIONS = {"WR", "TE"}
QB_POSITIONS = GROUPS["qb"]
OL_POSITIONS = GROUPS["ol"]
VALID_TEAMS = set(TEAMS.values())
_SUFFIX_RE = re.compile(r"\s+(?:jr\.?|sr\.?|ii|iii|iv|v)$", re.I)

MIN_VACATED_CARRIES_TRAP = 6.0
MIN_VACATED_TARGETS_TRAP = 4.5
MAX_RB_MULT = 1.22
MAX_WRTE_MULT = 1.18


def base_person_key(value):
    """Name key with trailing generational suffix (Jr., Sr., II, III, IV, V) stripped."""
    stripped = _SUFFIX_RE.sub("", clean(value)).strip()
    return person_key(stripped)


def _resolve_team(value):
    """Resolve NFL team abbreviations, aliases (LAR/WSH/JAC), full team names, or dicts."""
    if isinstance(value, dict):
        for k in ("abbreviation", "abbr", "code", "name", "displayName"):
            resolved = _resolve_team(value.get(k))
            if resolved:
                return resolved
        return ""
    raw = clean(value)
    if not raw:
        return ""
    abbr = team_key(raw)
    if abbr in VALID_TEAMS:
        return abbr
    upper = raw.upper()
    if upper in TEAMS:
        return TEAMS[upper]
    tokens = re.findall(r"[A-Z0-9]+", upper)
    if tokens and tokens[-1] in TEAMS:
        return TEAMS[tokens[-1]]
    return abbr


def _iter_espn_entries(espn_injuries):
    """Accept flat ESPN injury lists, data['teams'] lists, or full provider.injuries() envelopes."""
    if not espn_injuries:
        return
    if isinstance(espn_injuries, dict):
        inner = espn_injuries.get("data") if isinstance(espn_injuries.get("data"), dict) else espn_injuries
        if isinstance(inner.get("teams"), list):
            espn_injuries = inner["teams"]
        elif isinstance(inner.get("injuries"), list):
            espn_injuries = inner["injuries"]
        else:
            return
    for item in espn_injuries:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("injuries"), list) and "team" in item:
            team_info = item.get("team")
            for sub in item["injuries"]:
                if isinstance(sub, dict):
                    yield {**sub, "team_info": team_info}
        else:
            yield item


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


def load_nfl_team_injuries(espn_injuries=None, official_entries=None, teams=None, espn_to_gsis=None, roster_reserves=None):
    """Merge official NFL injury entries (preferred when present), live ESPN injuries, and roster IR/SUS skill players."""
    wanted = {_resolve_team(t) for t in teams} if teams is not None else None
    espn_to_gsis = espn_to_gsis or {}
    merged = defaultdict(dict)

    def _find_existing_key(team_bucket, pk, base_pk, pid, espn_id):
        if pk in team_bucket:
            return pk
        for existing_k, rec in team_bucket.items():
            if pid and rec.get("playerId") and rec["playerId"] == pid:
                return existing_k
            if espn_id and rec.get("espnId") and rec["espnId"] == espn_id:
                return existing_k
            if base_pk and base_person_key(rec.get("player")) == base_pk:
                return existing_k
        return pk

    # Seed skill/QB players on Reserve/IR/Suspended from current-season roster so players who
    # fell off ESPN's 25-item /injuries feed (e.g. recent multi-week IR/SUS) are still caught.
    # OL reserve rows are excluded here so preseason IR linemen do not inflate active olOutCount.
    skill_or_qb = RB_POSITIONS | WRTE_POSITIONS | QB_POSITIONS
    for item in roster_reserves or []:
        if not isinstance(item, dict):
            continue
        status_code = str(item.get("status") or "").strip().upper()
        if status_code not in {"RES", "SUS", "PUP", "NFI"}:
            continue
        pos = str(item.get("position") or "").upper()
        if pos not in skill_or_qb:
            continue
        t = _resolve_team(item.get("team"))
        if not t or (wanted is not None and t not in wanted):
            continue
        name = item.get("full_name") or item.get("football_name") or item.get("player") or item.get("name") or ""
        pk = person_key(name)
        if not pk:
            continue
        espn_id = str(item.get("espn_id") or "").strip()
        if espn_id.endswith(".0"):
            espn_id = espn_id[:-2]
        pid = str(item.get("gsis_id") or item.get("player_id") or espn_to_gsis.get(espn_id) or "")
        merged[t][pk] = {
            "player": name,
            "personKey": pk,
            "playerId": pid,
            "espnId": espn_id,
            "team": t,
            "position": pos,
            "status": "Out",
            "detail": f"Roster {status_code}",
            "source": "roster_reserve",
        }

    for item in _iter_espn_entries(espn_injuries):
        t = _resolve_team(item.get("team") or item.get("team_abbr") or item.get("team_info"))
        if not t or (wanted is not None and t not in wanted):
            continue
        player_field = item.get("player")
        if isinstance(player_field, dict):
            name = player_field.get("name") or player_field.get("displayName") or ""
            espn_id = str(player_field.get("id") or "")
            pos = str(player_field.get("position") or item.get("position") or "").upper()
        else:
            name = player_field or item.get("name") or item.get("displayName") or ""
            espn_id = str(item.get("espn_id") or item.get("espnId") or "")
            pos = str(item.get("position") or "").upper()
        pk = person_key(name)
        if not pk:
            continue
        raw_pid = str(item.get("gsis_id") or item.get("player_id") or item.get("playerId") or "")
        pid = raw_pid or str(espn_to_gsis.get(espn_id) or espn_id)
        slot_key = _find_existing_key(merged[t], pk, base_person_key(name), pid, espn_id)
        prev = merged[t].pop(slot_key, {})
        merged[t][pk] = {
            "player": name,
            "personKey": pk,
            "playerId": pid or prev.get("playerId") or "",
            "espnId": espn_id or prev.get("espnId") or "",
            "team": t,
            "position": pos or prev.get("position") or "",
            "status": _norm_status(item.get("status")),
            "detail": item.get("description") or item.get("detail") or item.get("comment") or prev.get("detail") or "",
            "source": "espn",
        }

    for item in official_entries or []:
        if not isinstance(item, dict):
            continue
        t = _resolve_team(item.get("team"))
        if not t or (wanted is not None and t not in wanted):
            continue
        name = item.get("full_name") or item.get("player") or item.get("name") or ""
        pk = person_key(name)
        if not pk:
            continue
        espn_id = str(item.get("espn_id") or item.get("espnId") or "")
        pid = str(item.get("gsis_id") or item.get("player_id") or item.get("playerId") or espn_to_gsis.get(espn_id) or "")
        slot_key = _find_existing_key(merged[t], pk, base_person_key(name), pid, espn_id)
        prev = merged[t].pop(slot_key, {})
        merged[t][pk] = {
            "player": name,
            "personKey": pk,
            "playerId": pid or prev.get("playerId") or "",
            "espnId": espn_id or prev.get("espnId") or "",
            "team": t,
            "position": str(item.get("position") or prev.get("position") or "").upper(),
            "status": _norm_status(item.get("report_status") or item.get("status")),
            "detail": item.get("report_primary_injury") or item.get("injury") or item.get("detail") or prev.get("detail") or "",
            "source": "official_nfl",
        }

    all_teams = set(merged) | (wanted or set())
    return {t: list(merged.get(t, {}).values()) for t in sorted(all_teams)}


def classify_nfl_team_absences(team, injury_entries, team_recent_player_rows, expected_qb_id=None):
    """Classify Out/Doubtful teammates (new vs ongoing), Questionable key players, and returning starters."""
    t = _resolve_team(team)
    all_dates = sorted({str(r.get("date") or "") for r in (team_recent_player_rows or []) if r.get("date")}, reverse=True)
    recent_dates = all_dates[:4]
    last_date = recent_dates[0] if recent_dates else None
    recent_date_set = set(recent_dates)

    # Identify the primary QB from the team's most recent completed game so an injured
    # backup QB who played 2-3 weeks ago does not falsely trip qb_out once the starter returns.
    last_qb_candidates = []
    for r in team_recent_player_rows or []:
        if str(r.get("date") or "") != last_date:
            continue
        if str(r.get("position") or "").upper() not in QB_POSITIONS:
            continue
        att = num((r.get("stats") or {}).get("passing_attempts")) or 0.0
        if att > 0.0:
            last_qb_candidates.append((att, str(r.get("player_id") or "")))
    last_qb_candidates.sort(reverse=True)
    last_qb_id = last_qb_candidates[0][1] if last_qb_candidates else ""

    profiles = {}
    profiles_by_id = {}
    base_candidates = defaultdict(list)
    season_profiles = {}
    for r in team_recent_player_rows or []:
        day = str(r.get("date") or "")
        name = r.get("name") or r.get("player_name") or ""
        pk = person_key(name)
        pid = str(r.get("player_id") or "")
        key = pk or pid
        if not key:
            continue
        st = r.get("stats") or {}
        usage = r.get("usage") or {}
        car = num(st.get("rushing_attempts"))
        tgt = num(st.get("targets"))
        att = num(st.get("passing_attempts"))
        spct = num(usage.get("offense_pct"))
        active_row = (car or 0) > 0 or (tgt or 0) > 0 or (spct or 0) > 0 or (att or 0) > 0

        if active_row:
            sp = season_profiles.setdefault(key, {
                "playerId": pid,
                "name": name,
                "personKey": pk,
                "position": str(r.get("position") or "").upper(),
                "totalGames": 0,
                "gamesInLast4": 0,
                "playedLastGame": False,
                "carries": [],
                "targets": [],
            })
            sp["totalGames"] += 1
            if day in recent_date_set:
                sp["gamesInLast4"] += 1
            if day == last_date:
                sp["playedLastGame"] = True
            sp["carries"].append(car or 0.0)
            sp["targets"].append(tgt or 0.0)

        if day not in recent_date_set:
            continue
        is_new_prof = key not in profiles
        prof = profiles.setdefault(key, {
            "playerId": pid,
            "name": name,
            "position": str(r.get("position") or "").upper(),
            "gamesInLast4": 0,
            "playedLastGame": False,
            "carries": [],
            "targets": [],
            "snapPcts": [],
        })
        if is_new_prof:
            if pid:
                profiles_by_id[pid] = prof
            bpk = base_person_key(name)
            if bpk:
                base_candidates[bpk].append(prof)
        if active_row:
            prof["gamesInLast4"] += 1
            if day == last_date:
                prof["playedLastGame"] = True
            prof["carries"].append(car or 0.0)
            prof["targets"].append(tgt or 0.0)
            if spct is not None:
                prof["snapPcts"].append(spct)

    profiles_by_base = {k: v[0] for k, v in base_candidates.items() if len(v) == 1}

    new_out_rb, new_out_wrte, ongoing_out, questionable_key = [], [], [], []
    qb_out = False
    ol_out_count = 0
    by_key = {}
    by_id = {}
    by_base_counts = defaultdict(list)

    for entry in injury_entries or []:
        pname = entry.get("player") or ""
        pk = entry.get("personKey") or person_key(pname)
        bpk = base_person_key(pname)
        entry_pid = str(entry.get("playerId") or "")
        status = _norm_status(entry.get("status"))
        prof = profiles.get(pk) or (profiles_by_id.get(entry_pid) if entry_pid else None) or profiles_by_base.get(bpk)
        pos = str(entry.get("position") or (prof["position"] if prof else "")).upper()
        g4 = prof["gamesInLast4"] if prof else 0
        played_last = prof["playedLastGame"] if prof else False
        avg_car = statistics.fmean(prof["carries"]) if prof and prof["carries"] else 0.0
        avg_tgt = statistics.fmean(prof["targets"]) if prof and prof["targets"] else 0.0
        avg_snap = statistics.fmean(prof["snapPcts"]) if prof and prof["snapPcts"] else 0.0

        rec = {
            "player": pname or (prof["name"] if prof else "Unknown"),
            "personKey": pk,
            "playerId": entry_pid or (prof["playerId"] if prof else ""),
            "espnId": str(entry.get("espnId") or ""),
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
        if rec["playerId"]:
            by_id[rec["playerId"]] = rec
        if rec["espnId"]:
            by_id[rec["espnId"]] = rec
        if bpk:
            by_base_counts[bpk].append(rec)

        if status in ("Out", "Doubtful"):
            is_new = (g4 >= 2) or (played_last and (avg_car >= 5.0 or avg_tgt >= 3.5 or avg_snap >= 0.35))
            if pos in QB_POSITIONS:
                exp_qb = str(expected_qb_id or "").strip()
                if exp_qb:
                    if (rec["playerId"] and rec["playerId"] == exp_qb) or (not rec["playerId"] and played_last):
                        qb_out = True
                elif last_qb_id:
                    if (rec["playerId"] and rec["playerId"] == last_qb_id) or played_last:
                        qb_out = True
                elif g4 >= 1 or played_last:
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

    by_base_key = {k: v[0] for k, v in by_base_counts.items() if len(v) == 1}

    # Detect high-usage starters returning from a 2+ game absence (cleared/active today).
    returning_rb, returning_wrte = [], []
    if len(recent_dates) >= 3:
        for sp in season_profiles.values():
            if sp["playedLastGame"] or sp["gamesInLast4"] > 2 or sp["totalGames"] < 3:
                continue
            own = by_id.get(sp["playerId"]) or by_key.get(sp["personKey"]) or by_base_key.get(base_person_key(sp["name"]))
            if own and own["status"] in ("Out", "Doubtful"):
                continue
            avg_car = statistics.fmean(sp["carries"]) if sp["carries"] else 0.0
            avg_tgt = statistics.fmean(sp["targets"]) if sp["targets"] else 0.0
            if sp["position"] in RB_POSITIONS and avg_car >= 10.0:
                returning_rb.append({
                    "player": sp["name"],
                    "personKey": sp["personKey"],
                    "playerId": sp["playerId"],
                    "position": sp["position"],
                    "avgCarries": round(avg_car, 2),
                    "avgTargets": round(avg_tgt, 2),
                    "gamesInLast4": sp["gamesInLast4"],
                })
            elif sp["position"] in WRTE_POSITIONS and avg_tgt >= 5.5:
                returning_wrte.append({
                    "player": sp["name"],
                    "personKey": sp["personKey"],
                    "playerId": sp["playerId"],
                    "position": sp["position"],
                    "avgCarries": round(avg_car, 2),
                    "avgTargets": round(avg_tgt, 2),
                    "gamesInLast4": sp["gamesInLast4"],
                })

    return {
        "team": t,
        "newOutRb": sorted(new_out_rb, key=lambda r: r["avgCarries"], reverse=True),
        "newOutWrTe": sorted(new_out_wrte, key=lambda r: r["avgTargets"], reverse=True),
        "returningRb": sorted(returning_rb, key=lambda r: r["avgCarries"], reverse=True),
        "returningWrTe": sorted(returning_wrte, key=lambda r: r["avgTargets"], reverse=True),
        "ongoingOut": ongoing_out,
        "questionableKey": questionable_key,
        "qbOut": qb_out,
        "olOutCount": ol_out_count,
        "byKey": by_key,
        "byId": by_id,
        "byBaseKey": by_base_key,
    }


def evaluate_nfl_injury_adjustment(player_id, player_name, position, market, base_volume, team_absences):
    """Evaluate target player status, Under/Over traps, and capped volume multiplier."""
    pid = str(player_id or "")
    pk = person_key(player_name)
    bpk = base_person_key(player_name)
    pos = str(position or "").upper()
    ta = team_absences or {}
    own = (ta.get("byId") or {}).get(pid) or (ta.get("byKey") or {}).get(pk) or (ta.get("byBaseKey") or {}).get(bpk)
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
    returning_starter_over_trap = False
    trap_reason = None

    def _is_self(rec):
        return (rec.get("personKey") == pk) or (pid and rec.get("playerId") == pid)

    if not withhold and market == "rushing_yards" and pos in RB_POSITIONS:
        other_rbs = [r for r in ta.get("newOutRb", []) if not _is_self(r)]
        vacated_carries = round(sum(r["avgCarries"] for r in other_rbs), 2)
        if vacated_carries >= MIN_VACATED_CARRIES_TRAP:
            new_absence_under_trap = True
            names = ", ".join(f"{r['player']} ({r['avgCarries']:.1f} car)" for r in other_rbs[:2])
            trap_reason = f"New RB absence ({names}) -> {vacated_carries:.1f} vacated carries; auto-pass Unders."
            warnings.append(trap_reason)
            if base_vol >= 5.0:
                volume_mult = round(min(MAX_RB_MULT, 1.0 + 0.45 * vacated_carries / max(base_vol, 8.0)), 4)

    if not withhold and market in ("receptions", "receiving_yards") and pos in WRTE_POSITIONS:
        other_wrte = [r for r in ta.get("newOutWrTe", []) if not _is_self(r)]
        vacated_targets = round(sum(r["avgTargets"] for r in other_wrte), 2)
        if vacated_targets >= MIN_VACATED_TARGETS_TRAP:
            new_absence_under_trap = True
            names = ", ".join(f"{r['player']} ({r['avgTargets']:.1f} tgt)" for r in other_wrte[:2])
            trap_reason = f"New WR/TE absence ({names}) -> {vacated_targets:.1f} vacated targets; auto-pass Unders."
            warnings.append(trap_reason)
            if base_vol >= 3.0:
                volume_mult = round(min(MAX_WRTE_MULT, 1.0 + 0.35 * vacated_targets / max(base_vol, 4.0)), 4)

    # Returning-starter caution: recent backup workload may regress when starter returns from 2+ week absence.
    if not withhold and pos in RB_POSITIONS and market in ("rushing_yards", "receptions", "receiving_yards"):
        ret_rbs = [r for r in ta.get("returningRb", []) if not _is_self(r)]
        if ret_rbs:
            returning_starter_over_trap = True
            names = ", ".join(f"{r['player']} ({r['avgCarries']:.1f} car/gm)" for r in ret_rbs[:2])
            warnings.append(f"Returning RB starter ({names}) — backup touches may regress; auto-pass Overs.")
    if not withhold and pos in WRTE_POSITIONS and market in ("receptions", "receiving_yards"):
        ret_wrte = [r for r in ta.get("returningWrTe", []) if not _is_self(r)]
        if ret_wrte:
            returning_starter_over_trap = True
            names = ", ".join(f"{r['player']} ({r['avgTargets']:.1f} tgt/gm)" for r in ret_wrte[:2])
            warnings.append(f"Returning WR/TE starter ({names}) — backup target share may regress; auto-pass Overs.")

    team_qb_out = bool(ta.get("qbOut"))
    qb_out = team_qb_out and pos not in QB_POSITIONS
    ol_alert = int(ta.get("olOutCount") or 0) >= 2
    if qb_out:
        warnings.append("Starting QB Out/Doubtful; elevated passing/script uncertainty.")
    if ol_alert:
        warnings.append(f"{ta['olOutCount']} OL listed Out/Doubtful; rushing/protection risk.")

    return {
        "playerStatus": status,
        "withhold": withhold,
        "volumeMultiplier": volume_mult,
        "vacatedCarries": vacated_carries,
        "vacatedTargets": vacated_targets,
        "newAbsenceUnderTrap": new_absence_under_trap,
        "returningStarterOverTrap": returning_starter_over_trap,
        "trapReason": trap_reason,
        "qbOut": qb_out,
        "teamQbOut": team_qb_out,
        "olInjuryAlert": ol_alert,
        "warnings": warnings,
    }
