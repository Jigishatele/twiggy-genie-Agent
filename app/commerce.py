"""Carts, confirmations, orders and the order-status simulator."""

import asyncio
import hashlib
import json
import logging
import re
import secrets
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
from statistics import multimode

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .catalog import Catalog
from .domain import HIGH_VALUE_LIMIT, AppError, Limits, conflicts, travel_minutes
from .models import Cart, CartItem, Confirmation, Order, OrderEvent, OrderItem, User, new_id, now

log = logging.getLogger("twiggy")

ORDER_FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = ("PLACED", "ACCEPTED")
CONFIRMATION_LIFETIME = timedelta(minutes=10)
MAX_PER_DISH = 50


class EventHub:
    """Sends live updates to open browser tabs. publish() may be called from any thread."""

    def __init__(self):
        self.listeners: dict[str, set[Callable[[dict], None]]] = defaultdict(set)

    def subscribe(self, user_id: str) -> tuple[asyncio.Queue, Callable[[], None]]:
        loop, queue = asyncio.get_running_loop(), asyncio.Queue()

        def listener(event: dict) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event)

        self.listeners[user_id].add(listener)
        return queue, lambda: self.listeners[user_id].discard(listener)

    def publish(self, user_id: str, kind: str, data: dict) -> None:
        for listener in list(self.listeners.get(user_id, ())):
            listener({"type": kind, "data": data})


