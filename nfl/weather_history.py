"""Historical NFL stadium weather backfill (Open-Meteo Archive) and dome/weather condition-similarity weights.

Backfills actual 3-hour kickoff-window weather (temp, sustained wind, gusts, precipitation, snow)
for completed outdoor NFL games across 2024-2026 so missing schedule temp/wind (e.g. 2026 Wk 5-12)
and rain/snow storms are captured, and provides condition-similarity weights between past games
and the upcoming target game (dome/indoor vs clean outdoor vs moderate vs severe outdoor weather).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from urllib.parse import urlencode
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from nfl.environment import classify_roof
from nfl.model import num
from nfl.model_v2 import ROOT, team_key

ET = ZoneInfo("America/New_York")
DEFAULT_WEATHER_PATH = ROOT / "data" / "nfl-weather" / "historical_weather.json"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# Stadium coordinates (lat, lon) keyed by normalized home team code
TEAM_STADIUM_COORDS = {
    "ARI": (33.5276, -112.2626),
    "ATL": (33.7554, -84.4008),
    "BAL": (39.2780, -76.6227),
    "BUF": (42.7738, -78.7870),
    "CAR": (35.2258, -80.8528),
    "CHI": (41.8623, -87.6167),
    "CIN": (39.0954, -84.5160),
    "CLE": (41.5061, -81.6995),
    "DAL": (32.7473, -97.0945),
    "DEN": (39.7439, -105.0201),
    "DET": (42.3400, -83.0456),
    "GB": (44.5013, -88.0622),
    "HOU": (29.6847, -95.4107),
    "IND": (39.7601, -86.1639),
    "JAX": (30.3239, -81.6373),
    "KC": (39.0489, -94.4839),
    "LA": (33.9535, -118.3392),
    "LAC": (33.9535, -118.3392),
    "LV": (36.0909, -115.1833),
    "MIA": (25.9580, -80.2389),
    "MIN": (44.9736, -93.2575),
    "NE": (42.0909, -71.2643),
    "NO": (29.9511, -90.0812),
    "NYG": (40.8128, -74.0742),
    "NYJ": (40.8128, -74.0742),
    "PHI": (39.9008, -75.1675),
    "PIT": (40.4468, -80.0158),
    "SEA": (47.5952, -122.3316),
    "SF": (37.4033, -121.9694),
    "TB": (27.9759, -82.5033),
    "TEN": (36.1665, -86.7713),
    "WAS": (38.9076, -76.8645),
}

# International / neutral venue overrides keyed by lowercase substring of stadium name
NEUTRAL_STADIUM_COORDS = (
    ("tottenham", (51.6042, -0.0662)),
    ("wembley", (51.5560, -0.2795)),
    ("allianz arena", (48.2188, 11.6247)),
    ("bayern munich", (48.2188, 11.6247)),
    ("arena corinthians", (-23.5453, -46.4742)),
    ("maracana", (-22.9121, -43.2302)),
    ("estadio banorte", (19.3029, -99.1505)),
    ("azteca", (19.3029, -99.1505)),
    ("bernabeu", (40.4530, -3.6883)),
    ("stade de france", (48.9245, 2.3602)),
    ("melbourne cricket", (-37.8200, 144.9834)),
    ("croke park", (53.3607, -6.2512)),
)

PASS_REC_WEIGHTS = {
    "indoor": {
        "indoor": 1.20,
        "outdoor_clean": 1.00,
        "outdoor_moderate": 0.70,
        "outdoor_severe": 0.25,
    },
    "outdoor_clean": {
        "indoor": 1.00,
        "outdoor_clean": 1.15,
        "outdoor_moderate": 0.75,
        "outdoor_severe": 0.30,
    },
    "outdoor_moderate": {
        "indoor": 0.90,
        "outdoor_clean": 1.00,
        "outdoor_moderate": 1.20,
        "outdoor_severe": 0.65,
    },
    "outdoor_severe": {
        "indoor": 0.75,
        "outdoor_clean": 0.85,
        "outdoor_moderate": 1.15,
        "outdoor_severe": 1.35,
    },
}

RUSH_WEIGHTS = {
    "indoor": {
        "indoor": 1.08,
        "outdoor_clean": 1.00,
        "outdoor_moderate": 0.90,
        "outdoor_severe": 0.60,
    },
    "outdoor_clean": {
        "indoor": 1.00,
        "outdoor_clean": 1.06,
        "outdoor_moderate": 0.92,
        "outdoor_severe": 0.65,
    },
    "outdoor_moderate": {
        "indoor": 0.95,
        "outdoor_clean": 1.00,
        "outdoor_moderate": 1.08,
        "outdoor_severe": 0.85,
    },
    "outdoor_severe": {
        "indoor": 0.85,
        "outdoor_clean": 0.90,
        "outdoor_moderate": 1.08,
        "outdoor_severe": 1.18,
    },
}


def stadium_coords(home_team, stadium_name=None, location=None):
    """Return (lat, lon) for an NFL stadium, handling international/neutral sites."""
    name = str(stadium_name or "").casefold()
    for kw, coords in NEUTRAL_STADIUM_COORDS:
        if kw in name:
            return coords
    return TEAM_STADIUM_COORDS.get(team_key(home_team))


def classify_weather_condition(is_indoor, wind_mph=None, gust_mph=None, precip_in=None, snow_in=None, temp_f=None):
    """Classify game weather into indoor / outdoor_clean / outdoor_moderate / outdoor_severe + severity score."""
    if is_indoor:
        return "indoor", 0.0
    w = num(wind_mph)
    g = num(gust_mph)
    p = num(precip_in)
    sn = num(snow_in)
    t = num(temp_f)

    severe = (
        (w is not None and w >= 15.0)
        or (g is not None and g >= 30.0)
        or (p is not None and p >= 0.15)
        or (sn is not None and sn >= 0.25)
        or (t is not None and t <= 25.0 and w is not None and w >= 10.0)
    )
    if severe:
        return "outdoor_severe", 1.0

    moderate = (
        (w is not None and w >= 12.0)
        or (g is not None and g >= 22.0)
        or (p is not None and p >= 0.05)
        or (sn is not None and sn >= 0.05)
        or (t is not None and t <= 35.0)
    )
    if moderate:
        return "outdoor_moderate", 0.5

    return "outdoor_clean", 0.0


def classify_target_condition(game, live_weather=None, hist_weather=None):
    """Classify the target game's weather bucket (indoor, outdoor_clean, outdoor_moderate, outdoor_severe)."""
    if hist_weather and hist_weather.get("condition"):
        return hist_weather["condition"]
    roof_raw = str((game or {}).get("roof") or "").strip().lower()
    if roof_raw in {"dome", "closed"}:
        is_indoor = True
    elif roof_raw in {"outdoors", "open"}:
        is_indoor = False
    else:
        rt = (live_weather or {}).get("roof_type") or classify_roof(
            {"fullName": (game or {}).get("stadium")}, (game or {}).get("home_team")
        )
        is_indoor = rt in ("dome", "retractable")

    if is_indoor:
        return "indoor"

    wind = num((game or {}).get("wind"))
    temp = num((game or {}).get("temp"))
    gust = None
    precip = None
    snow = None
    if live_weather:
        vals = (live_weather.get("forecast") or {}).get("values") or {}
        if vals.get("wind_speed_10m") is not None:
            wind = num(vals.get("wind_speed_10m"))
        if vals.get("wind_gusts_10m") is not None:
            gust = num(vals.get("wind_gusts_10m"))
        if vals.get("temperature_2m") is not None:
            temp = num(vals.get("temperature_2m"))
        # Forecast hourly precipitation is 1 hour; scale ~2.5x to approximate 3-hour game window
        if vals.get("precipitation") is not None:
            precip = (num(vals.get("precipitation")) or 0.0) * 2.5
        if vals.get("snowfall") is not None:
            snow = (num(vals.get("snowfall")) or 0.0) * 2.5
    cond, _ = classify_weather_condition(False, wind, gust, precip, snow, temp)
    return cond


