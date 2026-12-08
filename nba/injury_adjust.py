"""Automated NBA injury classification (new vs ongoing) and conservative minutes reallocation."""
import json
from pathlib import Path

from nba.injury_history import normalize_name
from nba.providers import made_attempted, minutes as parse_minutes
from nba.util import finite_number

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INJURIES_PATH = ROOT / "data" / "injuries" / "nba_injuries.json"

MIN_VACATED_NEW_FOR_BUMP = 15.0
MIN_VACATED_NEW_UNDER_TRAP = 20.0
MIN_PLAYER_BASE_MINUTES = 14.0
MIN_PLAYER_TRAP_MINUTES = 18.0
CAPTURE_MULTIPLIER = 0.30
ACTIVE_ROTATION_FLOOR = 160.0
MAX_STARTER_SHARE = 0.28
MAX_BUMP_STANDARD = 2.0
MAX_BUMP_HEAVY_LOAD = 1.2
MINUTES_CEILING = 40.0


def position_group(pos):
    """Map ESPN position abbreviation into guard / wing / big / unknown."""
    p = str(pos or "").strip().upper()
    if p in ("PG", "G"):
        return "guard"
    if p in ("SG", "SF", "F", "G-F", "F-G"):
        return "wing"
    if p in ("PF", "C", "F-C", "C-F"):
        return "big"
    return "unknown"


def position_overlap(pos_a, pos_b):
    """Weight vacated teammate minutes by positional compatibility (centers do not boost guards)."""
    ga, gb = position_group(pos_a), position_group(pos_b)
    if "unknown" in (ga, gb) or ga == gb:
        return 1.0
    if {ga, gb} == {"guard", "big"}:
        return 0.0
    return 0.35


def _normalized_status(value):
    text = str(value or "").strip().casefold()
    if "out" in text or "inactive" in text or "suspend" in text:
        return "Out"
    if "doubt" in text:
        return "Doubtful"
    if "question" in text or "day-to-day" in text or "gtd" in text:
        return "Questionable"
    if "prob" in text:
        return "Probable"
    if "avail" in text:
        return "Available"
    return str(value or "Unknown").strip() or "Unknown"


def load_team_injuries(target_date, team_ids=None, espn_injuries=None, official_path=None):
    """Merge latest official NBA injury PDF rows per team with ESPN injury fallback."""
    wanted = {str(t) for t in team_ids} if team_ids is not None else None
    espn_by_team = {}
    espn_name_to_id = {}
    for item in espn_injuries or []:
        tid = str(item.get("teamId") or "")
        if wanted is not None and tid not in wanted:
            continue
        norm_name = normalize_name(item.get("player"))
        if item.get("playerId") and norm_name:
            espn_name_to_id[(tid, norm_name)] = str(item["playerId"])
        espn_by_team.setdefault(tid, []).append({
            "player": item.get("player") or "Unknown player",
            "normName": norm_name,
            "playerId": str(item.get("playerId") or ""),
            "teamId": tid,
            "status": _normalized_status(item.get("status")),
            "detail": item.get("detail") or "",
            "source": "espn",
        })

    official_by_team_pub = {}
    path = Path(official_path) if official_path is not None else DEFAULT_INJURIES_PATH
    if path.is_file():
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError):
            payload = {}
        for rec in payload.get("records", []):
            if str(rec.get("gameDate") or "") != str(target_date):
                continue
            tid = str(rec.get("teamId") or "")
            if wanted is not None and tid not in wanted:
                continue
            pub = str(rec.get("publishedAt") or "")
            official_by_team_pub.setdefault(tid, {}).setdefault(pub, []).append(rec)

    all_teams = set(espn_by_team) | set(official_by_team_pub)
    if wanted is not None:
        all_teams |= wanted

    result = {}
    for tid in sorted(all_teams):
        pubs = official_by_team_pub.get(tid, {})
        if pubs:
            latest_pub = max(pubs)
            latest_rows = pubs[latest_pub]
            submitted = any(bool(r.get("teamReportSubmitted")) for r in latest_rows)
            if submitted:
                entries = []
                for r in latest_rows:
                    player_name = r.get("player")
                    if not player_name:
                        continue
                    norm_name = normalize_name(player_name)
                    entries.append({
                        "player": player_name,
                        "normName": norm_name,
                        "playerId": espn_name_to_id.get((tid, norm_name), ""),
                        "teamId": tid,
                        "status": _normalized_status(r.get("status")),
                        "detail": r.get("reason") or "",
                        "publishedAt": latest_pub,
                        "source": "official_nba",
                    })
                result[tid] = {
                    "teamId": tid,
                    "source": "official_nba",
                    "officialSubmitted": True,
                    "publishedAt": latest_pub,
                    "entries": entries,
                }
                continue

        espn_rows = espn_by_team.get(tid, [])
        result[tid] = {
            "teamId": tid,
            "source": "espn_fallback" if espn_rows else "none",
            "officialSubmitted": False,
            "publishedAt": max(pubs) if pubs else None,
            "entries": espn_rows,
        }
    return result


