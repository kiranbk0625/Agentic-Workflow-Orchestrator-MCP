"""External-API tool: 3-day weather forecast (Open-Meteo, free, no API key)."""
import os

import httpx
from pydantic import BaseModel, ConfigDict, field_validator

from config import WEATHER_URL

# Allowlist: only these cities can be queried. This also prevents the model from
# steering the request to arbitrary coordinates or URLs.
CITY_COORDS: dict[str, tuple[float, float]] = {
    "Chennai": (13.08, 80.27),
    "Bengaluru": (12.97, 77.59),
    "Hyderabad": (17.39, 78.49),
    "Coimbatore": (11.02, 76.96),
    "Madurai": (9.93, 78.12),
    "Trichy": (10.79, 78.70),
    "Salem": (11.66, 78.15),
    "Mysuru": (12.30, 76.64),
    "Vijayawada": (16.51, 80.65),
    "Warangal": (17.97, 79.59),
    "Kochi": (9.93, 76.27),
}

HEAVY_RAIN_MM = 30.0
HIGH_PROB_PCT = 80


class WeatherInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str

    @field_validator("city")
    @classmethod
    def city_must_be_known(cls, v: str) -> str:
        match = next((c for c in CITY_COORDS if c.lower() == v.lower()), None)
        if match is None:
            raise ValueError(f"Unknown city '{v}'. Allowed: {', '.join(sorted(CITY_COORDS))}")
        return match


def _risk(precip_mm: float, prob_pct: float) -> str:
    if precip_mm >= HEAVY_RAIN_MM or (prob_pct >= HIGH_PROB_PCT and precip_mm >= 15):
        return "high"
    if precip_mm >= 10 or prob_pct >= 60:
        return "medium"
    return "low"


async def get_weather_forecast(city: str, client: httpx.AsyncClient | None = None) -> dict:
    """3-day rain/wind forecast with a simple disruption-risk flag per day."""
    args = WeatherInput(city=city)
    if client is None and os.environ.get("TRIAGE_WEATHER_OFFLINE") == "1":  # deterministic runs (tests, CI, evaluation)
        return {"city": args.city, "available": False, "error": "Weather lookup failed: offline mode"}
    lat, lon = CITY_COORDS[args.city]
    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": "precipitation_sum,precipitation_probability_max,wind_speed_10m_max",
        "forecast_days": 3,
        "timezone": "Asia/Kolkata",
    }
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=8.0)
    try:
        resp = await client.get(WEATHER_URL, params=params)
        resp.raise_for_status()
        daily = resp.json()["daily"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return {"city": args.city, "available": False, "error": f"Weather lookup failed: {exc}"}
    finally:
        if own_client:
            await client.aclose()

    days = []
    for i, day in enumerate(daily["time"]):
        precip = daily["precipitation_sum"][i] or 0.0
        prob = daily["precipitation_probability_max"][i] or 0
        days.append(
            {
                "date": day,
                "rain_mm": precip,
                "rain_probability_pct": prob,
                "max_wind_kmh": daily["wind_speed_10m_max"][i],
                "disruption_risk": _risk(precip, prob),
            }
        )
    return {"city": args.city, "available": True, "forecast": days}
