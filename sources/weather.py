"""National Weather Service — free, no API key, US locations.

Uses the NWS public API. Rate limited but fine for a few requests per hour.
Falls back to OpenWeatherMap if WEATHER_API_KEY is set (better data, no rate limit).
"""

import requests
import config

PRIORITY = 10  # run first — weather is quick


def collect() -> dict:
    """Fetch current weather and short forecast."""
    if not config.LAT or not config.LON:
        return {
            "status": "error",
            "data": None,
            "errors": ["LAT/LON not set in .env — cannot get weather"],
        }

    # Try NWS first (free, no key)
    try:
        return _nws_forecast()
    except Exception as e:
        nws_err = str(e)
        # Fall back to OpenWeatherMap if key is set
        if config.WEATHER_API_KEY:
            try:
                return _owm_forecast()
            except Exception as e2:
                return {
                    "status": "error",
                    "data": None,
                    "errors": [f"NWS: {nws_err}", f"OWM: {e2}"],
                }
        return {
            "status": "error",
            "data": None,
            "errors": [f"NWS: {nws_err}"],
        }


def _nws_forecast() -> dict:
    """Fetch from api.weather.gov (free, no key, US only)."""
    headers = {"User-Agent": "hermes-data-pipeline/1.0", "Accept": "application/json"}

    # Step 1: get grid point from lat/lon
    points_url = f"https://api.weather.gov/points/{config.LAT},{config.LON}"
    r = requests.get(points_url, headers=headers, timeout=10)
    r.raise_for_status()
    points = r.json()
    props = points.get("properties", {})

    # Step 2: get forecast
    forecast_url = props.get("forecast")
    if not forecast_url:
        # Try hourly if forecast endpoint isn't available
        forecast_url = props.get("forecastHourly")

    if not forecast_url:
        return {"status": "error", "data": None, "errors": ["No forecast URL in NWS response"]}

    r2 = requests.get(forecast_url, headers=headers, timeout=10)
    r2.raise_for_status()
    forecast = r2.json()

    periods = forecast.get("properties", {}).get("periods", [])
    today = periods[0] if periods else {}

    # Step 3: get alerts
    zone = props.get("forecastZone", "").split("/")[-1] if props.get("forecastZone") else ""
    alerts = []
    if zone:
        try:
            alerts_url = f"https://api.weather.gov/alerts/active/zone/{zone}"
            r3 = requests.get(alerts_url, headers=headers, timeout=10)
            r3.raise_for_status()
            alert_data = r3.json()
            for feat in alert_data.get("features", []):
                alerts.append({
                    "event": feat.get("properties", {}).get("event", ""),
                    "severity": feat.get("properties", {}).get("severity", ""),
                    "headline": feat.get("properties", {}).get("headline", "")[:200],
                })
        except Exception:
            pass

    # Extract next few periods
    forecast_days = []
    for p in periods[:6]:
        forecast_days.append({
            "name": p.get("name", ""),
            "temp": p.get("temperature"),
            "unit": p.get("temperatureUnit", "F"),
            "short": p.get("shortForecast", ""),
            "wind": p.get("windSpeed", ""),
            "detail": p.get("detailedForecast", "")[:300],
        })

    return {
        "status": "ok",
        "data": {
            "location": {
                "city": props.get("relativeLocation", {}).get("properties", {}).get("city", "Unknown"),
                "state": props.get("relativeLocation", {}).get("properties", {}).get("state", "Unknown"),
            },
            "current": {
                "temp": today.get("temperature"),
                "unit": today.get("temperatureUnit", "F"),
                "condition": today.get("shortForecast", ""),
                "wind": today.get("windSpeed", ""),
                "humidity": today.get("relativeHumidity", {}).get("value") if isinstance(today.get("relativeHumidity"), dict) else None,
            },
            "forecast": forecast_days,
            "alerts": alerts,
        },
        "errors": [],
    }


def _owm_forecast() -> dict:
    """Fetch from OpenWeatherMap (requires API key, better international coverage)."""
    url = "https://api.openweathermap.org/data/3.0/onecall"
    params = {
        "lat": config.LAT,
        "lon": config.LON,
        "appid": config.WEATHER_API_KEY,
        "units": "imperial",
        "exclude": "minutely,hourly",
    }
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    data = r.json()

    current = data.get("current", {})
    daily = data.get("daily", [])

    forecast_days = []
    for d in daily[:6]:
        forecast_days.append({
            "temp": d.get("temp", {}).get("day"),
            "unit": "F",
            "short": d.get("weather", [{}])[0].get("description", ""),
            "wind": f"{d.get('wind_speed', 0)} mph",
        })

    return {
        "status": "ok",
        "data": {
            "current": {
                "temp": current.get("temp"),
                "unit": "F",
                "condition": current.get("weather", [{}])[0].get("description", ""),
                "humidity": current.get("humidity"),
            },
            "forecast": forecast_days,
            "alerts": data.get("alerts", []),
        },
        "errors": [],
    }