def extract_boxscore_players(summary, team_id):
    """Extract normalized per-player minutes, points, position, and 3PA rows for one team from an ESPN summary."""
    target = str(team_id)
    rows = []
    for group in summary.get("boxscore", {}).get("players", []):
        if str(group.get("team", {}).get("id", "")) != target:
            continue
        stat_block = (group.get("statistics") or [{}])[0]
        labels = stat_block.get("labels", [])
        for athlete_row in stat_block.get("athletes", []):
            athlete = athlete_row.get("athlete", {})
            pid = str(athlete.get("id") or "")
            name = athlete.get("displayName") or athlete.get("shortName") or ""
            pos = (athlete.get("position") or {}).get("abbreviation") or ""
            stats = dict(zip(labels, athlete_row.get("stats", [])))
            mins = parse_minutes(stats.get("MIN"))
            pts = finite_number(stats.get("PTS"))
            made, attempted = made_attempted(stats.get("3PT"))
            dnp = bool(athlete_row.get("didNotPlay")) or mins is None or mins <= 0
            rows.append({
                "id": pid,
                "name": name,
                "normName": normalize_name(name),
                "position": pos,
                "minutes": float(mins) if not dnp and mins is not None else 0.0,
                "points": float(pts) if not dnp and pts is not None else None,
                "fg3a": float(attempted) if not dnp and attempted is not None else 0.0,
                "fg3m": float(made) if not dnp and made is not None else 0.0,
                "started": bool(athlete_row.get("starter")),
                "didNotPlay": dnp,
            })
    return rows


def _player_recent_profiles(recent_games):
    """Build recent minutes/points/3PA profiles per player across up to 10 recent team games (most recent first)."""
    games = list(recent_games)[:10]
    by_key = {}
    alias_to_key = {}
    for game_idx, game in enumerate(games):
        in_last5 = game_idx < 5
        for p in game.get("players", []):
            pid = str(p.get("id") or "")
            name = p.get("name") or p.get("playerName") or ""
            norm = p.get("normName") or normalize_name(name)
            key = pid or f"name:{norm}"
            if not key or key == "name:":
                continue
            if pid and norm:
                alias_to_key[norm] = key
            prof = by_key.setdefault(key, {
                "id": pid,
                "name": name,
                "normName": norm,
                "position": "",
                "playedMinutes": [],
                "playedPoints": [],
                "playedFg3a": [],
                "gamesInLast5": 0,
                "playedLastGame": False,
            })
            if name and not prof["name"]:
                prof["name"] = name
            if p.get("position") and not prof["position"]:
                prof["position"] = str(p["position"])
            mins = finite_number(p.get("minutes"))
            pts = finite_number(p.get("points"))
            fg3a = finite_number(p.get("fg3a"))
            dnp = bool(p.get("didNotPlay")) or mins is None or mins <= 0
            if not dnp:
                prof["playedMinutes"].append(mins)
                if pts is not None:
                    prof["playedPoints"].append(pts)
                prof["playedFg3a"].append(fg3a if fg3a is not None else 0.0)
                if in_last5:
                    prof["gamesInLast5"] += 1
                if game_idx == 0:
                    prof["playedLastGame"] = True
    return by_key, alias_to_key


