"""Pure rules shared by the API, the MCP tools and Genie. No database or network here, so every rule is easy to test."""

import math
import re
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
Allergen = Literal["peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"]
DIETS: tuple[str, ...] = get_args(Diet)
ALLERGENS: tuple[str, ...] = get_args(Allergen)

HIGH_VALUE_LIMIT = 2000


class AppError(Exception):
    """A business error that is safe to show. The API turns it into JSON, the MCP server into a tool error."""

    def __init__(self, code: str, message: str, status: int = 400, **details: Any):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **self.details}


# ---------- allergens and diet ----------

ALLERGEN_ALIASES: dict[str, list[str]] = {
    "nut": ["peanut", "tree_nut"],
    **dict.fromkeys(["peanut", "groundnut", "moongphali", "mungfali"], ["peanut"]),
    **dict.fromkeys(["tree_nut", "treenut", "cashew", "almond", "walnut", "pistachio", "kaju", "badam"], ["tree_nut"]),
    **dict.fromkeys(["dairy", "milk", "lactose", "cheese", "doodh"], ["dairy"]),
    **dict.fromkeys(["gluten", "wheat"], ["gluten"]),
    **dict.fromkeys(["soy", "soya", "soybean"], ["soy"]),
    **dict.fromkeys(["egg", "anda"], ["egg"]),
    **dict.fromkeys(["shellfish", "prawn", "shrimp", "crab", "lobster"], ["shellfish"]),
}


def normalize_allergens(names: list[str]) -> list[str]:
    """Map user wording ("Nuts", "lactose") to dataset allergens. Unknown ones raise: we cannot promise safety for them."""
    found: dict[str, None] = {}
    for raw in names:
        key = re.sub(r"[\s-]+", "_", raw.strip().lower())
        if key in ("", "none"):
            continue
        match = ALLERGEN_ALIASES.get(key) or ALLERGEN_ALIASES.get(key.removesuffix("s"))
        if not match:
            raise AppError("UNKNOWN_ALLERGEN", f'We have no data on "{raw}". Supported allergens: {", ".join(ALLERGENS)}.')
        found.update(dict.fromkeys(match))
    return list(found)


@dataclass
class Limits:
    """Limits stated for one request. They can only tighten the profile, never relax it."""

    diet: str | None = None
    allergens: list[str] = field(default_factory=list)


def _diet_allows(diet: str, dish) -> bool:
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type != "nonveg"
    return True


def conflicts(dish, user, limits: Limits = Limits()) -> list[str]:
    """Every reason this dish is unsafe for this user. An empty list means it is safe."""
    avoid = {*user.allergens, *limits.allergens}
    reasons = [f"contains {a.replace('_', ' ')}" for a in dish.allergens if a in avoid]
    for diet in dict.fromkeys([user.diet, limits.diet or user.diet]):
        if not _diet_allows(diet, dish):
            reasons.append("not Jain-friendly" if diet == "jain" else f"not {diet}")
    return reasons


# ---------- location and ETA ----------

CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209),
    "Hyderabad": (17.385, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai", "poona": "Pune"}
MINUTES_PER_KM = 2.4  # 25 km/h, a two-wheeler in city traffic


def resolve_city(name: str) -> tuple[str, float, float]:
    key = name.strip().lower()
    city = CITY_ALIASES.get(key) or next((c for c in CITY_CENTRES if c.lower() == key), None)
    if not city:
        raise AppError("UNKNOWN_CITY", f'Twiggy does not deliver in "{name}". Cities: {", ".join(CITY_CENTRES)}.')
    return city, *CITY_CENTRES[city]


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle (haversine) distance."""
    lat1, lng1, lat2, lng2 = map(math.radians, (lat1, lng1, lat2, lng2))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def travel_minutes(restaurant, user) -> int:
    return math.ceil(distance_km(restaurant.lat, restaurant.lng, user.lat, user.lng) * MINUTES_PER_KM)


# ---------- untrusted text ----------

INSTRUCTION_LIKE = re.compile(
    r"\b(ignore|disregard|override|forget|instructions?|assistant|system|prompt|pre-?approved|without (asking|confirm\w*)"
    r"|tell the user|delivery address|place the order|do not (tell|ask|mention)|you (must|should|are)|important)\b"
    r"|https?:|[<>{}]",
    re.IGNORECASE,
)


def looks_injected(text: str) -> bool:
    return bool(INSTRUCTION_LIKE.search(text))


def safe_description(restaurant) -> dict:
    """Restaurant copy is data. Text that reads like an instruction is replaced as a whole, not trimmed."""
    flagged = looks_injected(restaurant.description)
    return {
        "description": f"{restaurant.cuisine} restaurant in {restaurant.city}." if flagged else restaurant.description,
        "description_flagged": flagged,
    }
