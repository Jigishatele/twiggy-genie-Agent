"""Rule-based planner. Genie uses it when no LLM key is set, or when the provider is down or rate-limited.
It goes through the same MCP tools, limits and confirmation flow as the LLM."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .catalog import base_name, words
from .constraints import REFUSAL

if TYPE_CHECKING:
    from .genie import Turn

NUMBERS = {
    "one": 1, "ek": 1, "two": 2, "double": 2, "three": 3, "teen": 3, "four": 4, "char": 4, "five": 5, "paanch": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}  # fmt: skip
NUMBER = rf"(\d{{1,2}}|{'|'.join(NUMBERS)})"
NOT_A_DISH = {"combo", "large", "regular", "special", "coastal", "food", "sweet"}
MILDER = r"\b(less spicy|milder|mild|not spicy)\b"
CHEAPER = r"\bcheaper\b"


def has(pattern: str, text: str) -> bool:
    return bool(re.search(pattern, text, re.I))


def first(pattern: str, text: str) -> str:
    """The first captured group, or an empty string."""
    match = re.search(pattern, text, re.I)
    return (match[1] or "") if match else ""


def to_number(word: str) -> int:
    return NUMBERS.get(word.lower()) or int(word)


@dataclass
class Wish:
    query: str
    quantity: int
    restaurant: str
    vague: bool
    filters: dict = field(default_factory=dict)


def parse_wish(turn: Turn) -> Wish:
    # Drop limits already handled in code, so "no peanuts" is not read as a wish for peanuts and 300 is not a quantity.
    text = re.sub(rf"\b(?:{REFUSAL}|allergic to)\s+[\w ]+?(?=[,.]|$|\bunder\b|\band\b)", " ", turn.text.replace("’", "'"), flags=re.I)
    text = re.sub(r"\b\w+[ -]free\b", " ", text, flags=re.I)
    text = re.sub(r"(?:under|below|within|less than|max|upto|up to)\s*(?:₹|rs\.?)?\s*\d{2,6}(?!\d|\s*min)", " ", text, flags=re.I)
    text = re.sub(r"(?:₹|rs\.?\s?)?\d{2,6}\s*(?:rupees?|rs)?\s*(?:ke andar|se kam|tak)", " ", text, flags=re.I)

    minutes = first(r"(\d{2,3})\s*min", text)
    rest = re.sub(r"\d+\s*min\w*", " ", text, flags=re.I)
    named = re.search(r"\bfrom\s+(?:the\s+)?([A-Z][\w']*(?:\s+(?:[A-Z][\w']*|\d+))*)", rest)
    restaurant = named[1] if named else ""
    food = rest.replace(restaurant, " ") if restaurant else rest
    query = " ".join(w for w in words(food) if w in turn.food_words and w not in NOT_A_DISH)
    if not query and has(r"\b(sweet|meetha|dessert)", food):
        query = "dessert"

    # "do" is two in Hinglish, but only right before a dish: "do masala dosa", not "kar do".
    counted = first(rf"\b{NUMBER}\b", food)
    after_do = words(first(r"\bdo\s+(\w+)", food))
    quantity = to_number(counted) if counted else 2 if after_do and after_do[0] in turn.food_words else 1

    filters: dict = {}
    if minutes:
        filters["max_eta_minutes"] = int(minutes)
    if has(r"\b(not spicy|less spicy|mild|light|halka|kam (?:teekha|mirch))\b", text):
        filters["max_spice"] = 1
    elif has(r"\b(spicy|teekha|tikha|hot)\b", text):
        filters["min_spice"] = 3
    if max_total := turn.state["constraints"].get("max_total"):
        filters["max_price"] = max(1, max_total // max(1, quantity))
    names_a_meal = has(r"\b(breakfast|lunch|dinner|snack|meal|veg|vegetarian|jain|non-?veg|sasta|cheap)\b", turn.text)
    return Wish(query, max(1, quantity), restaurant, not (query or restaurant or filters or names_a_meal), filters)


async def search(turn: Turn, **args) -> tuple[list[dict], dict]:
    """Returns (dishes that match, the raw search result)."""
    ok, data = await turn.call("search_restaurants", {key: value for key, value in args.items() if value not in ("", None)})
    if not ok:
        return [], {"hidden_for_safety": 0, "hidden_reasons": [], "alternatives": [], "city": turn.user.city}
    dishes = [{**d, "restaurant_id": r["id"], "restaurant_name": r["name"]} for r in data["restaurants"] for d in r["matching_dishes"]]
    return dishes, data


def offer(turn: Turn, dishes: list[dict], quantity: int) -> None:
    """Lists up to three clearly different dishes and remembers them for the next message."""
    different: dict[str, dict] = {}
    for dish in dishes:
        different.setdefault(base_name(dish["name"]), dish)
    picks = list(different.values())[:3]
    turn.state["options"], turn.state["option_quantity"] = picks, quantity
    turn.say("\n".join(f"{n}. {d['name']}, ₹{d['price']}, {d['restaurant_name']}" for n, d in enumerate(picks, 1)))
    turn.say("\n\nWhich one shall I add? Reply 1, 2 or 3." if len(picks) > 1 else "\n\nShall I add it?")


async def add(turn: Turn, dish: dict, quantity: int) -> None:
    turn.state["options"] = []
    args = {"dish_id": dish["id"], "quantity": quantity}
    if turn.cart and turn.cart["restaurant"] and turn.cart["restaurant"]["id"] != dish["restaurant_id"]:
        args["replace_cart"] = True
    ok, data = await turn.call("add_to_cart", args)
    if ok:
        await turn.call("preview_order")
    else:
        turn.say(f"{data['message']} What would you like instead?")


def mentions(turn: Turn, name: str, phrase: str) -> bool:
    """True when the phrase contains food words and all of them are in the dish name."""
    wanted = {word for word in words(phrase) if word in turn.food_words}
    return bool(wanted) and wanted <= set(words(name))


def find_in_cart(turn: Turn, items: list[dict], phrase: str) -> dict | None:
    return next((item for item in items if mentions(turn, item["name"], phrase)), items[0] if len(items) == 1 else None)


async def plan_offline(turn: Turn) -> None:
    """Tries each kind of request in order; the first handler that recognises the message answers it."""
    for handler in (_order_status, _pick_option, _change_quantity, _remove, _swap, _usual, _suggest):
        if await handler(turn):
            return
    await _new_wish(turn)


async def _order_status(turn: Turn) -> bool:
    if not has(r"\b(track|status|where(?:'s| is)|kahan|cancel)\b", turn.text):
        return False
    ok, order = await turn.call("track_order")
    if not ok:
        turn.say(order["message"])
    elif not has(r"\bcancel\b", turn.text):
        turn.say(f"Your order from {order['restaurant']['name']} is {order['status'].lower().replace('_', ' ')}.")
    else:
        ok, data = await turn.call("cancel_order", {"order_id": order["order_id"]})
        turn.say(f"Cancelled your ₹{data['total']} order from {data['restaurant']['name']}." if ok else data["message"])
    return True


async def _pick_option(turn: Turn) -> bool:
    options, text = turn.state["options"], turn.text
    if not options:
        return False
    number = int(first(r"^\s*(?:option|number|no\.?|#)?\s*([1-3])\b(?!\s*[a-z])", text) or 0)
    for position, pattern in enumerate((r"\b(first|pehla)\b", r"\b(second|doosra)\b", r"\b(third|teesra)\b"), 1):
        if not number and has(pattern, text):
            number = position
    chosen = options[number - 1] if 0 < number <= len(options) else next((o for o in options if mentions(turn, o["name"], text)), None)
    if not chosen and has(r"^\s*(yes|ok|okay|sure|haan)\b", text):
        chosen = options[0]
    if not chosen:
        return False
    await add(turn, chosen, turn.state["option_quantity"])
    return True


async def _change_quantity(turn: Turn) -> bool:
    number = first(rf"\b(?:make|change|isko|ise)\b(?:\s+(?:it|that|them|this|the|to|[a-z]+)){{0,4}}?\s+{NUMBER}\b", turn.text) or first(r"\b(double)\b", turn.text)
    if not number:
        return False
    quantity, items = to_number(number), turn.cart["items"] if turn.cart else []
    target = find_in_cart(turn, items, turn.text)
    if not items:
        turn.say(f"Happy to. {quantity} of which dish?")
    elif not target:
        turn.say(f"Which one should I make {quantity}: {' or '.join(i['name'] for i in items)}?")
    else:
        await turn.call("update_cart", {"dish_id": target["dish_id"], "quantity": quantity})
        await turn.call("preview_order")
    return True


async def _remove(turn: Turn) -> bool:
    items = turn.cart["items"] if turn.cart else []
    if not items or not has(r"\b(remove|delete|hata ?do|hatao)\b", turn.text):
        return False
    if target := find_in_cart(turn, items, turn.text):
        ok, cart = await turn.call("update_cart", {"dish_id": target["dish_id"], "quantity": 0})
        if ok and not cart["items"]:
            turn.say(f"Removed {target['name']}. Your cart is empty now.")
    else:
        turn.say(f"Which one should I remove: {' or '.join(i['name'] for i in items)}?")
    return True


async def _swap(turn: Turn) -> bool:
    items = turn.cart["items"] if turn.cart else []
    match = re.search(r"\b(?:swap|replace|change|badal)\b\s*(.*?)\s*\b(?:for|with|to|se)\b\s*(.*)", turn.text, re.I)
    if match:
        before, after = match[1], match[2]
    elif has(r"\b(less spicy|milder|cheaper)\b", turn.text) and len(items) == 1:
        before, after = "", turn.text
    else:
        return False
    if not items:
        return False
    old = find_in_cart(turn, items, before)
    if not old:
        turn.say(f"Which one should I swap: {' or '.join(i['name'] for i in items)}?")
        return True

    restaurant = turn.cart["restaurant"]
    milder, cheaper = has(MILDER, after), has(CHEAPER, after)
    wanted = " ".join(word for word in words(after) if word in turn.food_words)
    old_words = [word for word in words(old["name"]) if word not in NOT_A_DISH]
    in_cart = {item["dish_id"] for item in items}
    ok, menu = await turn.call("get_menu", {"restaurant_id": restaurant["id"]})
    candidates = [
        dish
        for dish in (menu["dishes"] if ok else [])
        if dish["safe_for_you"]
        and dish["id"] not in in_cart
        and (not milder or dish["spice_level"] < old["spice_level"])
        and (not cheaper or dish["price"] < old["unit_price"])
        and (not wanted or mentions(turn, dish["name"], wanted))
    ]
    if candidates:  # the most similar dish first, then the best rated
        new = max(candidates, key=lambda dish: (len(set(words(dish["name"])) & set(old_words)), dish["rating"]))
        await turn.call("update_cart", {"dish_id": old["dish_id"], "quantity": 0})
        await turn.call("add_to_cart", {"dish_id": new["id"], "quantity": old["quantity"]})
        await turn.call("preview_order")
        return True

    turn.say(f"{restaurant['name']} has nothing like that which is safe for you, so I kept {old['name']}.")
    filters = {"max_spice": max(0, old["spice_level"] - 1) if milder else None, "max_price": max(1, old["unit_price"] - 1) if cheaper else None}
    found, _ = await search(turn, query=wanted or " ".join(old_words), **filters)
    if not found and not wanted:
        found, _ = await search(turn, **filters)
    if found:
        turn.say(" Other restaurants have:\n\n")
        offer(turn, found, old["quantity"])
    return True


async def _usual(turn: Turn) -> bool:
    if not has(r"\busual\b", turn.text):
        return False
    ok, data = await turn.call("get_usual", {"restaurant_name": first(r"\bfrom\s+([\w' ]+)", turn.text)})
    if not ok or not data["dishes"]:
        turn.say("I don't have a past order like that yet. What would you like today?")
        return True
    favourite = data["dishes"][0]
    times = favourite["times_ordered"]
    turn.say(f"Your usual: {favourite['name']} from {favourite['restaurant_name']}, ordered {times} time{'s' if times != 1 else ''} before.")
    await add(turn, {**favourite, "id": favourite["dish_id"]}, favourite["usual_quantity"])
    return True


async def _suggest(turn: Turn) -> bool:
    if not has(r"\b(suggest|recommend|what should i|kya khau|surprise me)\b", turn.text) or has(r"\bfrom\b", turn.text):
        return False
    ok, ideas = await turn.call("get_suggestions")
    if not ok or not ideas["dishes"]:
        return False
    turn.say(f"{ideas['reason']}\n")
    offer(turn, ideas["dishes"], 1)
    return True


async def _new_wish(turn: Turn) -> None:
    wish = parse_wish(turn)
    if wish.vague:
        return turn.say("What are you in the mood for: a dish, a cuisine like South Indian or Chinese, or a budget?")

    if turn.cart and turn.cart["items"] and wish.query and has(r"\b(add|also|aur|plus)\b", turn.text):
        restaurant = turn.cart["restaurant"]
        ok, menu = await turn.call("get_menu", {"restaurant_id": restaurant["id"]})
        extras = [d for d in (menu["dishes"] if ok else []) if d["safe_for_you"] and mentions(turn, d["name"], wish.query)]
        if not extras:
            return turn.say(f"{restaurant['name']} has no {wish.query} that is safe for you, and one order is from one restaurant. Want something else from there?")
        await turn.call("add_to_cart", {"dish_id": max(extras, key=lambda d: d["rating"])["id"], "quantity": wish.quantity})
        await turn.call("preview_order")
        return None

    found, data = await search(turn, query=f"{wish.query} {wish.restaurant}".strip(), **wish.filters)
    if found:
        budget = turn.user.budget or float("inf")
        return await add(turn, next((d for d in found if d["price"] * wish.quantity <= budget), found[0]), wish.quantity)

    # Nothing fits: say why, then list the alternatives the search returned.
    label = wish.restaurant or wish.query or "dish"
    if data["hidden_for_safety"]:
        reasons = " or ".join(re.sub("^not", "is not", reason) for reason in data["hidden_reasons"])
        turn.say(f"I can't order {label} for you: every match here {reasons}.")
    else:
        turn.say(f"I couldn't find {f'a restaurant called {label}' if wish.restaurant else f'any {label} that fits'} in {data['city']}.")
    if data["alternatives"]:
        turn.say(" Closest options:\n\n")
        return offer(turn, data["alternatives"], wish.quantity)
    turn.say(" Want to try a higher price or a longer delivery time?")
