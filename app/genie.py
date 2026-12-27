"""Genie, the web agent. One call to Genie.handle() answers one user message.

Genie is an ordinary MCP client: same endpoint, same bearer token and same rules as Claude or Cursor.
The model never sees place_order. Only _confirm() calls it, and only on a literal yes from the user.
"""

import json
import logging
import time
from collections.abc import Callable

from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from .constraints import extract_constraints, is_hinglish, is_no, is_yes, merge_constraints
from .domain import AppError
from .llm import Llm
from .models import Conversation, User
from .offline import plan_offline

log = logging.getLogger("twiggy")

HOST_ONLY_TOOLS = {"place_order"}
CART_TOOLS = {"add_to_cart", "update_cart"}
Emit = Callable[[dict], None]


def fresh_state() -> dict:
    return {
        "display": [],  # what the web app shows
        "history": [],  # what the model sees, in OpenAI message format
        "constraints": {},  # limits the user stated in this chat
        "pending": None,  # confirmation id waiting for the user's yes
        "options": [],  # last choices listed by the offline planner
        "option_quantity": 1,
        "hinglish": False,  # language of the last message, so a bare "yes" is answered in the same one
    }


class Turn:
    """Everything a planner (LLM or offline) can touch while answering one message."""

    def __init__(self, client: Client, tools: list, user: User, text: str, state: dict, food_words: set[str], emit: Emit):
        self.client, self.tools, self.user, self.text, self.state, self.food_words, self.emit = client, tools, user, text, state, food_words, emit
        if is_hinglish(text) or not (is_yes(text) or is_no(text)):
            state["hinglish"] = is_hinglish(text)
        self.hinglish: bool = state.get("hinglish", False)
        self.cart: dict | None = None
        self.preview: dict | None = None
        self.cart_changed = False
        self.spoken = ""
        self.traces: list[dict] = []
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}

    def say(self, text: str) -> None:
        self.spoken += text
        self.emit({"type": "token", "text": text})

    def retract(self, text: str) -> None:
        """Takes back the end of the reply, when it turned out to be cut off."""
        if text:
            self.spoken = self.spoken.removesuffix(text)
            self.emit({"type": "replace", "text": self.spoken})

    async def call(self, name: str, args: dict | None = None) -> tuple[bool, dict]:
        """Calls an MCP tool. Returns (True, data) or (False, error)."""
        args = enforce(name, args or {}, self.state["constraints"])
        self.emit({"type": "tool_start", "name": name, "args": args})
        started = time.perf_counter()
        ok, data = await self._call_tool(name, args)
        trace = {"name": name, "args": args, "ok": ok, "summary": summarize(name, ok, data), "ms": round((time.perf_counter() - started) * 1000)}
        self.traces.append(trace)
        self.emit({"type": "tool_end", "trace": trace})
        if ok and name in CART_TOOLS:
            self.cart, self.cart_changed = data, True
            self.preview = None  # an earlier preview no longer describes this cart
        if ok and name == "preview_order":
            self.preview = data
        return ok, data

    async def _call_tool(self, name: str, args: dict) -> tuple[bool, dict]:
        try:
            result = await self.client.call_tool(name, args)
        except Exception as error:
            log.warning("tool %s failed: %s", name, error)
            return False, {"code": "TOOL_FAILED", "message": "The tool did not respond. Try again."}
        if not result.is_error:
            return True, result.structured_content
        text = result.content[0].text if result.content else ""
        try:
            return False, json.loads(text)["error"]
        except (ValueError, KeyError, TypeError):
            return False, {"code": "BAD_INPUT", "message": text}  # schema validation message from the SDK


def enforce(name: str, args: dict, limits: dict) -> dict:
    """Adds the limits the user stated in chat to every relevant call, overriding looser values from the model."""
    args = dict(args)
    if name in ("search_restaurants", "get_menu", "add_to_cart"):
        if limits.get("diet"):
            args["diet"] = limits["diet"]
        if limits.get("allergens"):
            args["exclude_allergens"] = list(dict.fromkeys([*(args.get("exclude_allergens") or []), *limits["allergens"]]))
    if max_total := limits.get("max_total"):
        if name == "search_restaurants":
            args["max_price"] = min(args.get("max_price") or max_total, max_total)
        if name == "preview_order":
            args["max_total"] = max_total
    return args


