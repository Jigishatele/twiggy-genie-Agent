"""Search and menus. The menu never changes at runtime, so it is read from the database once and searched in memory."""

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .domain import AppError, Limits, conflicts, distance_km, safe_description, travel_minutes
from .models import Dish, Restaurant, User

FILLER = {"a", "an", "the", "some", "something", "of", "for", "with", "and", "food", "dish", "item", "restaurant", "please", "spicy", "vegetarian", "non", "from"}
SYNONYMS = {"sweet": "dessert", "mithai": "dessert", "shrimp": "prawn", "murgh": "chicken"}


def words(text: str) -> list[str]:
    """Lower-case words with a plural "s" removed."""
    return [word.removesuffix("s") if len(word) > 3 else word for word in re.findall(r"[a-z0-9]+", text.lower())]


def base_name(name: str) -> str:
    return re.sub(r" \((?:Combo|Large|Regular|Special)\)$", "", name)


def _has(text: str, wanted: list[str]) -> bool:
    available = set(words(text))
    return all(term in available or SYNONYMS.get(term) in available for term in wanted)


@dataclass
class Match:
    dish: Dish
    restaurant: Restaurant
    travel: int

    @property
    def eta(self) -> int:
        return self.dish.prep_minutes + self.travel


def _by_food(matches: list[Match], wanted: list[str]) -> list[Match]:
    return [m for m in matches if _has(f"{m.dish.name} {m.restaurant.cuisine}", wanted)]


def _best_first(matches: list[Match]) -> list[Match]:
    return sorted(matches, key=lambda m: (-(m.dish.rating + m.restaurant.rating), m.eta))


