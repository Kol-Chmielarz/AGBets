"""Strictly prior-only NFL v4 features: position-specific defense, NGS, weather, and QB context."""
from __future__ import annotations

from collections import defaultdict
import csv
import gzip
from pathlib import Path
import statistics

from nfl.environment import classify_roof
from nfl.model import game_day, num
from nfl.model_v2 import ROOT, load_dataset, team_key
from nfl.weather_history import classify_target_condition, load_historical_weather

EXTRA_STAT_COLS = (
    "position_group",
    "passing_cpoe",
    "passing_air_yards",
    "passing_epa",
    "rushing_epa",
    "receiving_air_yards",
    "receiving_yards_after_catch",
    "target_share",
    "air_yards_share",
    "wopr",
    "sacks_suffered",
)

POS_BUCKETS = {"RB", "HB", "FB", "WR", "TE", "QB"}


def _mean(values):
    clean = [v for v in values if v is not None]
    return statistics.fmean(clean) if clean else None


def normalize_pos_bucket(position, position_group=None):
    pos = str(position or position_group or "").strip().upper()
    if pos in {"RB", "HB", "FB"}:
        return "RB"
    if pos == "WR":
        return "WR"
    if pos == "TE":
        return "TE"
    if pos == "QB":
        return "QB"
    return "OTHER"


def load_ngs_data(advanced_dir, seasons=(2024, 2025, 2026)):
    """Load weekly Next Gen Stats strictly excluding season-summary week == 0 rows."""
    adv_dir = Path(advanced_dir)
    wanted = {int(s) for s in seasons}
    ngs = {"rushing": defaultdict(list), "receiving": defaultdict(list), "passing": defaultdict(list)}
    specs = {
        "rushing": (
            "ngs_rushing.csv.gz",
            {
                "ngs_ryoe_per_att": "rush_yards_over_expected_per_att",
                "ngs_eight_box_pct": "percent_attempts_gte_eight_defenders",
                "ngs_rush_eff": "efficiency",
            },
        ),
        "receiving": (
            "ngs_receiving.csv.gz",
            {
                "ngs_separation": "avg_separation",
                "ngs_air_yards_share": "percent_share_of_intended_air_yards",
                "ngs_yac_above_exp": "avg_yac_above_expectation",
                "ngs_cushion": "avg_cushion",
            },
        ),
        "passing": (
            "ngs_passing.csv.gz",
            {
                "ngs_cpoe": "completion_percentage_above_expectation",
                "ngs_intended_air_yards": "avg_intended_air_yards",
                "ngs_time_to_throw": "avg_time_to_throw",
            },
        ),
    }
    for kind, (filename, col_map) in specs.items():
        path = adv_dir / filename
        if not path.is_file():
            continue
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("season_type") or "").upper() != "REG":
                    continue
                season = num(row.get("season"))
                week = num(row.get("week"))
                pid = str(row.get("player_gsis_id") or "").strip()
                if not pid or season is None or week is None:
                    continue
                season_i, week_i = int(season), int(week)
                # CRITICAL: week == 0 is the full-season summary row — never include!
                if season_i not in wanted or week_i <= 0:
                    continue
                metrics = {dst: num(row.get(src)) for dst, src in col_map.items()}
                ngs[kind][pid].append({"season": season_i, "week": week_i, **metrics})
        for pid in ngs[kind]:
            ngs[kind][pid].sort(key=lambda r: (r["season"], r["week"]))
    return ngs


def ngs_features_before(ngs_index, kind, player_id, target_season, target_week, window=5):
    """Strictly prior weekly NGS rolling means (season/week strictly before target)."""
    rows = ngs_index.get(kind, {}).get(str(player_id), [])
    target_key = (int(target_season), int(target_week))
    prior = [r for r in rows if (r["season"], r["week"]) < target_key][-window:]
    if kind == "rushing":
        keys = ("ngs_ryoe_per_att", "ngs_eight_box_pct", "ngs_rush_eff")
    elif kind == "receiving":
        keys = ("ngs_separation", "ngs_air_yards_share", "ngs_yac_above_exp", "ngs_cushion")
    else:
        keys = ("ngs_cpoe", "ngs_intended_air_yards", "ngs_time_to_throw")
    return {k: _mean([r.get(k) for r in prior]) for k in keys}


