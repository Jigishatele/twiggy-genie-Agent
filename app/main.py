"""HTTP routes, and the app that ties everything together. Start it with: python -m app"""

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from .auth import SESSION_DAYS, Auth, EvalProfile, Login, Profile, Signup, public_profile
from .catalog import Catalog
from .commerce import Commerce
from .domain import ALLERGENS, CITY_CENTRES, DIETS, AppError, Diet, Limits, looks_injected, normalize_allergens
from .genie import Genie
from .llm import Llm
from .mcp_server import CORS_HEADERS, BearerAuth, create_mcp_server, mcp_http_app
from .models import User, connect

log = logging.getLogger("twiggy")
COOKIE = "twiggy_session"
WEB_DIR = Path(__file__).parent.parent / "web" / "dist"


# ---------- request bodies ----------


class CartAdd(BaseModel):
    dish_id: str
    quantity: Annotated[int, Field(ge=1, le=50)] = 1
    replace_cart: bool = False


class CartUpdate(BaseModel):
    quantity: Annotated[int, Field(ge=0, le=50)]


class PlaceOrder(BaseModel):
    confirmation_id: str


class GuestAdd(BaseModel):
    dish_id: str
    quantity: Annotated[int, Field(ge=1, le=5)] = 1
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24)]
    allergens: Annotated[list[str], Field(max_length=10)] = []
    diet: Diet | None = None