class Catalog:
    def __init__(self, sessions: sessionmaker[Session]):
        with sessions() as db:
            self.restaurants = {r.id: r for r in db.scalars(select(Restaurant).order_by(Restaurant.id))}
            self.dishes = {d.id: d for d in db.scalars(select(Dish).order_by(Dish.id))}
            db.expunge_all()
        self.menus: dict[str, list[Dish]] = {id: [] for id in self.restaurants}
        # Every word used in a dish or cuisine name, to tell "biryani" (food) from "Hub 96" (a place).
        self.food_words = set(SYNONYMS)
        for restaurant in self.restaurants.values():
            self.food_words.update(words(restaurant.cuisine))
        for dish in self.dishes.values():
            self.menus[dish.restaurant_id].append(dish)
            self.food_words.update(words(dish.name))

    def restaurant(self, id: str) -> Restaurant:
        if found := self.restaurants.get(id.strip().upper()):
            return found
        raise AppError("RESTAURANT_NOT_FOUND", f'No restaurant with id "{id}".', 404)

    def dish(self, id: str) -> Dish:
        if found := self.dishes.get(id.strip().upper()):
            return found
        raise AppError("DISH_NOT_FOUND", f'No dish with id "{id}".', 404)

    # ---------- what clients see ----------

    @staticmethod
    def _describe(r: Restaurant, user: User) -> dict:
        return {
            "id": r.id, "name": r.name, "city": r.city, "cuisine": r.cuisine, "rating": r.rating,
            "is_open": r.is_open, "open_hours": r.open_hours, "price_band": r.price_band,
            "distance_km": round(distance_km(r.lat, r.lng, user.lat, user.lng), 1),
            **safe_description(r),
        }  # fmt: skip

    @staticmethod
    def _describe_dish(m: Match) -> dict:
        d = m.dish
        return {
            "id": d.id, "name": d.name, "veg_type": d.veg_type, "jain_friendly": d.jain_friendly,
            "spice_level": d.spice_level, "allergens": d.allergens, "price": d.price,
            "prep_minutes": d.prep_minutes, "rating": d.rating, "eta_minutes": m.eta,
        }  # fmt: skip

    def _describe_choice(self, m: Match) -> dict:
        return {**self._describe_dish(m), "restaurant_id": m.restaurant.id, "restaurant_name": m.restaurant.name}

    # ---------- menu and search ----------

    def menu(self, restaurant_id: str, user: User, limits: Limits = Limits()) -> dict:
        restaurant = self.restaurant(restaurant_id)
        travel = travel_minutes(restaurant, user)
        dishes = []
        for dish in self.menus[restaurant.id]:
            reasons = conflicts(dish, user, limits)
            dishes.append({**self._describe_dish(Match(dish, restaurant, travel)), "safe_for_you": not reasons, "blocked_because": reasons})
        return {"restaurant": self._describe(restaurant, user), "dishes": dishes}

    def search(
        self, user: User, *, query: str = "", cuisine: str = "", veg_only: bool = False, diet: str | None = None,
        exclude_allergens: list[str] | None = None, max_price: float | None = None, min_rating: float = 0,
        max_eta_minutes: float | None = None, min_spice: int = 0, max_spice: int = 5, include_closed: bool = False, limit: int = 5,
    ) -> dict:  # fmt: skip
        limits = Limits(diet, exclude_allergens or [])
        terms = [word for word in words(query) if word not in FILLER]
        cuisine_wanted = " ".join(word for word in words(cuisine) if word != "food")
        in_city = [r for r in self.restaurants.values() if r.city == user.city]

        fitting: list[Match] = []
        for restaurant in in_city:
            if not (restaurant.is_open or include_closed) or restaurant.rating < min_rating:
                continue
            travel = travel_minutes(restaurant, user)
            for dish in self.menus[restaurant.id]:
                match = Match(dish, restaurant, travel)
                if (
                    (not veg_only or dish.veg_type == "veg")
                    and (max_price is None or dish.price <= max_price)
                    and (max_eta_minutes is None or match.eta <= max_eta_minutes)
                    and min_spice <= dish.spice_level <= max_spice
                ):
                    fitting.append(match)
        candidates = [m for m in fitting if cuisine_wanted in " ".join(words(m.restaurant.cuisine))]

        # Names mislead ("Dosa Junction 7" sells desserts), so dish and cuisine matches come first, and a
        # restaurant-name match needs at least one word that is not food.
        matches = _by_food(candidates, terms)
        if not matches and any(term not in self.food_words for term in terms):
            matches = [m for m in candidates if _has(m.restaurant.name, terms)] or [
                m for m in candidates if _has(f"{m.dish.name} {m.restaurant.name}", terms)
            ]

        safe: list[Match] = []
        hidden_reasons: dict[str, None] = {}
        for match in matches:
            if reasons := conflicts(match.dish, user, limits):
                hidden_reasons.update(dict.fromkeys(reasons))
            else:
                safe.append(match)
        hidden = len(matches) - len(safe)

        by_restaurant: dict[str, list[Match]] = {}
        for match in _best_first(safe):
            by_restaurant.setdefault(match.restaurant.id, []).append(match)
        restaurants = [
            {**self._describe(found[0].restaurant, user), "matching_dishes": [self._describe_dish(m) for m in found[:4]]}
            for found in list(by_restaurant.values())[:limit]
        ]

        alternatives = [] if safe else self._alternatives(fitting, terms, user, limits)
        note = "" if safe else self._explain_nothing(in_city, hidden, list(hidden_reasons), alternatives, user, limits)
        return {
            "city": user.city, "total_restaurants": len(by_restaurant), "restaurants": restaurants,
            "hidden_for_safety": hidden, "hidden_reasons": list(hidden_reasons), "alternatives": alternatives, "note": note,
        }  # fmt: skip

    def _alternatives(self, fitting: list[Match], terms: list[str], user: User, limits: Limits) -> list[dict]:
        """Real dishes to offer instead, so no client has to invent one. Wording is relaxed; safety, price and ETA never are."""
        pool = [m for m in fitting if not conflicts(m.dish, user, limits)]
        for wanted in [terms[1:], *([term] for term in reversed(terms)), []]:
            if found := _by_food(pool, wanted):
                different = {}
                for match in _best_first(found):
                    different.setdefault(base_name(match.dish.name), match)
                return [self._describe_choice(m) for m in list(different.values())[:3]]
        return []

    def _explain_nothing(self, in_city, hidden: int, reasons: list[str], alternatives: list[dict], user: User, limits: Limits) -> str:
        """Tells the assistant why nothing came back and what to do, so it neither guesses nor searches in circles."""
        open_now = [r for r in in_city if r.is_open]
        if hidden:
            note = f"{hidden} dishes match, but none are safe for this user ({', '.join(reasons)}). Say so."
        else:
            note = f"Nothing in {user.city} matches these filters. Open cuisines there: {', '.join(sorted({r.cuisine for r in open_now}))}."
        if alternatives:
            return f"{note} No need to search again: offer the alternatives by dish name."
        safe_prices = [d.price for r in open_now for d in self.menus[r.id] if not conflicts(d, user, limits)]
        if not safe_prices:
            return f"{note} No dish in {user.city} is safe for this user."
        return (
            f"{note} No other dish fits the price, time and spice limits either, so do not search again. "
            f"The cheapest safe dish in {user.city} costs ₹{min(safe_prices)}."
        )