def summarize(name: str, ok: bool, data: dict) -> str:
    """One readable line per tool call for the trace in the web app."""
    if not ok:
        return data["message"]
    match name:
        case "search_restaurants":
            hidden = f", {data['hidden_for_safety']} unsafe dishes hidden" if data["hidden_for_safety"] else ""
            return data["note"] or f"{data['total_restaurants']} restaurants match{hidden}"
        case "get_menu":
            return f"{sum(d['safe_for_you'] for d in data['dishes'])} of {len(data['dishes'])} dishes are safe for you"
        case "add_to_cart" | "update_cart" | "view_cart":
            return f"{list_items(data['items'])} = ₹{data['total']}" if data["items"] else "Cart is empty"
        case "preview_order":
            return f"₹{data['total']}, {data['eta_minutes']} min, waiting for your yes"
        case "get_usual":
            return f"{len(data['dishes'])} favourites found"
        case "get_suggestions":
            return data["reason"]
        case _:
            return f"Order is {data['status']}"


def list_items(items: list[dict]) -> str:
    return ", ".join(f"{item['quantity']} × {item['name']}" for item in items)


def describe_swap(before: list[dict], after: list[dict], hinglish: bool) -> str:
    """Two dishes can share a name, so a swap is spelled out from the carts, not left to the model."""
    old_ids, new_ids = {i["dish_id"] for i in before}, {i["dish_id"] for i in after}
    removed = [i for i in before if i["dish_id"] not in new_ids]
    added = [i for i in after if i["dish_id"] not in old_ids]
    if len(removed) != 1 or len(added) != 1:
        return ""
    old, new = (f"{i['name']} (spice {i['spice_level']}/5, ₹{i['unit_price']})" for i in (removed[0], added[0]))
    return f"{old} ki jagah {new}." if hinglish else f"Swapped {old} for {new}."