def condition_similarity_weight(past_condition, target_condition, market):
    """Return similarity multiplier for a past game relative to the target game's dome/weather bucket."""
    if not past_condition or not target_condition:
        return 1.0
    table = RUSH_WEIGHTS if market == "rushing_yards" else PASS_REC_WEIGHTS
    row = table.get(target_condition)
    if not row:
        return 1.0
    return float(row.get(past_condition, 1.0))


def _fetch_open_meteo_hourly(lat, lon, start_date, end_date, use_forecast=False):
    base = FORECAST_URL if use_forecast else ARCHIVE_URL
    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "hourly": "temperature_2m,precipitation,rain,snowfall,wind_speed_10m,wind_gusts_10m",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "America/New_York",
    }
    if use_forecast:
        params["past_days"] = 7
        params["forecast_days"] = 1
    else:
        params["start_date"] = start_date
        params["end_date"] = end_date
    url = base + "?" + urlencode(params)
    data = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AGBets/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode())
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except Exception:
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    hourly = (data or {}).get("hourly") or {}
    times = hourly.get("time") or []
    index = {}
    for i, ts in enumerate(times):
        index[ts] = {
            "temp": num((hourly.get("temperature_2m") or [None])[i]) if i < len(hourly.get("temperature_2m") or []) else None,
            "wind": num((hourly.get("wind_speed_10m") or [None])[i]) if i < len(hourly.get("wind_speed_10m") or []) else None,
            "gust": num((hourly.get("wind_gusts_10m") or [None])[i]) if i < len(hourly.get("wind_gusts_10m") or []) else None,
            "precip": num((hourly.get("precipitation") or [None])[i]) if i < len(hourly.get("precipitation") or []) else None,
            "snow": num((hourly.get("snowfall") or [None])[i]) if i < len(hourly.get("snowfall") or []) else None,
        }
    return index


