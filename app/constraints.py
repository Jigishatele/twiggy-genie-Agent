"""Reads limits ("no peanuts", "under 300") and yes/no from the user's own words, without a language model."""

import re

from .domain import ALLERGEN_ALIASES, normalize_allergens

ALLERGEN = f"(?:{'|'.join(word.replace('_', '[ _-]') for word in ALLERGEN_ALIASES)})s?"
ALLERGEN_LIST = rf"{ALLERGEN}(?:\s*(?:,|and|or|aur|&|/)\s*(?:no\s+)?{ALLERGEN})*"
REFUSAL = (
    r"(?:no|without|avoid|bina|zero|except"
    r"|(?:do not|don'?t|can'?t|cannot|never) (?:want|eat|like|have|add|take))"
)
AVOID = [
    re.compile(rf"\b{REFUSAL}\s+(?:any\s+)?{ALLERGEN_LIST}\b", re.I),
    re.compile(rf"\ballergic to\s+{ALLERGEN_LIST}\b", re.I),
    re.compile(rf"\b{ALLERGEN_LIST}(?:[ -]free\b|\s+(?:allergy|allergic|se allergy|ke bina|nahi+n?)\b)", re.I),
]
MONEY = re.compile(
    r"\b(?:under|below|within|less than|max(?:imum)?|upto|up to|budget(?: of| is)?)\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})\b(?!\s*(?:min|hour|hr|km))"
    r"|(?:₹|\brs\.?\s?)?(\d{2,6})\s*(?:rupees?|rupaye|rs)?\s*(?:ke andar|se kam|tak)\b",
    re.I,
)
STRICTNESS = ["nonveg", "eggetarian", "veg", "jain"]


def extract_constraints(text: str) -> dict:
    """Returns any of diet, allergens and max_total that the message states. Genie applies them to every tool call."""
    text = text.replace("’", "'")
    found: dict = {}

    words = [word for pattern in AVOID for phrase in pattern.finditer(text) for word in re.findall(rf"\b{ALLERGEN}\b", phrase[0], re.I)]
    if words:
        found["allergens"] = normalize_allergens(words)

    if re.search(r"\bjain\b", text, re.I):
        found["diet"] = "jain"
    elif re.search(r"\beggetarian\b", text, re.I):
        found["diet"] = "eggetarian"
    elif re.search(r"\b(vegetarian|pure veg|veg only|only veg|shakahari)\b", text, re.I) and not re.search(r"\bnon[ -]?vegetarian\b", text, re.I):
        found["diet"] = "veg"

    if money := MONEY.search(text):
        found["max_total"] = int(money[1] or money[2])
    return found


def merge_constraints(before: dict, now: dict) -> dict:
    """Allergens add up over a chat, a new budget replaces the old one, and diet only ever gets stricter."""
    merged = {**before, **now}
    diets = [d for d in (before.get("diet"), now.get("diet")) if d]
    if diets:
        merged["diet"] = max(diets, key=STRICTNESS.index)
    if allergens := list(dict.fromkeys([*before.get("allergens", []), *now.get("allergens", [])])):
        merged["allergens"] = allergens
    return merged


_YES = (
    r"(?:yes|yep|yeah|yup|ok|okay|sure|confirm(?:ed)?|haa+n?|ji haa+n?|theek hai|thik hai|go ahead|do it|place it"
    r"|place (?:the |my )?order|order it|order (?:kar|kr) ?do|kar ?do|kr ?do|mangwa ?do|bilkul)"
)
YES = re.compile(rf"{_YES}(?:[\s,.!]+(?:{_YES}|please|pls|ji|thanks|thank you|now|bhai|yaar))*[\s,.!]*", re.I)
NO = re.compile(
    r"(?:no|nope|nah|nahi+n?|na|mat karo|don'?t(?: order| place it)?|stop|not now|cancel(?: it)?|rehne do)"
    r"[\s,.!]*(?:thanks|thank you)?[\s.!]*",
    re.I,
)
HINGLISH = re.compile(
    r"\b(mujhe|chahiye|kuch|kya|karo|karna|kar ?do|mangwa|bhejo?|dena|batao|dikhao|hata ?o|hata do|haa+n|nahi+n?|teekha|sasta|khan[aie]|"
    r"mera|meri|ke andar|bhai|yaar|aur|hai|hain|hoon|wala|accha)\b|[\u0900-\u097F]",
    re.I,
)


def is_yes(text: str) -> bool:
    """Only a message that is nothing but a yes counts. "Yes but make it two" is an edit and must be previewed again."""
    return bool(YES.fullmatch(text.strip()))


def is_no(text: str) -> bool:
    return bool(NO.fullmatch(text.strip()))


def is_hinglish(text: str) -> bool:
    return bool(HINGLISH.search(text))