def load_rich_nfl_data(data_dir=None, advanced_dir=None, overlay_path=None, seasons=(2024, 2025, 2026), as_of=None):
    """Load base v2 dataset enriched with extra player_stats columns, ESPN<->GSIS IDs, and NGS."""
    data_dir = Path(data_dir or ROOT / "data" / "nfl-history")
    advanced_dir = Path(advanced_dir or data_dir.parent / "nfl-advanced")
    overlay = Path(overlay_path) if overlay_path else (data_dir.parent / "nfl-reconciliation" / "overlay.json")
    dataset = load_dataset(data_dir, overlay_path=overlay if overlay.exists() else None, seasons=seasons, as_of=as_of)

    extra_by_key = {}
    espn_to_gsis = {}
    gsis_to_espn = {}
    for season in seasons:
        roster_path = data_dir / f"{season}-rosters.csv"
        if roster_path.is_file():
            with roster_path.open(encoding="utf-8-sig", newline="") as handle:
                for r in csv.DictReader(handle):
                    gsis = str(r.get("gsis_id") or "").strip()
                    espn = str(r.get("espn_id") or "").strip()
                    if espn.endswith(".0"):
                        espn = espn[:-2]
                    if gsis and espn:
                        espn_to_gsis[espn] = gsis
                        gsis_to_espn[gsis] = espn
        ps_path = data_dir / f"{season}-player_stats.csv"
        if ps_path.is_file():
            with ps_path.open(encoding="utf-8-sig", newline="") as handle:
                for r in csv.DictReader(handle):
                    if str(r.get("season_type") or "").upper() != "REG":
                        continue
                    pid = str(r.get("player_id") or "").strip()
                    gid = str(r.get("game_id") or "").strip()
                    if not pid or not gid:
                        continue
                    extra = {}
                    for col in EXTRA_STAT_COLS:
                        extra[col] = r.get(col) if col == "position_group" else num(r.get(col))
                    extra_by_key[(pid, gid)] = extra

    weather_hist = load_historical_weather(data_dir.parent / "nfl-weather" / "historical_weather.json")
    for row in dataset["rows"]:
        extra = extra_by_key.get((row["player_id"], row["event_id"]), {})
        row["extra"] = extra
        row["pos_bucket"] = normalize_pos_bucket(row.get("position"), extra.get("position_group"))
        wrec = weather_hist.get(row["event_id"])
        row["weather_condition"] = (
            wrec["condition"]
            if (wrec and wrec.get("condition"))
            else classify_target_condition(dataset["games"].get(row["event_id"]))
        )

    team_game_qb = build_team_game_qb_map(dataset["rows"], dataset["games"])
    for row in dataset["rows"]:
        gqb = team_game_qb.get((row["event_id"], team_key(row.get("team"))))
        row["game_qb_id"] = gqb
        att = num((row.get("stats") or {}).get("passing_attempts")) or 0.0
        row["qb_is_primary_passer"] = bool(
            row.get("pos_bucket") == "QB" and gqb and row.get("player_id") == gqb and att >= 15.0
        )

    dataset["team_game_qb"] = team_game_qb
    dataset["espn_to_gsis"] = espn_to_gsis
    dataset["gsis_to_espn"] = gsis_to_espn
    dataset["ngs"] = load_ngs_data(advanced_dir, seasons=seasons)
    dataset["weather_history"] = weather_hist
    return dataset


QB_PASSING_MARKETS = {"completions", "passing_yards"}
QB_SKILL_MARKETS = {"receptions", "receiving_yards", "rushing_yards"}


def build_team_game_qb_map(rows, games=None):
    """Map (event_id, team) -> actual primary passing-attempts QB from boxscores, with schedule fallback."""
    candidates = defaultdict(list)
    for r in rows or []:
        if (r.get("pos_bucket") or normalize_pos_bucket(r.get("position"))) != "QB":
            continue
        eid = r.get("event_id")
        team = team_key(r.get("team"))
        pid = str(r.get("player_id") or "").strip()
        if not eid or not team or not pid:
            continue
        st = r.get("stats") or {}
        att = num(st.get("passing_attempts")) or 0.0
        if att <= 0.0:
            continue
        yds = num(st.get("passing_yards")) or 0.0
        candidates[(eid, team)].append((att, yds, pid))

    result = {}
    for key, lst in candidates.items():
        lst.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        result[key] = lst[0][2]

    for gid, g in (games or {}).items():
        if not isinstance(g, dict):
            continue
        for side in ("home", "away"):
            t = team_key(g.get(f"{side}_team"))
            qid = str(g.get(f"{side}_qb_id") or "").strip()
            if t and qid and (gid, t) not in result:
                result[(gid, t)] = qid
    return result


