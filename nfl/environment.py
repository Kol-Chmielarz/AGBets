"""Current venue-area forecasts. Never a substitute for archived pregame weather."""
from datetime import datetime, timezone
from urllib.parse import urlencode
from nfl.context import parse_date

STATES = {"AZ":"Arizona","CA":"California","CO":"Colorado","FL":"Florida","GA":"Georgia","IL":"Illinois","IN":"Indiana","LA":"Louisiana","MA":"Massachusetts","MD":"Maryland","MI":"Michigan","MN":"Minnesota","MO":"Missouri","NC":"North Carolina","NJ":"New Jersey","NV":"Nevada","NY":"New York","OH":"Ohio","PA":"Pennsylvania","TN":"Tennessee","TX":"Texas","WA":"Washington","WI":"Wisconsin"}
COUNTRIES = {"USA":"US","United States":"US","United Kingdom":"GB","England":"GB","Germany":"DE","Ireland":"IE","Spain":"ES","Mexico":"MX","Brazil":"BR","Australia":"AU"}

STADIUM_ROOF_BY_TEAM = {
    "DET": "dome", "MIN": "dome", "NO": "dome", "LV": "dome", "LAR": "dome", "LA": "dome", "LAC": "dome",
    "IND": "retractable", "ATL": "retractable", "DAL": "retractable", "ARI": "retractable", "HOU": "retractable",
    "BUF": "outdoors", "MIA": "outdoors", "NE": "outdoors", "NYJ": "outdoors", "NYG": "outdoors",
    "BAL": "outdoors", "CIN": "outdoors", "CLE": "outdoors", "PIT": "outdoors",
    "JAX": "outdoors", "JAC": "outdoors", "TEN": "outdoors", "DEN": "outdoors", "KC": "outdoors",
    "PHI": "outdoors", "WAS": "outdoors", "WSH": "outdoors", "CHI": "outdoors", "GB": "outdoors",
    "CAR": "outdoors", "TB": "outdoors", "SF": "outdoors", "SEA": "outdoors",
}
STADIUM_ROOF_KEYWORDS = (
    ("ford field", "dome"), ("u.s. bank", "dome"), ("caesars superdome", "dome"), ("superdome", "dome"),
    ("allegiant stadium", "dome"), ("sofi stadium", "dome"),
    ("lucas oil", "retractable"), ("mercedes-benz stadium", "retractable"), ("at&t stadium", "retractable"),
    ("state farm stadium", "retractable"), ("nrg stadium", "retractable"),
    ("highmark", "outdoors"), ("hard rock stadium", "outdoors"), ("gillette", "outdoors"), ("metlife", "outdoors"),
    ("m&t bank", "outdoors"), ("paycor", "outdoors"), ("huntington bank", "outdoors"), ("acrisure", "outdoors"),
    ("everbank", "outdoors"), ("nissan stadium", "outdoors"), ("empower field", "outdoors"), ("arrowhead", "outdoors"),
    ("lincoln financial", "outdoors"), ("northwest stadium", "outdoors"), ("soldier field", "outdoors"),
    ("lambeau", "outdoors"), ("bank of america", "outdoors"), ("raymond james", "outdoors"),
    ("levi's", "outdoors"), ("lumen field", "outdoors"),
)


def classify_roof(venue, home_abbr=None):
    venue = venue or {}
    name = str(venue.get("fullName") or "").casefold()
    for keyword, roof_type in STADIUM_ROOF_KEYWORDS:
        if keyword in name:
            return roof_type
    if home_abbr and str(home_abbr).upper() in STADIUM_ROOF_BY_TEAM:
        return STADIUM_ROOF_BY_TEAM[str(home_abbr).upper()]
    if venue.get("indoor") is True:
        return "dome"
    if venue.get("indoor") is False:
        return "outdoors"
    return "unknown"


def weather_flags(forecast, roof_type):
    if not forecast or roof_type in ("dome", "retractable"):
        return []
    vals = forecast.get("values") or {}
    flags = []
    wind = vals.get("wind_speed_10m")
    gusts = vals.get("wind_gusts_10m")
    precip_prob = vals.get("precipitation_probability")
    precip = vals.get("precipitation")
    temp = vals.get("temperature_2m")
    if (wind is not None and wind >= 15) or (gusts is not None and gusts >= 30):
        flags.append("high_wind")
    if (precip_prob is not None and precip_prob >= 50) or (precip is not None and precip > 0.02):
        flags.append("precipitation")
    if temp is not None and temp <= 32:
        flags.append("cold")
    return flags