def detect_returning_stars(team_id, team_injury_snapshot, recent_games, season_games, active_roster_ids=None):
    """Identify high-usage scorers who missed most of the last 5 games but are no longer Out/Doubtful."""
    tid = str(team_id or "")
    recent5 = sorted(
        recent_games or [],
        key=lambda g: str(g.get("date") or ""),
        reverse=True,
    )[:5]
    recent_profiles, recent_aliases = _player_recent_profiles(recent5)

    roster_set = {str(x) for x in active_roster_ids} if active_roster_ids else None
    status_by_id = {}
    status_by_name = {}
    for entry in (team_injury_snapshot or {}).get("entries", []):
        st = _normalized_status(entry.get("status"))
        pid = str(entry.get("playerId") or "")
        norm = entry.get("normName") or normalize_name(entry.get("player"))
        if pid:
            status_by_id[pid] = st
        if norm:
            status_by_name[norm] = st

    season_profiles = {}
    for game in season_games or []:
        for p in game.get("players", []):
            p_tid = str(p.get("teamId") or "")
            if p_tid and tid and p_tid != tid:
                continue
            pid = str(p.get("id") or "")
            name = p.get("name") or p.get("playerName") or ""
            norm = p.get("normName") or normalize_name(name)
            key = pid or f"name:{norm}"
            if not key or key == "name:":
                continue
            mins = finite_number(p.get("minutes"))
            pts = finite_number(p.get("points"))
            dnp = bool(p.get("didNotPlay")) or mins is None or mins <= 0
            if dnp or pts is None:
                continue
            prof = season_profiles.setdefault(key, {
                "id": pid,
                "name": name,
                "normName": norm,
                "minutes": [],
                "points": [],
            })
            if name and not prof["name"]:
                prof["name"] = name
            prof["minutes"].append(float(mins))
            prof["points"].append(float(pts))

    returning = []
    for key, prof in season_profiles.items():
        gp = len(prof["points"])
        if gp < 3:
            continue
        avg_min = sum(prof["minutes"]) / gp
        avg_pts = sum(prof["points"]) / gp
        if not (avg_pts >= 15.0 or (avg_min >= 28.0 and avg_pts >= 12.0)):
            continue
        pid = prof["id"]
        norm = prof["normName"]
        if roster_set and pid and pid not in roster_set:
            continue
        status = status_by_id.get(pid) or status_by_name.get(norm) or "Healthy"
        if status in ("Out", "Doubtful"):
            continue
        rec_key = pid if pid in recent_profiles else recent_aliases.get(norm, f"name:{norm}")
        rec = recent_profiles.get(rec_key)
        g5 = rec["gamesInLast5"] if rec else 0
        if g5 <= 1:
            returning.append({
                "id": pid,
                "name": prof["name"] or "Unknown",
                "normName": norm,
                "avgMinutes": round(avg_min, 2),
                "avgPoints": round(avg_pts, 2),
                "seasonGames": gp,
                "gamesInLast5": g5,
                "status": status,
            })
    return sorted(returning, key=lambda r: r["avgPoints"], reverse=True)