def resolve_target_qb(game, team, team_game_qb=None, override_qb_id=None):
    """Resolve target QB for (game, team): actual primary passer on completed games, schedule QB pregame."""
    if override_qb_id:
        return str(override_qb_id).strip()
    if not game:
        return None
    t = team_key(team)
    gid = game.get("game_id")
    is_home = t == team_key(game.get("home_team"))
    sched_qb = str(game.get("home_qb_id" if is_home else "away_qb_id") or "").strip() or None
    completed = game.get("home_score") is not None and str(game.get("home_score")).strip() != ""
    if completed and team_game_qb and (gid, t) in team_game_qb:
        return team_game_qb[(gid, t)]
    if sched_qb:
        return sched_qb
    return (team_game_qb or {}).get((gid, t))


def is_backup_qb_before(team_game_qb, games, team, target_qb_id, season, cutoff_date):
    """Strictly prior-only: True if another QB started strictly more games earlier this season for team."""
    if not target_qb_id or not games or not team_game_qb:
        return False
    t = team_key(team)
    cutoff = game_day(cutoff_date)
    if cutoff is None:
        return False
    counts = defaultdict(int)
    for gid, g in games.items():
        if int(num(g.get("season")) or 0) != int(season):
            continue
        gday = game_day(g.get("gameday"))
        if gday is None or gday >= cutoff:
            continue
        if t not in (team_key(g.get("home_team")), team_key(g.get("away_team"))):
            continue
        qid = team_game_qb.get((gid, t))
        if qid:
            counts[qid] += 1
    if not counts:
        return False
    top_count = max(counts.values())
    return counts.get(str(target_qb_id), 0) < top_count


def qb_similarity_weight(row, target_qb_id, market, target_qb_is_backup=False):
    """Multiplicative historical-game weight based on QB situation match and starter vs relief role."""
    if market in QB_PASSING_MARKETS:
        if "qb_is_primary_passer" in row:
            return 1.0 if row.get("qb_is_primary_passer") else 0.15
        att = num((row.get("stats") or {}).get("passing_attempts"))
        if att is not None:
            return 1.0 if att >= 15.0 else 0.15
        return 1.0
    if market in QB_SKILL_MARKETS:
        row_qb = row.get("game_qb_id")
        if not target_qb_id or not row_qb:
            return 1.0
        if str(row_qb) == str(target_qb_id):
            return 1.35 if target_qb_is_backup else 1.0
        return 0.40
    return 1.0


