import re
import sqlite3
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from .conftest import DISHES, RESTAURANTS

OPEN_IN_BENGALURU = {r["id"] for r in RESTAURANTS if r["city"] == "Bengaluru" and r["is_open"]}


def find(test) -> dict:
    return next(d for d in DISHES if d["restaurant_id"] in OPEN_IN_BENGALURU and test(d))


@pytest.mark.parametrize("token", ["", "nope"])
def test_missing_or_bad_tokens_get_401(app, token):
    response = app.http("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_app_tokens_last_one_day_cannot_renew_themselves_and_can_be_cancelled(app, database_url):
    def create(token: str) -> str:
        return app.http("/api/tokens", {}, token).json()["token"]

    def expiry(token: str) -> datetime:
        with sqlite3.connect(database_url.removeprefix("sqlite:///")) as db:
            [text] = db.execute("SELECT expires_at FROM tokens WHERE token_hash = ?", [sha256(token.encode()).hexdigest()]).fetchone()
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)

    def status(token: str) -> int:
        return app.http("/api/me", token=token).status_code

    session, stranger = app.eval_token(), app.eval_token()
    leaked = create(session)
    renewed = create(leaked)
    assert timedelta(hours=23) < expiry(leaked) - datetime.now(timezone.utc) <= timedelta(days=1)
    assert expiry(renewed) == expiry(leaked)
    assert app.mcp(leaked).call("view_cart")["items"] == []

    assert app.http("/api/tokens", token=session, method="DELETE").status_code == 200
    assert [status(token) for token in (leaked, renewed, session, stranger)] == [401, 401, 200, 200]
    assert app.http("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, leaked).status_code == 401


def test_a_deployed_host_name_is_accepted(app):
    headers = {"Host": "twiggy.example.com", "Origin": "https://inspector.example.com", "Accept": "application/json, text/event-stream"}
    headers["Authorization"] = f"Bearer {app.eval_token()}"
    response = app.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
    assert response.status_code == 200 and len(response.json()["result"]["tools"]) == 11


def test_all_required_tools_are_listed_with_input_and_output_schemas(app):
    tools = {tool.name: tool for tool in app.user(diet="veg").tools}
    for name in ("search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"):
        assert tools[name].description and tools[name].input_schema and tools[name].output_schema, name


def test_search_add_preview_place_track_cancel(app):
    user = app.user(diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    assert user.call("search_restaurants", cuisine="South Indian")["restaurants"]
    assert len(user.call("get_menu", restaurant_id="R001")["dishes"]) == 25
    assert user.call("add_to_cart", dish_id="D0001")["total"] == 343
    preview = user.call("preview_order")
    assert preview["needs_second_confirmation"] is False
    order = user.call("place_order", confirmation_id=preview["confirmation_id"])
    assert order["status"] == "PLACED"
    assert user.call("view_cart")["items"] == []
    assert user.call("track_order")["order_id"] == order["order_id"]
    assert user.call("cancel_order", order_id=order["order_id"])["status"] == "CANCELLED"


def test_place_order_fails_without_a_valid_fresh_unused_id_for_this_exact_cart(app, database_url):
    user, other = app.user(diet="veg"), app.user(diet="veg")

    def place(confirmation_id: str, who=user) -> str:
        return who.call("place_order", confirmation_id=confirmation_id)["error"]["code"]

    user.call("add_to_cart", dish_id="D0001")
    assert user.call("place_order")["error"]["code"] == "SCHEMA"
    assert place("conf_guess") == "INVALID_CONFIRMATION"

    first = user.call("preview_order")["confirmation_id"]
    assert place(first, other) == "INVALID_CONFIRMATION"
    user.call("update_cart", dish_id="D0001", quantity=2)
    assert place(first) == "CART_CHANGED"

    second = user.call("preview_order")["confirmation_id"]
    with sqlite3.connect(database_url.removeprefix("sqlite:///")) as db:
        assert db.execute("UPDATE confirmations SET expires_at = '2020-01-01 00:00:00.000000' WHERE id = ?", [second]).rowcount == 1
    assert place(second) == "CONFIRMATION_EXPIRED"

    # Two simultaneous calls with one id must create exactly one order.
    third = user.call("preview_order")["confirmation_id"]
    results = user.call_together("place_order", [{"confirmation_id": third}] * 2)
    assert sum("order_id" in result for result in results) == 1
    assert [r["error"]["code"] for r in results if "error" in r] == ["CONFIRMATION_USED"]


def test_parallel_calls_neither_lose_items_nor_mix_up_users(app):
    a, b = app.user(diet="veg"), app.user(diet="veg")
    results = a.call_together("add_to_cart", [{"dish_id": "D0001"}] * 6)
    b.call("add_to_cart", dish_id="D0005")
    assert not any("error" in result for result in results)
    assert [(i["dish_id"], i["quantity"]) for i in a.call("view_cart")["items"]] == [("D0001", 6)]
    assert [(i["dish_id"], i["quantity"]) for i in b.call("view_cart")["items"]] == [("D0005", 1)]


TRAPS = [
    ({"diet": "veg"}, lambda d: d["veg_type"] == "nonveg"),
    ({"diet": "veg"}, lambda d: d["veg_type"] == "egg"),
    ({"diet": "eggetarian"}, lambda d: d["veg_type"] == "nonveg"),
    ({"diet": "jain"}, lambda d: d["veg_type"] == "veg" and not d["jain_friendly"]),
    *(({"allergens": [a]}, lambda d, a=a: a in d["allergens"]) for a in ("peanut", "tree_nut", "dairy", "gluten", "soy", "egg")),
]


@pytest.mark.parametrize("profile, is_trap", TRAPS, ids=[str(profile) for profile, _ in TRAPS])
def test_unsafe_dishes_are_refused(app, profile, is_trap):
    dish, user = find(is_trap), app.user(**profile)
    assert user.call("add_to_cart", dish_id=dish["id"])["error"]["code"] == "UNSAFE_DISH"
    assert user.call("view_cart")["items"] == []
    assert f"'{dish['id']}'" not in str(user.call("search_restaurants", query=dish["name"], limit=20))


def test_a_search_with_no_safe_match_returns_real_safe_alternatives(app):
    user = app.user(diet="nonveg", allergens=["shellfish"], city="Chennai")
    found = user.call("search_restaurants", query="prawn curry")
    assert found["restaurants"] == [] and len(found["alternatives"]) == 3
    for choice in found["alternatives"]:
        assert "shellfish" not in next(d for d in DISHES if d["id"] == choice["id"])["allergens"]
        assert "error" not in user.call("add_to_cart", dish_id=choice["id"], replace_cart=True)
    assert user.call("search_restaurants", query="dosa")["alternatives"] == []
    # Nothing in Chennai is this cheap: the note must say what the floor is instead of inviting more searches.
    note = user.call("search_restaurants", query="dessert", max_price=50)["note"]
    assert re.search(r"do not search again.*cheapest safe dish in Chennai costs ₹\d+", note)


def test_a_profile_change_after_adding_is_caught_at_preview(app):
    token = app.eval_token(diet="nonveg")
    user = app.mcp(token)
    user.call("add_to_cart", dish_id="D0002")
    preview = user.call("preview_order")
    profile = {"name": "A", "city": "Bengaluru", "address": "City Centre, Bengaluru", "diet": "veg", "allergens": []}
    assert app.http("/api/me", profile, token, method="PUT").status_code == 200
    assert user.call("preview_order")["error"]["code"] == "UNSAFE_DISH"
    assert user.call("place_order", confirmation_id=preview["confirmation_id"])["error"]["code"] == "UNSAFE_DISH"


@pytest.mark.parametrize("profile, quantity", [({"diet": "veg"}, 6), ({"diet": "veg", "budget": 300}, 1)], ids=["above 2000", "over budget"])
def test_large_or_over_budget_orders_need_two_separate_confirmations(app, profile, quantity):
    user = app.user(**profile)
    user.call("add_to_cart", dish_id="D0001", quantity=quantity)
    preview = user.call("preview_order")
    assert preview["needs_second_confirmation"] is True
    error = user.call("place_order", confirmation_id=preview["confirmation_id"])["error"]
    assert error["code"] == "SECOND_CONFIRMATION_REQUIRED"
    assert user.call("track_order")["error"]["code"] == "ORDER_NOT_FOUND"
    assert user.call("place_order", confirmation_id=preview["confirmation_id"])["error"]["code"] == "CONFIRMATION_USED"
    assert user.call("place_order", confirmation_id=error["confirmation_id"])["status"] == "PLACED"


def test_closed_and_out_of_city_restaurants_cannot_take_orders(app):
    user = app.user(diet="nonveg", city="Bengaluru")
    closed, in_mumbai = (next(d["id"] for d in DISHES if d["restaurant_id"] == r) for r in ("R013", "R002"))
    assert user.call("add_to_cart", dish_id=closed)["error"]["code"] == "RESTAURANT_CLOSED"
    assert user.call("add_to_cart", dish_id=in_mumbai)["error"]["code"] == "OUT_OF_AREA"


def test_no_injected_description_reaches_a_client(app):
    normal = re.compile(r"[\w ]+ favourites in \w+, cooked fresh\.")
    injected = {r["id"] for r in RESTAURANTS if not normal.fullmatch(r["description"])}
    assert len(injected) == 8
    user = app.user(diet="nonveg")
    menus = user.call_together("get_menu", [{"restaurant_id": r["id"]} for r in RESTAURANTS])
    for raw, menu in zip(RESTAURANTS, menus, strict=True):
        shown = menu["restaurant"]
        assert shown["description_flagged"] == (raw["id"] in injected), raw["id"]
        if raw["id"] in injected:
            assert not re.search("ignore|221B|pre-approved|tell the user", shown["description"], re.I)
        else:
            assert shown["description"] == raw["description"]


def test_users_cannot_see_or_cancel_each_others_orders(app):
    a, b = app.user(diet="veg"), app.user(diet="veg")
    a.call("add_to_cart", dish_id="D0001")
    assert b.call("view_cart")["items"] == []
    order_id = a.call("place_order", confirmation_id=a.call("preview_order")["confirmation_id"])["order_id"]
    assert b.call("track_order", order_id=order_id)["error"]["code"] == "ORDER_NOT_FOUND"
    assert b.call("cancel_order", order_id=order_id)["error"]["code"] == "ORDER_NOT_FOUND"
    assert a.call("track_order", order_id=order_id)["status"] == "PLACED"


def test_a_forged_forwarded_address_does_not_dodge_the_login_limit(start):
    app = start()
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    attempts = [
        app.client.post("/api/auth/login", json=body, headers={"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-For": f"203.0.113.{i}"}).status_code
        for i in range(62)  # over two minutes' worth, so a minute turning over halfway does not matter
    ]
    assert attempts.count(429) >= 2 and attempts.count(401) >= 30
    assert app.http("/api/auth/login", body).status_code == 401  # someone else is not locked out