def classify_team_absences(team_id, team_injury_snapshot, recent_games, season_games=None, active_roster_ids=None):
    """Classify each Out teammate as 'new' vs 'ongoing' and estimate vacated starter minutes."""
    recent = sorted(
        recent_games or [],
        key=lambda g: str(g.get("date") or ""),
        reverse=True,
    )[:10]
    profiles, alias_to_key = _player_recent_profiles(recent)
    entries = (team_injury_snapshot or {}).get("entries", [])

    by_id = {}
    by_name = {}
    new_out = []
    ongoing_out = []
    questionable = []
    doubtful = []
    excluded_keys = set()

    for entry in entries:
        status = _normalized_status(entry.get("status"))
        pid = str(entry.get("playerId") or "")
        norm = entry.get("normName") or normalize_name(entry.get("player"))
        key = pid if pid in profiles else alias_to_key.get(norm, pid or f"name:{norm}")
        prof = profiles.get(key)
        played_mins = prof["playedMinutes"] if prof else []
        played_pts = prof["playedPoints"] if prof else []
        played_fg3a = prof["playedFg3a"] if prof else []
        avg_min = sum(played_mins) / len(played_mins) if played_mins else 0.0
        avg_pts = sum(played_pts) / len(played_pts) if played_pts else None
        avg_3pa = sum(played_fg3a) / len(played_fg3a) if played_fg3a else 0.0
        g5 = prof["gamesInLast5"] if prof else 0
        played_last = prof["playedLastGame"] if prof else False

        record = {
            "id": pid or (prof["id"] if prof else ""),
            "name": entry.get("player") or (prof["name"] if prof else "Unknown"),
            "normName": norm,
            "position": entry.get("position") or (prof["position"] if prof else ""),
            "status": status,
            "detail": entry.get("detail") or "",
            "gamesInLast5": g5,
            "playedLastGame": played_last,
            "recentAppearances": len(played_mins),
            "avgMinutes": round(avg_min, 2),
            "avgPoints": round(avg_pts, 2) if avg_pts is not None else None,
            "avgFg3a": round(avg_3pa, 2),
        }

        if status == "Out":
            is_new = (g5 >= 2) or (played_last and avg_min >= 18.0)
            record["absenceType"] = "new" if is_new else "ongoing"
            if is_new:
                new_out.append(record)
            else:
                ongoing_out.append(record)
            excluded_keys.add(key)
        elif status == "Doubtful":
            record["absenceType"] = "doubtful"
            doubtful.append(record)
            excluded_keys.add(key)
        elif status == "Questionable":
            record["absenceType"] = "questionable"
            questionable.append(record)

        if record["id"]:
            by_id[record["id"]] = record
        if norm:
            by_name[norm] = record

    active_rotation_minutes = 0.0
    for key, prof in profiles.items():
        if key in excluded_keys or not prof["playedMinutes"]:
            continue
        if prof["gamesInLast5"] >= 1:
            active_rotation_minutes += sum(prof["playedMinutes"]) / len(prof["playedMinutes"])

    returning_stars = (
        detect_returning_stars(team_id, team_injury_snapshot, recent, season_games, active_roster_ids=active_roster_ids)
        if season_games
        else []
    )

    return {
        "teamId": str(team_id),
        "source": (team_injury_snapshot or {}).get("source", "none"),
        "officialSubmitted": bool((team_injury_snapshot or {}).get("officialSubmitted")),
        "publishedAt": (team_injury_snapshot or {}).get("publishedAt"),
        "teamSampleGames": len(recent),
        "newOut": sorted(new_out, key=lambda r: r["avgMinutes"], reverse=True),
        "ongoingOut": sorted(ongoing_out, key=lambda r: r["avgMinutes"], reverse=True),
        "questionable": sorted(questionable, key=lambda r: r["avgMinutes"], reverse=True),
        "doubtful": sorted(doubtful, key=lambda r: r["avgMinutes"], reverse=True),
        "returningStars": returning_stars,
        "activeRotationMinutes": round(active_rotation_minutes, 2),
        "byId": by_id,
        "byName": by_name,
    }