class PositionDefenseIndex:
    """Strictly prior-day position-specific opponent defense allowed (RB rush != QB scrambles)."""

    def __init__(self, rows):
        by_game_def = defaultdict(lambda: {
            "date": None,
            "rb_rush_yds": 0.0,
            "rb_carries": 0.0,
            "wr_rec_yds": 0.0,
            "wr_receptions": 0.0,
            "te_rec_yds": 0.0,
            "te_receptions": 0.0,
            "rb_rec_yds": 0.0,
            "rb_receptions": 0.0,
            "qb_pass_yds": 0.0,
            "qb_completions": 0.0,
            "qb_attempts": 0.0,
        })
        for r in rows:
            eid = r.get("event_id")
            opp = team_key(r.get("opponent"))
            day = game_day(r.get("date"))
            if not eid or not opp or day is None:
                continue
            slot = by_game_def[(eid, opp)]
            slot["date"] = day
            bucket = r.get("pos_bucket") or normalize_pos_bucket(r.get("position"))
            st = r.get("stats") or {}
            if bucket == "RB":
                slot["rb_rush_yds"] += num(st.get("rushing_yards")) or 0.0
                slot["rb_carries"] += num(st.get("rushing_attempts")) or 0.0
                slot["rb_rec_yds"] += num(st.get("receiving_yards")) or 0.0
                slot["rb_receptions"] += num(st.get("receptions")) or 0.0
            elif bucket == "WR":
                slot["wr_rec_yds"] += num(st.get("receiving_yards")) or 0.0
                slot["wr_receptions"] += num(st.get("receptions")) or 0.0
            elif bucket == "TE":
                slot["te_rec_yds"] += num(st.get("receiving_yards")) or 0.0
                slot["te_receptions"] += num(st.get("receptions")) or 0.0
            elif bucket == "QB":
                slot["qb_pass_yds"] += num(st.get("passing_yards")) or 0.0
                slot["qb_completions"] += num(st.get("completions")) or 0.0
                slot["qb_attempts"] += num(st.get("passing_attempts")) or 0.0

        self.by_team = defaultdict(list)
        self.all_games = []
        for (_, opp), slot in by_game_def.items():
            rec = {"team": opp, **slot}
            self.by_team[opp].append(rec)
            self.all_games.append(rec)
        for opp in self.by_team:
            self.by_team[opp].sort(key=lambda r: r["date"])
        self.all_games.sort(key=lambda r: r["date"])

    def features_before(self, defense_team, pos_bucket, cutoff_date):
        cutoff = game_day(cutoff_date)
        opp = team_key(defense_team)
        prior = [r for r in self.by_team.get(opp, []) if r["date"] < cutoff]
        recent5 = prior[-5:]
        recent10 = prior[-10:]
        league = [r for r in self.all_games if r["date"] < cutoff][-256:]

        def _ratio(field):
            o5 = _mean([r[field] for r in recent5])
            lg = _mean([r[field] for r in league])
            return (o5 / lg) if (o5 is not None and lg and lg > 0) else None

        rb_yds5 = sum(r["rb_rush_yds"] for r in recent5)
        rb_car5 = sum(r["rb_carries"] for r in recent5)
        pos_prefix = "wr" if pos_bucket == "WR" else "te" if pos_bucket == "TE" else "rb"

        return {
            "opp_rb_rush_yds5": _mean([r["rb_rush_yds"] for r in recent5]),
            "opp_rb_rush_yds10": _mean([r["rb_rush_yds"] for r in recent10]),
            "opp_rb_rush_yds_ratio": _ratio("rb_rush_yds"),
            "opp_rb_ypc_allowed5": (rb_yds5 / rb_car5) if rb_car5 > 0 else None,
            "opp_pass_yds_ratio": _ratio("qb_pass_yds"),
            "opp_comp_ratio": _ratio("qb_completions"),
            "opp_pos_rec_yds_ratio": _ratio(f"{pos_prefix}_rec_yds"),
            "opp_pos_rec_ratio": _ratio(f"{pos_prefix}_receptions"),
        }


class QbProfileIndex:
    """Strictly prior-day QB mobility and passing-volume index keyed by QB gsis_id."""

    def __init__(self, rows):
        self.by_qb = defaultdict(list)
        for r in rows:
            if (r.get("pos_bucket") or normalize_pos_bucket(r.get("position"))) != "QB":
                continue
            day = game_day(r.get("date"))
            if day is None:
                continue
            st = r.get("stats") or {}
            att = num(st.get("passing_attempts")) or 0.0
            if att < 5.0:
                continue
            self.by_qb[r["player_id"]].append({
                "date": day,
                "is_start": att >= 15.0,
                "rush_yds": num(st.get("rushing_yards")) or 0.0,
                "pass_yds": num(st.get("passing_yards")) or 0.0,
            })
        for qb_id in self.by_qb:
            self.by_qb[qb_id].sort(key=lambda r: r["date"])

    def stats_before(self, qb_id, cutoff_date, window=5):
        if not qb_id:
            return {"qb_prior_rush_ypg": None, "qb_prior_pass_ypg": None}
        cutoff = game_day(cutoff_date)
        all_prior = [r for r in self.by_qb.get(str(qb_id), []) if r["date"] < cutoff]
        if not all_prior:
            return {"qb_prior_rush_ypg": None, "qb_prior_pass_ypg": None}
        starts = [r for r in all_prior if r.get("is_start")]
        prior = (starts if starts else all_prior)[-window:]
        return {
            "qb_prior_rush_ypg": _mean([r["rush_yds"] for r in prior]),
            "qb_prior_pass_ypg": _mean([r["pass_yds"] for r in prior]),
        }