class Commerce:
    def __init__(self, sessions: sessionmaker[Session], catalog: Catalog, stage_seconds: float):
        self.sessions = sessions
        self.catalog = catalog
        self.stage = timedelta(seconds=stage_seconds)
        self.events = EventHub()
        self.on_order_placed: Callable[[], None] = lambda: None  # wakes the simulator

    # ---------- cart ----------

    def view_cart(self, user: User) -> dict:
        with self.sessions.begin() as db:
            return self._view_cart(db, user)

    def _view_cart(self, db: Session, user: User) -> dict:
        rows = db.scalars(select(CartItem).where(CartItem.user_id == user.id).order_by(CartItem.dish_id, CartItem.added_by)).all()
        items = []
        for row in rows:
            dish = self.catalog.dish(row.dish_id)
            items.append({
                "dish_id": dish.id, "name": dish.name, "quantity": row.quantity, "unit_price": dish.price,
                "line_total": dish.price * row.quantity, "veg_type": dish.veg_type, "spice_level": dish.spice_level,
                "allergens": dish.allergens, "added_by": row.added_by,
            })  # fmt: skip
        dishes = [self.catalog.dish(row.dish_id) for row in rows]
        restaurant = self.catalog.restaurant(dishes[0].restaurant_id) if dishes else None
        total = sum(item["line_total"] for item in items)
        return {
            "restaurant": {"id": restaurant.id, "name": restaurant.name} if restaurant else None,
            "items": items,
            "total": total,
            "eta_minutes": travel_minutes(restaurant, user) + max(d.prep_minutes for d in dishes) if restaurant else None,
            "budget": user.budget,
            "over_budget": user.budget is not None and total > user.budget,
            "share_code": db.scalar(select(Cart.share_code).where(Cart.user_id == user.id)),
        }

    def _lock_cart(self, db: Session, user: User) -> None:
        """Makes other writers to this user's cart wait until the transaction ends. The user row always exists, the cart may not."""
        db.execute(select(User.id).where(User.id == user.id).with_for_update())
        if not db.get(Cart, user.id):
            db.add(Cart(user_id=user.id))
            db.flush()

    def _assert_orderable(self, dish_id: str, user: User, limits: Limits = Limits()):
        """The one gate every dish passes on its way into a cart, and again at preview and at order time."""
        dish = self.catalog.dish(dish_id)
        restaurant = self.catalog.restaurant(dish.restaurant_id)
        if reasons := conflicts(dish, user, limits):
            raise AppError("UNSAFE_DISH", f"{dish.name} was not added: {', '.join(reasons)}.", 422, dish_id=dish.id, reasons=reasons)
        if not restaurant.is_open:
            raise AppError("RESTAURANT_CLOSED", f"{restaurant.name} is closed and cannot take orders.", 409)
        if restaurant.city != user.city:
            raise AppError("OUT_OF_AREA", f"{restaurant.name} is in {restaurant.city} and does not deliver to {user.city}.", 422)
        return dish, restaurant

    def add_to_cart(self, user: User, dish_id: str, quantity: int = 1, *, replace_cart: bool = False, added_by: str = "", limits: Limits = Limits()) -> dict:
        dish, restaurant = self._assert_orderable(dish_id, user, limits)
        with self.sessions.begin() as db:
            self._lock_cart(db, user)
            cart = self._view_cart(db, user)
            if cart["restaurant"] and cart["restaurant"]["id"] != restaurant.id:
                if not replace_cart:
                    raise AppError(
                        "DIFFERENT_RESTAURANT",
                        f"The cart has items from {cart['restaurant']['name']}. One order is from one restaurant; "
                        f"pass replace_cart: true to start again with {restaurant.name}.",
                        409,
                    )
                db.execute(delete(CartItem).where(CartItem.user_id == user.id))
                cart["items"] = []
            already = sum(item["quantity"] for item in cart["items"] if item["dish_id"] == dish.id)
            if already + quantity > MAX_PER_DISH:
                raise AppError("TOO_MANY", f"At most {MAX_PER_DISH} of one dish per order.")
            if row := db.get(CartItem, (user.id, dish.id, added_by)):
                row.quantity += quantity
            else:
                db.add(CartItem(user_id=user.id, dish_id=dish.id, added_by=added_by, quantity=quantity))
            db.flush()
            cart = self._view_cart(db, user)
        self.events.publish(user.id, "cart", cart)
        return cart

    def update_cart(self, user: User, dish_id: str, quantity: int) -> dict:
        """Sets a dish already in the cart to an exact quantity; 0 removes it."""
        dish = self.catalog.dish(dish_id)
        if quantity > 0:
            self._assert_orderable(dish.id, user)
        with self.sessions.begin() as db:
            self._lock_cart(db, user)
            rows = db.scalars(select(CartItem).where(CartItem.user_id == user.id, CartItem.dish_id == dish.id).order_by(CartItem.added_by)).all()
            if not rows:
                raise AppError("NOT_IN_CART", f"{dish.name} is not in the cart.", 404)
            keep, *others = rows
            for row in others if quantity else rows:
                db.delete(row)
            if quantity:
                keep.quantity = quantity
            db.flush()
            cart = self._view_cart(db, user)
        self.events.publish(user.id, "cart", cart)
        return cart

    # ---------- preview and place ----------

    @staticmethod
    def _fingerprint(cart: dict, user: User) -> str:
        lines = [[item["dish_id"], item["added_by"], item["quantity"], item["unit_price"]] for item in cart["items"]]
        return hashlib.sha256(json.dumps([lines, user.address, user.lat, user.lng]).encode()).hexdigest()

    @staticmethod
    def _issue_confirmation(db: Session, user: User, fingerprint: str, ask_again: str | None) -> dict:
        confirmation = Confirmation(
            id=new_id("conf"), user_id=user.id, fingerprint=fingerprint, ask_again=ask_again, expires_at=now() + CONFIRMATION_LIFETIME
        )
        db.add(confirmation)
        return {"confirmation_id": confirmation.id, "expires_at": confirmation.expires_at.isoformat()}

    def preview_order(self, user: User, max_total: float | None = None) -> dict:
        with self.sessions.begin() as db:
            cart = self._view_cart(db, user)
            if not cart["items"]:
                raise AppError("EMPTY_CART", "The cart is empty. Add a dish first.")
            for item in cart["items"]:
                self._assert_orderable(item["dish_id"], user)

            total, warnings = cart["total"], []
            limit = min((x for x in (user.budget, max_total) if x is not None), default=None)
            if limit is not None and total > limit:
                warnings.append(f"₹{total} is over the ₹{limit:g} budget")
            if total > HIGH_VALUE_LIMIT:
                warnings.append(f"₹{total} is above ₹{HIGH_VALUE_LIMIT}")
            confirmation = self._issue_confirmation(db, user, self._fingerprint(cart, user), " and ".join(warnings) or None)
        return {
            **confirmation,
            "restaurant": cart["restaurant"], "items": cart["items"], "total": total,
            "address": user.address, "eta_minutes": cart["eta_minutes"],
            "needs_second_confirmation": bool(warnings), "warnings": warnings,
            "next_step": "Show this to the user and wait for a clear yes. Only then call place_order with confirmation_id.",
        }  # fmt: skip

    def place_order(self, user: User, confirmation_id: str) -> dict:
        with self.sessions.begin() as db:
            # Locking the cart first means a concurrent edit or a second place_order waits its turn.
            self._lock_cart(db, user)
            confirmation = db.scalar(select(Confirmation).where(Confirmation.id == confirmation_id, Confirmation.user_id == user.id))
            if not confirmation:
                raise AppError("INVALID_CONFIRMATION", "Unknown confirmation id. Call preview_order and show the user the result first.", 403)
            if confirmation.used_at:
                raise AppError("CONFIRMATION_USED", "This confirmation id was already used.", 409)
            if confirmation.expires_at <= now():
                raise AppError("CONFIRMATION_EXPIRED", "This confirmation expired. Call preview_order again.", 410)

            cart = self._view_cart(db, user)
            if not cart["items"] or self._fingerprint(cart, user) != confirmation.fingerprint:
                raise AppError("CART_CHANGED", "The cart or address changed after the preview. Call preview_order again.", 409)
            for item in cart["items"]:
                self._assert_orderable(item["dish_id"], user)

            confirmation.used_at = now()
            second = None
            if confirmation.ask_again:
                # First yes on a large or over-budget order: swap it for a new id that needs its own yes.
                second = self._issue_confirmation(db, user, confirmation.fingerprint, None)
            else:
                order_id = self._create_order(db, user, cart)

        # Raised after the transaction, so the swapped confirmation id is saved.
        if second:
            raise AppError(
                "SECOND_CONFIRMATION_REQUIRED",
                f"Not placed yet: {confirmation.ask_again}. Ask the user once more, then call place_order with the new confirmation_id.",
                409,
                **second,
            )
        self.events.publish(user.id, "cart", self.view_cart(user))
        self.on_order_placed()
        return self.track_order(user.id, order_id)

    def _create_order(self, db: Session, user: User, cart: dict) -> str:
        placed_at = now()
        order = Order(
            id=new_id("order"), user_id=user.id, restaurant_id=cart["restaurant"]["id"], status="PLACED", total=cart["total"],
            address=user.address, eta_minutes=cart["eta_minutes"], placed_at=placed_at, next_step_at=placed_at + self.stage,
        )  # fmt: skip
        db.add(order)
        db.flush()
        for item in cart["items"]:
            db.add(OrderItem(order_id=order.id, dish_id=item["dish_id"], added_by=item["added_by"], quantity=item["quantity"], unit_price=item["unit_price"]))
        db.add(OrderEvent(order_id=order.id, status="PLACED", at=placed_at))
        db.execute(delete(CartItem).where(CartItem.user_id == user.id))
        db.execute(delete(Cart).where(Cart.user_id == user.id))
        return order.id

    # ---------- orders ----------

    def track_order(self, user_id: str, order_id: str | None = None) -> dict:
        """The given order, or the user's latest. Someone else's order looks exactly like a missing one."""
        with self.sessions.begin() as db:
            query = select(Order).where(Order.user_id == user_id).order_by(Order.placed_at.desc()).limit(1)
            order = db.scalar(query.where(Order.id == order_id) if order_id else query)
            if not order:
                raise AppError("ORDER_NOT_FOUND", f'No order "{order_id}".' if order_id else "You have no orders yet.", 404)
            return self._describe_order(db, order)

    def _describe_order(self, db: Session, order: Order) -> dict:
        items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.dish_id))
        history = db.scalars(select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.at))
        restaurant = self.catalog.restaurant(order.restaurant_id)
        return {
            "order_id": order.id, "status": order.status,
            "restaurant": {"id": restaurant.id, "name": restaurant.name},
            "items": [
                {"dish_id": i.dish_id, "name": self.catalog.dish(i.dish_id).name, "quantity": i.quantity, "unit_price": i.unit_price, "added_by": i.added_by}
                for i in items
            ],
            "total": order.total, "address": order.address, "eta_minutes": order.eta_minutes,
            "placed_at": order.placed_at.isoformat(), "can_cancel": order.status in CANCELLABLE,
            "history": [{"status": event.status, "at": event.at.isoformat()} for event in history],
        }  # fmt: skip

    def cancel_order(self, user: User, order_id: str) -> dict:
        with self.sessions.begin() as db:
            # The status is part of the condition, so this and the simulator cannot both win.
            cancelled = db.execute(
                update(Order)
                .where(Order.id == order_id, Order.user_id == user.id, Order.status.in_(CANCELLABLE))
                .values(status="CANCELLED", next_step_at=None)
            ).rowcount
            if cancelled:
                db.add(OrderEvent(order_id=order_id, status="CANCELLED", at=now()))
        order = self.track_order(user.id, order_id)
        if not cancelled:
            raise AppError("CANNOT_CANCEL", f"The order is {order['status']} and can no longer be cancelled.", 409)
        self.events.publish(user.id, "order", order)
        return order

    def list_orders(self, user: User) -> list[dict]:
        with self.sessions.begin() as db:
            orders = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(20)).all()
            return [self._describe_order(db, order) for order in orders]

    def usual(self, user: User, restaurant_name: str = "") -> list[dict]:
        """Dishes this user orders most, still safe and available today."""
        with self.sessions.begin() as db:
            rows = db.execute(
                select(OrderItem.dish_id, OrderItem.quantity)
                .join(Order, Order.id == OrderItem.order_id)
                .where(Order.user_id == user.id, Order.status != "CANCELLED", OrderItem.added_by == "")
                .order_by(Order.placed_at.desc())
            ).all()
        quantities: dict[str, list[int]] = defaultdict(list)
        for dish_id, quantity in rows:  # newest first, so ties go to the more recent dish
            quantities[dish_id].append(quantity)

        wanted = re.sub(r"'s\b", "", restaurant_name.lower()).strip()
        favourites = []
        for dish_id in sorted(quantities, key=lambda dish_id: len(quantities[dish_id]), reverse=True):
            try:
                dish, restaurant = self._assert_orderable(dish_id, user)
            except AppError:
                continue
            if wanted in restaurant.name.lower():
                favourites.append({
                    "dish_id": dish.id, "name": dish.name, "price": dish.price, "restaurant_id": restaurant.id,
                    "restaurant_name": restaurant.name, "times_ordered": len(quantities[dish_id]),
                    "usual_quantity": min(multimode(quantities[dish_id])),  # one party order of 10 is not the usual
                })  # fmt: skip
        return favourites[:5]

    # ---------- group orders ----------

    def share_cart(self, user: User) -> str:
        with self.sessions.begin() as db:
            self._lock_cart(db, user)
            cart = self._view_cart(db, user)
            if not cart["items"]:
                raise AppError("EMPTY_CART", "Add a dish first, so friends know which restaurant to pick from.")
            code = cart["share_code"] or secrets.token_urlsafe(12)
            db.execute(update(Cart).where(Cart.user_id == user.id).values(share_code=code))
        self.events.publish(user.id, "cart", {**cart, "share_code": code})
        return code

    def cart_owner(self, share_code: str) -> str:
        with self.sessions.begin() as db:
            if owner := db.scalar(select(Cart.user_id).where(Cart.share_code == share_code)):
                return owner
        raise AppError("GROUP_NOT_FOUND", "This group order is closed or was already placed.", 404)

    # ---------- order-status simulator ----------

    def seconds_until_due(self) -> float | None:
        with self.sessions.begin() as db:
            due = db.scalar(select(func.min(Order.next_step_at)))
        return None if due is None else max(0.0, (due - now()).total_seconds())

    def advance_due_orders(self) -> None:
        with self.sessions.begin() as db:
            due = db.scalars(select(Order).where(Order.next_step_at <= now())).all()
        for order in due:
            next_status = ORDER_FLOW[ORDER_FLOW.index(order.status) + 1]
            with self.sessions.begin() as db:
                moved = db.execute(
                    update(Order)
                    .where(Order.id == order.id, Order.status == order.status)
                    .values(status=next_status, next_step_at=None if next_status == "DELIVERED" else now() + self.stage)
                ).rowcount
                if moved:
                    db.add(OrderEvent(order_id=order.id, status=next_status, at=now()))
            if moved:
                self.events.publish(order.user_id, "order", self.track_order(order.user_id, order.id))

    async def run_simulator(self) -> None:
        """Sleeps until the next order is due, so an idle server never touches the database."""
        loop, wake = asyncio.get_running_loop(), asyncio.Event()
        self.on_order_placed = lambda: loop.call_soon_threadsafe(wake.set)
        while True:
            try:
                wait = await asyncio.to_thread(self.seconds_until_due)
                try:
                    await asyncio.wait_for(wake.wait(), wait)
                    wake.clear()
                except TimeoutError:
                    await asyncio.to_thread(self.advance_due_orders)
            except Exception:
                log.exception("simulator failed, trying again in 5 seconds")
                await asyncio.sleep(5)
