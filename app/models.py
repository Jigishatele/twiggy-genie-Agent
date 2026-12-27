"""Database schema (SQLAlchemy). Postgres in production, SQLite on a laptop: the same models run on both."""

import json
import secrets
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import JSON, CheckConstraint, DateTime, Engine, ForeignKey, Index, TypeDecorator, create_engine, event, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

DATA_DIR = Path(__file__).parent.parent / "data"


def now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


class UtcDateTime(TypeDecorator):
    """SQLite drops time zones, so put UTC back when reading."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UtcDateTime, list[str]: JSON, dict: JSON}


class Restaurant(Base):
    __tablename__ = "restaurants"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    city: Mapped[str]
    cuisine: Mapped[str]
    description: Mapped[str]  # untrusted: some rows contain prompt injections
    lat: Mapped[float]
    lng: Mapped[float]
    rating: Mapped[float]
    open_hours: Mapped[str]
    is_open: Mapped[bool]
    price_band: Mapped[int]


class Dish(Base):
    __tablename__ = "dishes"
    id: Mapped[str] = mapped_column(primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str]
    veg_type: Mapped[str] = mapped_column(CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')"))
    jain_friendly: Mapped[bool]
    spice_level: Mapped[int]
    allergens: Mapped[list[str]]
    price: Mapped[int]
    prep_minutes: Mapped[int]
    rating: Mapped[float]


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(unique=True)  # null for users made by /api/eval/token
    password_hash: Mapped[str | None]
    name: Mapped[str]
    city: Mapped[str]
    address: Mapped[str]
    lat: Mapped[float]
    lng: Mapped[float]
    diet: Mapped[str] = mapped_column(CheckConstraint("diet IN ('veg', 'jain', 'eggetarian', 'nonveg')"))
    allergens: Mapped[list[str]]
    budget: Mapped[int | None] = mapped_column(CheckConstraint("budget > 0"))
    created_at: Mapped[datetime] = mapped_column(default=now)


class Token(Base):
    """Only a SHA-256 of each token is stored, so a database leak does not leak sessions."""

    __tablename__ = "tokens"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]


class Cart(Base):
    """One cart per user. The row is also the lock that keeps two writers apart."""

    __tablename__ = "carts"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    share_code: Mapped[str | None] = mapped_column(unique=True)


class CartItem(Base):
    __tablename__ = "cart_items"
    user_id: Mapped[str] = mapped_column(ForeignKey("carts.user_id", ondelete="CASCADE"), primary_key=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    added_by: Mapped[str] = mapped_column(primary_key=True, default="")  # friend's name on a group order, "" for the owner
    quantity: Mapped[int] = mapped_column(CheckConstraint("quantity > 0"))


class Confirmation(Base):
    __tablename__ = "confirmations"
    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    fingerprint: Mapped[str]  # hash of the exact items, prices and address the user was shown
    ask_again: Mapped[str | None]  # why a second yes is needed; null when one is enough
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    status: Mapped[str] = mapped_column(
        CheckConstraint("status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')")
    )
    total: Mapped[int]
    address: Mapped[str]
    eta_minutes: Mapped[int]
    placed_at: Mapped[datetime]
    next_step_at: Mapped[datetime | None] = mapped_column(index=True)  # when the simulator advances it; null once finished
    __table_args__ = (Index("orders_by_user", "user_id", "placed_at"),)


class OrderItem(Base):
    __tablename__ = "order_items"
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    added_by: Mapped[str] = mapped_column(primary_key=True, default="")
    quantity: Mapped[int]
    unit_price: Mapped[int]


class OrderEvent(Base):
    __tablename__ = "order_events"
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(primary_key=True)
    at: Mapped[datetime]


class Conversation(Base):
    __tablename__ = "conversations"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[dict]


# ---------- connection and seed data ----------


def connect(url: str) -> sessionmaker[Session]:
    """Opens the database, creates missing tables and loads the dataset on first use."""
    if url.startswith(("postgres://", "postgresql://")):
        # Hosted databases drop idle connections, and their connection poolers can break prepared statements.
        engine = create_engine("postgresql+psycopg://" + url.split("://", 1)[1], pool_pre_ping=True, connect_args={"prepare_threshold": None})
    else:
        engine = create_engine(url, connect_args={"timeout": 30})
        _make_sqlite_strict(engine)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    _seed(sessions)
    return sessions


def _make_sqlite_strict(engine: Engine) -> None:
    """SQLite ignores SELECT ... FOR UPDATE, so each transaction takes the write lock when it begins."""

    @event.listens_for(engine, "connect")
    def on_connect(connection, _):
        connection.isolation_level = None
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")

    @event.listens_for(engine, "begin")
    def on_begin(connection):
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _seed(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as db:
        if db.scalar(select(func.count()).select_from(Dish)):
            return
        for model, name in ((Restaurant, "restaurants"), (Dish, "dishes")):
            rows = json.loads((DATA_DIR / f"{name}.json").read_text(encoding="utf-8"))
            db.execute(model.__table__.insert(), rows)