def evaluate_injury_adjustment(player_id, player_name, base_minutes, team_absences, player_position=None):
    """Evaluate target player status, Under-trap flag, and position-aware conservative minutes bump."""
    pid = str(player_id or "")
    norm = normalize_name(player_name)
    by_id = (team_absences or {}).get("byId", {})
    by_name = (team_absences or {}).get("byName", {})
    own = by_id.get(pid) or by_name.get(norm)
    status = own["status"] if own else "Healthy"
    base_min = finite_number(base_minutes) or 0.0

    new_teammates = [
        t for t in (team_absences or {}).get("newOut", [])
        if (not pid or t.get("id") != pid) and (not norm or t.get("normName") != norm)
    ]
    vacated_new_minutes = round(sum(t["avgMinutes"] for t in new_teammates), 2)
    vacated_pos_minutes = round(
        sum(t["avgMinutes"] * position_overlap(player_position, t.get("position")) for t in new_teammates),
        2,
    )
    vacated_new_3pa = round(sum(t["avgFg3a"] for t in new_teammates), 2)

    withhold = status in ("Out", "Doubtful")
    new_absence_under_trap = bool(
        not withhold
        and vacated_new_minutes >= MIN_VACATED_NEW_UNDER_TRAP
        and base_min >= MIN_PLAYER_TRAP_MINUTES
    )

    trap_reason = None
    if new_absence_under_trap:
        names = ", ".join(f"{t['name']} ({t['avgMinutes']:.1f}m)" for t in new_teammates[:3])
        trap_reason = (
            f"New starter absence ({names}) -> {vacated_new_minutes:.1f} vacated min; "
            "auto-pass Unders on active rotation."
        )

    minutes_bump = 0.0
    if (
        not withhold
        and vacated_pos_minutes >= MIN_VACATED_NEW_FOR_BUMP
        and base_min >= MIN_PLAYER_BASE_MINUTES
        and base_min < MINUTES_CEILING
    ):
        active_rot = max(
            finite_number((team_absences or {}).get("activeRotationMinutes")) or 0.0,
            ACTIVE_ROTATION_FLOOR,
        )
        share = min(MAX_STARTER_SHARE, base_min / active_rot)
        raw_bump = vacated_pos_minutes * CAPTURE_MULTIPLIER * share
        cap = MAX_BUMP_HEAVY_LOAD if base_min >= 36.0 else MAX_BUMP_STANDARD
        minutes_bump = round(min(cap, max(0.0, MINUTES_CEILING - base_min), raw_bump), 2)

    warnings = []
    if withhold:
        warnings.append(f"Player is listed {status}; projection withheld.")
    elif status == "Questionable":
        warnings.append(f"Player is listed Questionable ({own.get('detail', 'check lineup before tip')}).")
    if trap_reason:
        warnings.append(trap_reason)
    if not (team_absences or {}).get("officialSubmitted"):
        warnings.append("Official NBA injury report not yet submitted for this team; using ESPN injuries fallback.")

    key_gtd = [
        q for q in (team_absences or {}).get("questionable", []) + (team_absences or {}).get("doubtful", [])
        if q.get("avgMinutes", 0) >= 20.0 and q.get("normName") != norm
    ]
    if key_gtd:
        gtd_names = ", ".join(f"{q['name']} ({q['status']}, {q['avgMinutes']:.0f}m)" for q in key_gtd[:3])
        warnings.append(f"Rotation GTD watch: {gtd_names}.")

    return {
        "playerStatus": status,
        "playerDetail": own.get("detail") if own else None,
        "withhold": withhold,
        "baseMinutes": round(base_min, 2),
        "minutesBump": minutes_bump,
        "adjustedMinutes": round(base_min + minutes_bump, 2),
        "vacatedNewMinutes": vacated_new_minutes,
        "vacatedPositionMinutes": vacated_pos_minutes,
        "vacatedNew3pa": vacated_new_3pa,
        "newAbsenceUnderTrap": new_absence_under_trap,
        "trapReason": trap_reason,
        "newOutTeammates": [
            {"name": t["name"], "avgMinutes": t["avgMinutes"], "position": t.get("position", ""), "gamesInLast5": t["gamesInLast5"]}
            for t in new_teammates
        ],
        "ongoingOutCount": len((team_absences or {}).get("ongoingOut", [])),
        "officialSubmitted": bool((team_absences or {}).get("officialSubmitted")),
        "warnings": warnings,
    }


def apply_injury_adjustment(prediction, adjustment):
    """Apply evaluated injury minutes bump proportionally to a 3PM prediction dict."""
    if prediction is None or adjustment is None:
        return prediction
    base_min = finite_number(prediction.get("expectedMinutes")) or 0.0
    base_threes = finite_number(prediction.get("expectedThrees")) or 0.0
    bump = finite_number(adjustment.get("minutesBump")) or 0.0
    if base_min > 0 and bump > 0:
        adj_min = base_min + bump
        adj_threes = base_threes * (adj_min / base_min)
    else:
        adj_min = base_min
        adj_threes = base_threes
    return {
        **prediction,
        "baseExpectedMinutes": base_min,
        "expectedMinutes": adj_min,
        "baseExpectedThrees": base_threes,
        "expectedThrees": adj_threes,
        "injuryAdjustment": adjustment,
    }
