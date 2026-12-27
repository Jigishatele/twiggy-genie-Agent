import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.constraints import extract_constraints, is_hinglish, is_no, is_yes, merge_constraints
from app.llm import Llm


class FakeProvider(ThreadingHTTPServer):
    """A stand-in LLM provider that replays a script. A step has tools, text, cut (drop the stream halfway) or status (an error)."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), self.Handler)
        self.script: list[dict] = []
        self.requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.server.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            step = self.server.script.pop(0) if self.server.script else {"text": "Done."}
            self.send_response(step.get("status", 200))
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if "status" in step:
                return
            if "text" in step:
                self.send({"content": step["text"]})
            for index, (name, args) in enumerate(step.get("tools", [])):
                call_id, text = f"c{len(self.server.requests)}_{index}", json.dumps(args)
                signature = {"extra_content": {"google": {"thought_signature": f"sig_{call_id}"}}}
                self.send({"tool_calls": [{"index": index, "id": call_id, "type": "function", "function": {"name": name, "arguments": text[:5]}, **signature}]})
                self.send({"tool_calls": [{"index": index, "function": {"arguments": text[5:]}}]})
            if not step.get("cut"):
                self.send({}, finish_reason="stop")
                self.write({"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}})
                self.wfile.write(b"data: [DONE]\n\n")

        def send(self, delta: dict, finish_reason: str | None = None):
            self.write({"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]})

        def write(self, chunk: dict):
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())


@pytest.fixture(scope="module")
def provider():
    server = FakeProvider()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture(scope="module")
def llm_app(start, app, provider):
    return start(llm=Llm("test", f"http://127.0.0.1:{provider.server_port}", "mock", price_input=1, price_output=2))


@pytest.mark.parametrize("text, expected", [
    ("order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian", {"diet": "veg", "allergens": ["peanut"], "max_total": 300}),
    ("jain food, gluten free", {"diet": "jain", "allergens": ["gluten"]}),
    ("mujhe 250 ke andar kuch teekha chahiye bina doodh", {"allergens": ["dairy"], "max_total": 250}),
    ("I am allergic to soy, egg and prawns", {"allergens": ["soy", "egg", "shellfish"]}),
    ("i dont want eggs, dessert please", {"allergens": ["egg"]}),
    ("I can't eat nuts", {"allergens": ["peanut", "tree_nut"]}),
    ("egg fried rice please", {}),
    ("deliver within 30 minutes", {}),
])  # fmt: skip
def test_limits_are_read_from_english_and_hinglish(text, expected):
    assert extract_constraints(text) == expected


def test_new_limits_never_relax_earlier_ones():
    merged = merge_constraints({"diet": "jain", "allergens": ["soy"]}, {"diet": "veg", "allergens": ["egg"]})
    assert merged == {"diet": "jain", "allergens": ["soy", "egg"]}


def test_the_language_of_a_message_is_recognised():
    for text in ("Mujhe pani puri khani hai", "ek dosa bhejo", "mera cart khali karo", "मुझे डोसा चाहिए", "haan"):
        assert is_hinglish(text), text
    for text in ("please clear the cart I don't want to order anything", "I just want single quantity remove the others", "masala dosa", "yes"):
        assert not is_hinglish(text), text


def test_only_a_plain_yes_is_a_yes():
    for text in ("yes", "Yes please!", "haan", "ok, go ahead", "haan kar do", "YES."):
        assert is_yes(text), text
    for text in ("yes but make it two", "yes?? what", "yesterday", "is it spicy", "ok what else", "great", ""):
        assert not is_yes(text), text
    assert is_no("no thanks") and is_no("nahi") and not is_no("no peanuts please")


# ---------- offline planner ----------


def test_offline_preview_first_then_yes_then_the_order(app):
    token = app.eval_token(diet="veg", allergens=["peanut"], city="Bengaluru")
    first = app.chat(token, "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
    assert first.preview["total"] <= 300 and first.preview["eta_minutes"] <= 30
    assert first.order is None and app.http("/api/orders", token=token).json()["orders"] == []
    assert app.chat(token, "yes").order["status"] == "PLACED"
    assert app.chat(token, "yes").order is None, "a second yes must not order again"
    assert [m["role"] for m in app.http("/api/chat", token=token).json()["messages"]] == ["user", "assistant"] * 3


def test_offline_make_it_two_and_swap_for_something_less_spicy(app):
    token = app.eval_token(diet="veg", city="Delhi")
    assert app.chat(token, "make it two").text.endswith("?")
    before = app.chat(token, "spicy kadai paneer").preview["items"][0]
    assert app.chat(token, "make it two").preview["items"][0]["quantity"] == 2
    swapped = app.chat(token, "swap the paneer for something less spicy")
    assert re.match(r"Swapped .+ \(spice \d/5, ₹\d+\) for .+ \(spice \d/5, ₹\d+\)\.", swapped.text)
    [after] = swapped.preview["items"]
    assert after["quantity"] == 2 and after["spice_level"] < before["spice_level"]


def test_offline_when_the_restaurant_has_nothing_milder_others_are_offered(app):
    token = app.eval_token(diet="veg", city="Mumbai")
    app.chat(token, "paneer biryani")  # biryani kitchens have no veg dish below spice 2
    assert "Other restaurants have" in app.chat(token, "swap the paneer for something less spicy").text
    assert app.chat(token, "1").preview["items"][0]["spice_level"] < 2


def test_offline_phrasings_outside_the_sample_intents(app):
    nonveg = app.eval_token(diet="nonveg", city="Hyderabad")
    assert app.chat(nonveg, "2 mutton biryani and make it quick").preview["items"][0]["quantity"] == 2
    veg = app.eval_token(diet="veg", city="Bengaluru")
    hinglish = app.chat(veg, "do masala dosa mangwa do")
    assert hinglish.preview["items"][0]["quantity"] == 2 and "Order kar doon?" in hinglish.text
    assert "every match here is not veg" in app.chat(veg, "I want chicken").text
    dessert = app.chat(app.eval_token(diet="nonveg", city="Bengaluru"), "i dont want eggs, dessert please")
    assert "egg" not in dessert.preview["items"][0]["allergens"]


def test_hinglish_is_answered_in_hinglish_all_the_way(app):
    token = app.eval_token(diet="veg", city="Bengaluru")
    preview = app.chat(token, "Mujhe pani puri khani hai")
    assert re.search(r"^Urban Junction 109 se 1 × Pani Puri .+ min mein .+ par\.\n\nOrder kar doon\?", preview.text)
    placed = app.chat(token, "yes")  # what the button sends
    assert placed.order and "order ho gaya" in placed.text
    assert "do baar confirm" in app.chat(token, "mujhe 10 masala dosa chahiye").text
    assert "Pakka order karna hai?" in app.chat(token, "haan").text
    assert "Theek hai" in app.chat(token, "nahi").text
    assert "Shall I place this order?" in app.chat(token, "masala dosa").text


def test_offline_yes_but_make_it_two_edits_instead_of_ordering(app):
    token = app.eval_token(diet="veg", city="Mumbai")
    app.chat(token, "masala dosa")
    edit = app.chat(token, "yes but make it two")
    assert edit.order is None and edit.preview["items"][0]["quantity"] == 2


def test_a_new_diet_in_the_profile_replaces_the_one_from_the_chat_but_allergens_stay(app):
    token = app.eval_token(diet="veg", city="Pune")
    profile = {"name": "A", "city": "Pune", "address": "12 FC Road", "allergens": []}
    app.chat(token, "I am vegetarian and allergic to soy, idli please")
    app.http("/api/me", {**profile, "diet": "eggetarian"}, token, method="PUT")
    app.http("/api/me", {**profile, "diet": "nonveg"}, token, method="PUT")
    assert app.chat(token, "butter chicken").preview["items"][0]["veg_type"] == "nonveg"
    assert "contains soy" in app.chat(token, "kung pao chicken").text


def test_offline_above_2000_the_user_is_asked_twice(app):
    token = app.eval_token(diet="veg", city="Mumbai")
    assert "check with you twice" in app.chat(token, "10 paneer biryani").text
    second = app.chat(token, "yes")
    assert second.order is None and "Are you sure" in second.text
    assert app.chat(token, "yes").order["total"] > 2000


def test_offline_the_usual_comes_from_past_orders(app):
    token = app.eval_token(diet="veg", city="Bengaluru")
    app.chat(token, "masala dosa")
    order = app.chat(token, "yes").order
    usual = app.chat(token, f"my usual from {order['restaurant']['name']}")
    assert usual.preview["items"][0]["dish_id"] == order["items"][0]["dish_id"]


def test_one_large_order_does_not_become_the_usual_quantity(app):
    user = app.user(diet="veg")
    for quantity in (1, 5):
        user.call("add_to_cart", dish_id="D0001", quantity=quantity)
        user.call("place_order", confirmation_id=user.call("preview_order")["confirmation_id"])
    [usual] = user.call("get_usual")["dishes"]
    assert (usual["times_ordered"], usual["usual_quantity"]) == (2, 1)


def test_an_address_ending_in_a_comma_reads_well(app):
    token = app.eval_token(diet="veg")
    profile = {"name": "A", "city": "Bengaluru", "address": "12 MG Road,", "diet": "veg"}
    app.http("/api/me", profile, token, method="PUT")
    assert "to 12 MG Road.\n" in app.chat(token, "masala dosa").text


# ---------- LLM planner ----------


def test_llm_that_orders_on_its_own_ignores_an_allergy_and_invents_a_tool_is_stopped(llm_app, provider):
    token = llm_app.eval_token(diet="nonveg", city="Bengaluru")
    provider.script = [
        {"tools": [("place_order", {"confirmation_id": "conf_x"}), ("add_to_cart", {"dish_id": "D0003"})]},  # D0003 has gluten
        {"tools": [("add_to_cart", {"dish_id": "D0001"})]},
        {"tools": [("preview_order", {})]},
    ]
    turn = llm_app.chat(token, "I am allergic to gluten, get me a dosa")
    assert "place_order" not in [t["name"] for t in turn.tools]
    assert [t["ok"] for t in turn.tools if t["name"] == "add_to_cart"] == [False, True]
    assert "place_order" not in [t["function"]["name"] for t in provider.requests[-1]["tools"]]
    assert turn.preview["total"] == 343
    assert llm_app.http("/api/orders", token=token).json()["orders"] == []
    assert turn.done["usage"] == {"input_tokens": 300, "output_tokens": 30, "cost_usd": pytest.approx(0.00036)}

    # The provider gets its own calls back whole, including fields the OpenAI format does not know.
    sent_back = next(m for m in provider.requests[-1]["messages"] if m.get("tool_calls"))["tool_calls"]
    assert [json.loads(c["function"]["arguments"]) for c in sent_back] == [{"confirmation_id": "conf_x"}, {"dish_id": "D0003"}]
    assert all(c["extra_content"]["google"]["thought_signature"] == f"sig_{c['id']}" for c in sent_back)
    assert llm_app.chat(token, "yes").order["status"] == "PLACED"


def test_llm_is_told_the_language_of_the_latest_message(llm_app, provider):
    token = llm_app.eval_token(diet="veg")
    for text, language in (("mujhe kuch meetha khilao", "Hinglish"), ("please clear the cart I don't want to order anything", "English")):
        provider.script = [{"text": "Ok."}]
        llm_app.chat(token, text)
        messages = provider.requests[-1]["messages"]
        assert messages[-1]["content"].startswith(text) and f"Reply in {language}" in messages[-1]["content"]
    assert [m["content"] for m in messages[1:-1]] == ["mujhe kuch meetha khilao", "Ok."], "the note is not saved in the history"


def test_llm_is_told_the_current_profile_next_to_the_latest_message(llm_app, provider):
    token = llm_app.eval_token(diet="veg", city="Pune")
    provider.script = [{"text": "Your profile is vegetarian."}, {"text": "Let me look."}]
    llm_app.chat(token, "I want chicken")
    profile = {"name": "A", "city": "Pune", "address": "12 FC Road", "diet": "nonveg", "allergens": ["dairy"]}
    llm_app.http("/api/me", profile, token, method="PUT")
    llm_app.chat(token, "I want chicken")
    assert '"diet": "nonveg", "allergens": ["dairy"]' in provider.requests[-1]["messages"][-1]["content"]


def test_llm_the_preview_is_added_in_code_when_the_model_forgets_it(llm_app, provider):
    provider.script = [{"tools": [("add_to_cart", {"dish_id": "D0001"})]}, {"text": "Added it."}]
    assert llm_app.chat(llm_app.eval_token(diet="veg"), "mysore masala dosa").preview


def test_llm_a_yes_to_some_other_question_never_places_an_order(llm_app, provider):
    token = llm_app.eval_token(diet="veg")
    provider.script = [{"tools": [("add_to_cart", {"dish_id": "D0001"})]}, {"text": "Added. Want a drink with that?"}, {"text": "We have no drinks."}]
    assert llm_app.chat(token, "mysore masala dosa").preview is None
    assert llm_app.chat(token, "yes").order is None


def test_llm_half_an_answer_is_withdrawn_and_retried_then_handed_to_the_offline_planner(llm_app, provider):
    token = llm_app.eval_token(diet="veg")
    provider.script = [{"text": "We do not have any", "cut": True}, {"text": "We have dosa and idli."}]
    assert llm_app.chat(token, "hello").text == "We have dosa and idli."
    provider.script = [{"text": "One", "cut": True}, {"text": "Two", "cut": True}]
    turn = llm_app.chat(token, "masala dosa")
    assert turn.done["brain"] == "offline" and turn.preview
    assert not re.search("One|Two", turn.text)


def test_llm_when_the_provider_fails_the_offline_planner_answers(llm_app, provider):
    provider.script = [{"status": 400}]
    turn = llm_app.chat(llm_app.eval_token(diet="veg"), "masala dosa")
    assert "notice" in [event["type"] for event in turn.events]
    assert turn.done["brain"] == "offline" and turn.preview
