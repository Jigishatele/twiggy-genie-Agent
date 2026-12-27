"""Dish ideas from the time of day and the weather."""

import time
from datetime import datetime, timedelta, timezone

import httpx

from .catalog import Catalog
from .models import User

IST = timezone(timedelta(hours=5, minutes=30))
_cache: dict[str, tuple[float, dict | None]] = {}


def _weather(user: User) -> dict | None:
    """Weather at the user's city centre from Open-Meteo (free, no key). None when unreachable: suggestions still work."""
    if (hit := _cache.get(user.city)) and time.monotonic() - hit[0] < 30 * 60:
        return hit[1]
    try:
        params = {"latitude": user.lat, "longitude": user.lng, "current": "temperature_2m,precipitation"}
        current = httpx.get("https://api.open-meteo.com/v1/forecast", params=params, timeout=2.5).raise_for_status().json()["current"]
        weather = {"celsius": round(current["temperature_2m"]), "raining": current["precipitation"] > 0}
    except (httpx.HTTPError, KeyError, ValueError):
        weather = None
    _cache[user.city] = (time.monotonic(), weather)
    return weather


def _meal_at(hour: int) -> tuple[str, list[str]]:
    if 5 <= hour < 11:
        return "breakfast", ["South Indian", "Healthy"]
    if 11 <= hour < 16:
        return "lunch", ["Biryani", "North Indian", "Seafood", "Healthy"]
    if 16 <= hour < 19:
        return "evening snack", ["Street Food", "Desserts", "South Indian"]
    if 19 <= hour < 23:
        return "dinner", ["North Indian", "Biryani", "Chinese", "Seafood"]
    return "late-night bite", ["Desserts", "Healthy", "South Indian", "Street Food"]


def suggest(catalog: Catalog, user: User) -> dict:
    meal, cuisines = _meal_at(datetime.now(IST).hour)
    weather = _weather(user)

    reason, spice = f"It's {meal} time in {user.city}", {}
    if weather and weather["raining"]:
        reason, spice = f"{reason} and raining ({weather['celsius']}°C), so something hot and spicy", {"min_spice": 2}
    elif weather and weather["celsius"] >= 33:
        reason, spice = f"{reason} and {weather['celsius']}°C, so something light", {"max_spice": 2}
    elif weather:
        reason = f"{reason} and {weather['celsius']}°C"

    def pick(filters: dict) -> list[dict]:
        picks = []
        for cuisine in cuisines:
            for r in catalog.search(user, cuisine=cuisine, limit=1, max_price=user.budget, **filters)["restaurants"]:
                picks.append({**r["matching_dishes"][0], "restaurant_id": r["id"], "restaurant_name": r["name"]})
        return picks[:3]

    return {"reason": f"{reason}.", "meal": meal, "dishes": pick(spice) or pick({})}