def game_env_v4(game, team, qb_changed=None, qb_index=None, live_weather=None, hist_weather=None, target_qb_id=None):
    """Strictly pregame Vegas, roof, weather (wind/temp/precip/severity), and starting-QB profile features."""
    if not game:
        return {
            "vegas_total": None,
            "vegas_team_spread": None,
            "vegas_implied_team_total": None,
            "vegas_implied_opp_total": None,
            "is_indoor": None,
            "is_div_game": None,
            "effective_wind": None,
            "high_wind": None,
            "cold_temp": None,
            "weather_severity": None,
            "target_condition": None,
            "qb_changed": qb_changed,
            "qb_prior_rush_ypg": None,
            "qb_prior_pass_ypg": None,
        }
    team = team_key(team)
    is_home = team == team_key(game.get("home_team"))
    total_line = num(game.get("total_line"))
    raw_spread = num(game.get("spread_line"))
    team_spread = (-raw_spread if is_home else raw_spread) if raw_spread is not None else None
    imp_own = (total_line - team_spread) / 2.0 if (total_line is not None and team_spread is not None) else None
    imp_opp = (total_line + team_spread) / 2.0 if (total_line is not None and team_spread is not None) else None

    roof_raw = str(game.get("roof") or "").strip().lower()
    if roof_raw in {"dome", "closed"}:
        is_indoor = 1.0
    elif roof_raw in {"outdoors", "open"}:
        is_indoor = 0.0
    else:
        inferred = classify_roof({"fullName": game.get("stadium")}, game.get("home_team"))
        is_indoor = 1.0 if inferred == "dome" else 0.0 if inferred == "outdoors" else None

    div_raw = str(game.get("div_game") or "").strip()
    is_div = 1.0 if div_raw == "1" else 0.0 if div_raw == "0" else None

    wind_val = num(game.get("wind"))
    temp_val = num(game.get("temp"))
    if hist_weather and not live_weather:
        if wind_val is None and hist_weather.get("wind_mph") is not None:
            wind_val = num(hist_weather.get("wind_mph"))
        if temp_val is None and hist_weather.get("temp_f") is not None:
            temp_val = num(hist_weather.get("temp_f"))
    if live_weather:
        vals = (live_weather.get("forecast") or {}).get("values") or {}
        if vals.get("wind_speed_10m") is not None:
            wind_val = num(vals.get("wind_speed_10m"))
        if vals.get("temperature_2m") is not None:
            temp_val = num(vals.get("temperature_2m"))

    target_condition = classify_target_condition(
        game,
        live_weather=live_weather,
        hist_weather=None if live_weather else hist_weather,
    )
    weather_severity = (
        1.0 if target_condition == "outdoor_severe"
        else 0.5 if target_condition == "outdoor_moderate"
        else 0.0
    )

    if is_indoor == 1.0 or target_condition == "indoor":
        effective_wind = 0.0
        high_wind = 0.0
        cold_temp = 0.0
    else:
        effective_wind = wind_val
        high_wind = (
            float((wind_val is not None and wind_val >= 15.0) or target_condition == "outdoor_severe")
            if (wind_val is not None or target_condition == "outdoor_severe")
            else None
        )
        cold_temp = float(temp_val <= 35.0) if temp_val is not None else None

    qb_id = target_qb_id or (game.get("home_qb_id") if is_home else game.get("away_qb_id"))
    qb_stats = qb_index.stats_before(qb_id, game.get("gameday")) if qb_index else {"qb_prior_rush_ypg": None, "qb_prior_pass_ypg": None}

    return {
        "vegas_total": total_line,
        "vegas_team_spread": team_spread,
        "vegas_implied_team_total": imp_own,
        "vegas_implied_opp_total": imp_opp,
        "is_indoor": is_indoor,
        "is_div_game": is_div,
        "effective_wind": effective_wind,
        "high_wind": high_wind,
        "cold_temp": cold_temp,
        "weather_severity": weather_severity,
        "target_condition": target_condition,
        "target_qb_id": qb_id,
        "qb_changed": qb_changed,
        **qb_stats,
    }