class Genie:
    def __init__(self, sessions: sessionmaker[Session], llm: Llm | None, food_words: set[str], mcp_url: str):
        self.sessions, self.llm, self.food_words, self.mcp_url = sessions, llm, food_words, mcp_url
        self.busy: set[str] = set()

    # ---------- conversation storage ----------

    def load_state(self, user_id: str) -> dict:
        with self.sessions.begin() as db:
            conversation = db.get(Conversation, user_id)
            return conversation.state if conversation else fresh_state()

    def _save_state(self, user_id: str, state: dict) -> None:
        with self.sessions.begin() as db:
            db.merge(Conversation(user_id=user_id, state=state))

    def reset(self, user_id: str) -> None:
        self._save_state(user_id, fresh_state())

    def forget_diet(self, user_id: str) -> None:
        """A diet newly chosen in the profile replaces one stated earlier in the chat. Allergens stated in the chat still apply."""
        state = self.load_state(user_id)
        if state["constraints"].pop("diet", None):
            self._save_state(user_id, state)

    # ---------- one message ----------

    async def handle(self, user: User, token: str, text: str, emit: Emit) -> None:
        if user.id in self.busy:
            raise AppError("BUSY", "Genie is still answering your last message.", 409)
        self.busy.add(user.id)
        started = time.perf_counter()
        try:
            async with (
                create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http,
                Client(streamable_http_client(self.mcp_url, http_client=http)) as client,
            ):
                state = await run_in_threadpool(self.load_state, user.id)
                state["constraints"] = merge_constraints(state["constraints"], extract_constraints(text))
                tools = [tool for tool in (await client.list_tools()).tools if tool.name not in HOST_ONLY_TOOLS]
                turn = Turn(client, tools, user, text, state, self.food_words, emit)
                brain = await self._respond(turn)

            reply = {"role": "assistant", "text": turn.spoken.strip(), "tools": turn.traces}
            if turn.preview:
                reply["preview"] = turn.preview
            state["display"] = [*state["display"], {"role": "user", "text": text}, reply][-60:]
            state["history"] = trim_history(state["history"])
            await run_in_threadpool(self._save_state, user.id, state)
            emit({"type": "done", "brain": brain, "usage": turn.usage, "ms": round((time.perf_counter() - started) * 1000)})
        finally:
            self.busy.discard(user.id)

    async def _respond(self, turn: Turn) -> str:
        """Answers the message and returns who did it: "code", the model's name, or "offline"."""
        state = turn.state
        # A yes only answers the preview shown in the message right before it.
        pending, state["pending"] = state["pending"], None
        if pending and is_yes(turn.text):
            await self._confirm(turn, pending)
            remember(turn)
            return "code"
        if pending and is_no(turn.text):
            if turn.hinglish:
                turn.say("Theek hai, kuch order nahi hua. Aapka cart yahin hai. Kya badalna hai?")
            else:
                turn.say("No problem, nothing was ordered. Your cart is still here. What would you like to change?")
            remember(turn)
            return "code"

        ok, cart = await turn.call("view_cart")
        turn.cart = cart if ok else None
        items_before = cart["items"] if ok else []
        brain = await self._plan(turn)

        # Changing the cart always leads to a preview, unless the reply asks something a "yes" could be answering.
        if turn.cart_changed and turn.cart["items"] and not turn.preview and "?" not in turn.spoken:
            await turn.call("preview_order")
        if turn.preview:
            if swap := describe_swap(items_before, turn.preview["items"], turn.hinglish):
                turn.say(f"\n\n{swap}" if turn.spoken.strip() else swap)
            self._ask_to_confirm(turn)
        if not turn.spoken.strip():
            turn.say("Sorry, I did not get that. What would you like to eat?")
        return brain

    async def _plan(self, turn: Turn) -> str:
        if self.llm:
            try:
                await self.llm.run(turn)
                return self.llm.model
            except Exception as error:
                log.warning("llm failed, using the offline planner: %s", str(error)[:200])
                turn.emit({"type": "notice", "text": "The language model is unavailable, so Genie is using its built-in planner."})
                turn.usage = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
                if turn.spoken:
                    turn.say("\n\n")
                if turn.cart_changed:  # the model already did the work; the preview follows
                    remember(turn)
                    return "offline"
        await plan_offline(turn)
        remember(turn)
        return "offline"

    def _ask_to_confirm(self, turn: Turn) -> None:
        preview = turn.preview
        turn.state["pending"] = preview["confirmation_id"]
        turn.emit({"type": "preview", "preview": preview})
        if turn.spoken.strip():
            turn.say("\n\n")
        items, restaurant, total, minutes = list_items(preview["items"]), preview["restaurant"]["name"], preview["total"], preview["eta_minutes"]
        address, warnings = preview["address"].rstrip(" ,."), " and ".join(preview["warnings"])
        if turn.hinglish:
            warning = f" Dhyan dein: {warnings}, isliye do baar confirm karna hoga." if warnings else ""
            turn.say(f"{restaurant} se {items}: ₹{total}, lagbhag {minutes} min mein {address} par.{warning}\n\nOrder kar doon? (haan / nahi)")
        else:
            warning = f" Note: {warnings}, so I'll check with you twice." if warnings else ""
            turn.say(f"{items} from {restaurant}: ₹{total}, about {minutes} min to {address}.{warning}\n\nShall I place this order? (yes / no)")

    async def _confirm(self, turn: Turn, confirmation_id: str) -> None:
        ok, data = await turn.call("place_order", {"confirmation_id": confirmation_id})
        if ok:
            turn.emit({"type": "order", "order": data})
            turn.state["constraints"].pop("max_total", None)
            restaurant, total, minutes = data["restaurant"]["name"], data["total"], data["eta_minutes"]
            if turn.hinglish:
                turn.say(f"{restaurant} se ₹{total} ka order ho gaya. Lagbhag {minutes} minute mein aa jayega, updates yahin milenge.")
            else:
                turn.say(f"Order placed with {restaurant} for ₹{total}. It should arrive in about {minutes} minutes, and I'll post updates here.")
        elif data["code"] == "SECOND_CONFIRMATION_REQUIRED":
            turn.state["pending"] = data["confirmation_id"]
            reason = data["message"].removeprefix("Not placed yet: ").split(" Ask the user")[0]
            if turn.hinglish:
                turn.say(f"Abhi order nahi hua: {reason} Pakka order karna hai? (haan / nahi)")
            else:
                turn.say(f"Not placed yet: {reason} Are you sure you want to go ahead? (yes / no)")
        elif data["code"] in ("CART_CHANGED", "CONFIRMATION_EXPIRED"):
            turn.say(
                "Cart badal gaya ya preview purana ho gaya, isliye naya preview:"
                if turn.hinglish
                else "Your cart changed or the preview expired, so here is a fresh one."
            )
            ok, error = await turn.call("preview_order")
            if ok:
                self._ask_to_confirm(turn)
            else:
                turn.say(f" {error['message']}")
        else:
            turn.say(f"I could not place the order: {data['message']}")


def remember(turn: Turn) -> None:
    """Keeps the model's history complete for turns it did not handle itself."""
    turn.state["history"] += [{"role": "user", "content": turn.text}, {"role": "assistant", "content": turn.spoken.strip() or "(no reply)"}]


def trim_history(history: list[dict]) -> list[dict]:
    """Keeps about the last 40 messages, starting at a user message so no tool result loses its call."""
    if len(history) <= 40:
        return history
    start = next((i for i in range(len(history) - 40, len(history)) if history[i]["role"] == "user"), len(history))
    return history[start:]