class ChatMessage(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


# ---------- helpers ----------


def rate_limit(per_minute: int) -> Callable:
    """At most per_minute requests per client address. In memory: enough for a single instance."""
    window, hits = 0, Counter()

    def check(request: Request) -> None:
        nonlocal window
        minute = int(time.time() // 60)
        if minute != window:
            window = minute
            hits.clear()
        # Render's proxy sets this header and rejects a forged one. X-Forwarded-For can be faked by the caller.
        address = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
        hits[address] += 1
        if hits[address] > per_minute:
            raise AppError("RATE_LIMITED", "Too many requests. Try again in a minute.", 429)

    return Depends(check)


def event_stream(events: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(events, media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def create_app(database_url: str, llm: Llm | None, port: int, stage_seconds: float = 20, secure_cookies: bool = False) -> FastAPI:
    sessions = connect(database_url)
    catalog = Catalog(sessions)
    commerce = Commerce(sessions, catalog, stage_seconds)
    auth = Auth(sessions)
    genie = Genie(sessions, llm, catalog.food_words, f"http://127.0.0.1:{port}/mcp")
    mcp_server = create_mcp_server(catalog, commerce)
    mcp_app = mcp_http_app(mcp_server)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with mcp_server.session_manager.run():
            simulator = asyncio.create_task(commerce.run_simulator())
            yield
            simulator.cancel()
            with suppress(asyncio.CancelledError):
                await simulator

    app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)

    # ---------- who is asking ----------

    def token_of(request: Request) -> str | None:
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        return token.strip() if kind.lower() == "bearer" else request.cookies.get(COOKIE)

    def signed_in(request: Request) -> User:
        return auth.user_for_token(token_of(request))

    SignedIn = Annotated[User, Depends(signed_in)]

    def start_session(response: Response, token: str) -> dict:
        response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86_400, httponly=True, samesite="lax", secure=secure_cookies)
        return {"user": public_profile(auth.user_for_token(token))}

    # ---------- accounts ----------

    @app.post("/api/eval/token", dependencies=[rate_limit(240)])
    def eval_token(response: Response, profile: EvalProfile | None = None):
        """Creates a fresh user with this profile. The token works for /mcp and for the whole API."""
        response.headers.update(CORS_HEADERS)
        return {"token": auth.create_eval_user(profile or EvalProfile())}

    @app.options("/api/eval/token", include_in_schema=False)
    def eval_token_preflight():
        return Response(status_code=204, headers=CORS_HEADERS)

    @app.post("/api/auth/signup", status_code=201, dependencies=[rate_limit(30)])
    def signup(form: Signup, response: Response):
        return start_session(response, auth.signup(form))

    @app.post("/api/auth/login", dependencies=[rate_limit(30)])
    def login(form: Login, response: Response):
        return start_session(response, auth.login(form))

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        if token := request.cookies.get(COOKIE):
            auth.revoke_token(token)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(user: SignedIn):
        return {"user": public_profile(user)}

    @app.put("/api/me")
    def update_me(user: SignedIn, profile: Profile):
        updated = auth.update_profile(user.id, profile)
        if updated.diet != user.diet:
            genie.forget_diet(user.id)
        return {"user": public_profile(updated)}

    @app.post("/api/tokens", status_code=201)
    def create_token(request: Request, user: SignedIn):
        return {"token": auth.issue_app_token(user.id, token_of(request))}

    @app.delete("/api/tokens")
    def cancel_tokens(request: Request, user: SignedIn):
        """Every token of this user stops working, except the one making this request."""
        auth.revoke_other_tokens(user.id, token_of(request))
        return {"ok": True}

    @app.get("/api/options")
    def options():
        return {"cities": list(CITY_CENTRES), "diets": DIETS, "allergens": ALLERGENS, "model": llm.model if llm else "offline planner"}

    # ---------- commerce ----------

    @app.get("/api/restaurants")
    def search_restaurants(
        user: SignedIn, query: str = "", cuisine: str = "", veg_only: bool = False, diet: Diet | None = None,
        exclude_allergens: Annotated[str, Query(description="Comma-separated")] = "",
        max_price: float | None = None, min_rating: float = 0, max_eta_minutes: float | None = None,
        min_spice: int = 0, max_spice: int = 5, include_closed: bool = False, limit: Annotated[int, Query(ge=1, le=20)] = 5,
    ):  # fmt: skip
        return catalog.search(
            user, query=query, cuisine=cuisine, veg_only=veg_only, diet=diet, exclude_allergens=normalize_allergens(exclude_allergens.split(",")),
            max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice, max_spice=max_spice,
            include_closed=include_closed, limit=limit,
        )  # fmt: skip

    @app.get("/api/restaurants/{restaurant_id}/menu")
    def menu(user: SignedIn, restaurant_id: str):
        return catalog.menu(restaurant_id, user)

    @app.get("/api/cart")
    def view_cart(user: SignedIn):
        return commerce.view_cart(user)

    @app.post("/api/cart/items")
    def add_item(user: SignedIn, item: CartAdd):
        return commerce.add_to_cart(user, item.dish_id, item.quantity, replace_cart=item.replace_cart)

    @app.put("/api/cart/items/{dish_id}")
    def update_item(user: SignedIn, dish_id: str, item: CartUpdate):
        return commerce.update_cart(user, dish_id, item.quantity)

    @app.post("/api/orders/preview")
    def preview_order(user: SignedIn):
        return commerce.preview_order(user)

    @app.post("/api/orders", status_code=201)
    def place_order(user: SignedIn, order: PlaceOrder):
        return commerce.place_order(user, order.confirmation_id)

    @app.get("/api/orders")
    def list_orders(user: SignedIn):
        return {"orders": commerce.list_orders(user)}

    @app.get("/api/orders/{order_id}")
    def track_order(user: SignedIn, order_id: str):
        return commerce.track_order(user.id, order_id)

    @app.post("/api/orders/{order_id}/cancel")
    def cancel_order(user: SignedIn, order_id: str):
        return commerce.cancel_order(user, order_id)

    # ---------- group orders: the share code is the only credential a guest has ----------

    @app.post("/api/cart/share")
    def share_cart(user: SignedIn):
        return {"code": commerce.share_cart(user)}

    @app.get("/api/group/{code}")
    def group(code: str):
        host = auth.user_by_id(commerce.cart_owner(code))
        cart = commerce.view_cart(host)
        dishes = catalog.menu(cart["restaurant"]["id"], host)["dishes"] if cart["restaurant"] else []
        return {
            "host": host.name, "restaurant": cart["restaurant"], "items": cart["items"], "total": cart["total"],
            "menu": [dish for dish in dishes if dish["safe_for_you"]],
        }  # fmt: skip

    @app.post("/api/group/{code}/items", status_code=201, dependencies=[rate_limit(60)])
    def group_add(code: str, guest: GuestAdd):
        host = auth.user_by_id(commerce.cart_owner(code))
        # The name is shown to the host's assistant, so only a plain name is accepted.
        if not all(part.isalpha() for part in guest.name.split()) or looks_injected(guest.name):
            raise AppError("INVALID_INPUT", "name: use letters only")
        # The host's own limits always apply; the guest's are added on top.
        limits = Limits(guest.diet, normalize_allergens(guest.allergens))
        commerce.add_to_cart(host, guest.dish_id, guest.quantity, added_by=guest.name, limits=limits)
        return {"ok": True}

    # ---------- Genie ----------

    @app.get("/api/chat")
    def chat_history(user: SignedIn):
        return {"messages": genie.load_state(user.id)["display"]}

    @app.delete("/api/chat")
    def new_chat(user: SignedIn):
        genie.reset(user.id)
        return {"ok": True}

    @app.post("/api/chat", dependencies=[rate_limit(120)])
    async def chat(request: Request, user: SignedIn, body: ChatMessage):
        events: asyncio.Queue[dict | None] = asyncio.Queue()

        async def answer() -> None:
            try:
                await genie.handle(user, token_of(request), body.message, events.put_nowait)
            except AppError as error:
                events.put_nowait({"type": "error", "message": error.message})
            except Exception:
                log.exception("chat failed")
                events.put_nowait({"type": "error", "message": "Genie hit a problem. Please try again."})
            events.put_nowait(None)

        # Runs on its own, so closing the tab halfway does not leave a half-saved conversation.
        task = asyncio.create_task(answer())

        async def stream() -> AsyncIterator[str]:
            while (event := await events.get()) is not None:
                yield sse(event)
            await task

        return event_stream(stream())

    @app.get("/api/events")
    async def live_updates(user: SignedIn):
        async def stream() -> AsyncIterator[str]:
            queue, unsubscribe = commerce.events.subscribe(user.id)
            try:
                yield sse({"type": "cart", "data": await run_in_threadpool(commerce.view_cart, user)})
                while True:
                    try:
                        yield sse(await asyncio.wait_for(queue.get(), 25))
                    except TimeoutError:
                        yield ": ping\n\n"
            finally:
                unsubscribe()

        return event_stream(stream())

    # ---------- errors, health, MCP and the web app ----------

    @app.exception_handler(AppError)
    def app_error(_: Request, error: AppError):
        return JSONResponse({"error": error.as_dict()}, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    def invalid_input(_: Request, error: RequestValidationError):
        issue = error.errors()[0]
        where = ".".join(str(part) for part in issue["loc"] if part != "body") or "body"
        return JSONResponse({"error": {"code": "INVALID_INPUT", "message": f"{where}: {issue['msg']}"}}, status_code=400)

    @app.get("/healthz")
    def health():
        return {"ok": True, "restaurants": len(catalog.restaurants), "dishes": len(catalog.dishes)}

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
    def unknown_endpoint(path: str):
        raise AppError("NOT_FOUND", "No such endpoint.", 404)

    # A Route, not a mount: a mount would redirect /mcp to /mcp/.
    app.router.routes.append(Route("/mcp", BearerAuth(mcp_app, auth), include_in_schema=False))
    if WEB_DIR.exists():
        app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"))

        @app.get("/{path:path}", include_in_schema=False)
        def web_app(path: str):
            return FileResponse(WEB_DIR / "index.html")

    return app