def select_location(results, address):
    country = COUNTRIES.get(address.get("country"), address.get("country"))
    city = str(address.get("city", "")).casefold()
    state = STATES.get(address.get("state"), address.get("state"))
    candidates = [r for r in results if r.get("country_code") == country and str(r.get("name", "")).casefold() == city]
    if country == "US" and state:
        candidates = [r for r in candidates if r.get("admin1") == state]
    if len(candidates) > 1:
        # A venue's city can share its name with a neighborhood (GeoNames PPLX).
        # Prefer a unique populated place/city only when all alternatives are
        # explicitly sections of another place; unknown kinds remain ambiguous.
        cities = [r for r in candidates if r.get("feature_code") in {"PPL", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLC"}]
        if len(cities) == 1 and all(r is cities[0] or r.get("feature_code") == "PPLX" for r in candidates):
            candidates = cities
    return candidates[0] if len(candidates) == 1 else None


def kickoff_forecast(raw, kickoff):
    hour = raw.get("hourly", {})
    times = hour.get("time", [])
    target = kickoff.timestamp()
    if not times:
        return None
    index = min(range(len(times)), key=lambda i: abs(times[i] - target))
    if abs(times[index] - target) > 3600:
        return None
    return {"valid_at": datetime.fromtimestamp(times[index], timezone.utc).isoformat(),
            "values": {name: values[index] if len(values) > index else None for name, values in hour.items() if name != "time"},
            "units": {name: unit for name, unit in raw.get("hourly_units", {}).items() if name != "time"}}


def game_weather(cache, event, now=None):
    now = now or datetime.now(timezone.utc)
    kickoff = parse_date(event.get("date"))
    venue = event.get("venue") or {}
    home_abbr = (event.get("home") or {}).get("abbreviation")
    roof_type = classify_roof(venue, home_abbr)
    roof_labels = {
        "dome": "Indoor dome stadium",
        "retractable": "Retractable-roof stadium; current roof position unverified",
        "outdoors": "Outdoor stadium",
        "unknown": "Indoor venue listed; current roof position unverified" if venue.get("indoor") else "Roof status unverified",
    }
    data = {"venue": venue.get("fullName"), "kickoff": event.get("date"), "forecast": None,
            "location": None, "roof_type": roof_type, "weather_flags": [],
            "roof_status": roof_labels[roof_type],
            "notice": "Model forecast near the venue city center, not a stadium observation. Wind inside a roofed venue can differ. Retrieved forecasts are not historical pregame archives."}
    result = {"data": data, "meta": {"source": "Open-Meteo", "sources": [], "stale": False}}
    if not kickoff or (kickoff - now).total_seconds() < -6 * 3600 or (kickoff - now).total_seconds() > 15 * 86400:
        data["unavailable_reason"] = "Forecast is available for current/upcoming games within 15 days; past-game weather is not reconstructed."
        return result
    address = venue.get("address", {})
    if not address.get("city") or not address.get("country"):
        data["unavailable_reason"] = "The source did not supply a verifiable venue city and country."
        return result
    query = urlencode({"name": address["city"], "count": 10, "language": "en", "format": "json"})
    geo = cache.fetch_json("https://geocoding-api.open-meteo.com/v1/search?" + query, "Open-Meteo location", ttl=30 * 86400)
    result["meta"]["sources"].append(geo["meta"])
    location = select_location((geo.get("data") or {}).get("results", []), address)
    if not location:
        data["unavailable_reason"] = "No unique city/state/country coordinate match; weather is withheld."
        result["meta"]["stale"] = geo["meta"].get("stale", False)
        return result
    data["location"] = {k: location.get(k) for k in ("name", "admin1", "country", "latitude", "longitude", "elevation")}
    variables = "temperature_2m,apparent_temperature,precipitation_probability,precipitation,rain,snowfall,wind_speed_10m,wind_gusts_10m,wind_direction_10m,weather_code"
    query = urlencode({"latitude": location["latitude"], "longitude": location["longitude"], "hourly": variables,
                       "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch",
                       "timeformat": "unixtime", "timezone": "GMT", "forecast_days": 16})
    response = cache.fetch_json("https://api.open-meteo.com/v1/forecast?" + query, "Open-Meteo forecast", ttl=1800)
    result["meta"]["sources"].append(response["meta"])
    result["meta"]["stale"] = any(x.get("stale") for x in result["meta"]["sources"])
    data["forecast"] = kickoff_forecast(response.get("data") or {}, kickoff)
    data["weather_flags"] = weather_flags(data["forecast"], roof_type)
    if not data["forecast"]:
        data["unavailable_reason"] = "No forecast hour sufficiently close to kickoff was returned."
    return result