def _kickoff_window_keys(gameday, gametime):
    """Return 3 hourly ISO keys (YYYY-MM-DDTHH:00) in America/New_York covering a game's 3-hour window."""
    hour = 13
    if gametime and ":" in str(gametime):
        try:
            hour = int(str(gametime).split(":")[0])
        except ValueError:
            hour = 13
    base = datetime.fromisoformat(f"{gameday[:10]}T{hour:02d}:00:00")
    return [(base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:00") for h in (0, 1, 2)]


def refresh_historical_weather(history_dir=None, out_path=None, seasons=(2024, 2025, 2026), force=False):
    """Fetch and cache kickoff-window historical weather for all completed 2024-2026 regular-season games."""
    history_dir = Path(history_dir or ROOT / "data" / "nfl-history")
    out_path = Path(out_path or DEFAULT_WEATHER_PATH)

    existing = {}
    if out_path.is_file() and not force:
        try:
            existing = json.loads(out_path.read_text()).get("games", {})
        except (OSError, ValueError):
            existing = {}

    completed_games = []
    for season in seasons:
        path = history_dir / f"{season}-schedules.csv"
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for g in csv.DictReader(handle):
                if str(g.get("season")) != str(season) or g.get("game_type") != "REG":
                    continue
                if num(g.get("home_score")) is None or num(g.get("away_score")) is None:
                    continue
                completed_games.append(g)

    outdoor_groups = defaultdict(list)
    updated_count = 0
    for g in completed_games:
        gid = g["game_id"]
        if gid in existing and existing[gid].get("condition") and not force:
            continue
        roof_raw = str(g.get("roof") or "").strip().lower()
        if roof_raw in {"dome", "closed"}:
            existing[gid] = {
                "game_id": gid,
                "season": int(g["season"]),
                "week": int(num(g["week"]) or 0),
                "gameday": g["gameday"],
                "roof": roof_raw,
                "is_indoor": True,
                "temp_f": 70.0,
                "wind_mph": 0.0,
                "gust_mph": 0.0,
                "precip_in": 0.0,
                "snow_in": 0.0,
                "condition": "indoor",
                "severity": 0.0,
                "source": "roof_indoor",
            }
            updated_count += 1
            continue
        coords = stadium_coords(g.get("home_team"), g.get("stadium"), g.get("location"))
        if not coords:
            continue
        outdoor_groups[(coords[0], coords[1])].append(g)

    errors = []
    today_et = datetime.now(ET).date()
    archive_cutoff = today_et - timedelta(days=2)

    def _fetch_group(item):
        (lat, lon), group = item
        dates = sorted({g["gameday"][:10] for g in group if g.get("gameday")})
        if not dates:
            return [], None
        start_d, end_d = dates[0], min(dates[-1], archive_cutoff.isoformat())
        hourly = {}
        try:
            if start_d <= end_d:
                end_plus = (datetime.fromisoformat(end_d).date() + timedelta(days=1)).isoformat()
                hourly.update(_fetch_open_meteo_hourly(lat, lon, start_d, min(end_plus, today_et.isoformat()), use_forecast=False))
            if dates[-1] > archive_cutoff.isoformat():
                hourly.update(_fetch_open_meteo_hourly(lat, lon, dates[0], dates[-1], use_forecast=True))
        except Exception as exc:
            return [], f"({lat},{lon}): {type(exc).__name__}: {exc}"

        results = []
        for g in group:
            keys = _kickoff_window_keys(g["gameday"], g.get("gametime"))
            samples = [hourly[k] for k in keys if k in hourly]
            temps = [s["temp"] for s in samples if s["temp"] is not None]
            winds = [s["wind"] for s in samples if s["wind"] is not None]
            gusts = [s["gust"] for s in samples if s["gust"] is not None]
            precips = [s["precip"] for s in samples if s["precip"] is not None]
            snows = [s["snow"] for s in samples if s["snow"] is not None]

            temp_f = round(sum(temps) / len(temps), 1) if temps else num(g.get("temp"))
            wind_mph = round(sum(winds) / len(winds), 1) if winds else num(g.get("wind"))
            gust_mph = round(max(gusts), 1) if gusts else None
            precip_in = round(sum(precips), 3) if precips else None
            snow_in = round(sum(snows), 3) if snows else None
            cond, sev = classify_weather_condition(False, wind_mph, gust_mph, precip_in, snow_in, temp_f)
            results.append({
                "game_id": g["game_id"],
                "season": int(g["season"]),
                "week": int(num(g["week"]) or 0),
                "gameday": g["gameday"],
                "roof": str(g.get("roof") or "outdoors").strip().lower() or "outdoors",
                "is_indoor": False,
                "temp_f": temp_f,
                "wind_mph": wind_mph,
                "gust_mph": gust_mph,
                "precip_in": precip_in,
                "snow_in": snow_in,
                "condition": cond,
                "severity": sev,
                "source": "open_meteo_archive" if samples else "schedule_fallback",
            })
        return results, None

    if outdoor_groups:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for rows, err in pool.map(_fetch_group, list(outdoor_groups.items())):
                if err:
                    errors.append(err)
                for r in rows:
                    existing[r["game_id"]] = r
                    updated_count += 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "games_count": len(existing),
        "errors": errors,
        "games": existing,
    }
    tmp.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
    tmp.replace(out_path)
    return {
        "updated": updated_count,
        "total_games": len(existing),
        "errors": errors,
        "path": str(out_path),
    }


def load_historical_weather(path=None):
    """Load cached historical game weather keyed by nflverse game_id."""
    p = Path(path or DEFAULT_WEATHER_PATH)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text())
        return data.get("games", {}) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    summary = refresh_historical_weather(force=args.force)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
