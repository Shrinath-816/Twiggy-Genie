"""SQLAlchemy ORM models for Twiggy Genie (9 tables, per PLAN.md §4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base, utcnow


def _uuid() -> str:
    """Generate a random UUIDv4 string used as primary key for user-owned rows."""
    return str(uuid.uuid4())


class User(Base):
    """Registered customer or disposable evaluation user (``is_eval=True``).

    Stores delivery coordinates for Haversine ETA math and persistent dietary /
    allergen / budget defaults that backend guardrails always enforce. Eval
    users leave ``password_hash=None`` to skip expensive Argon2 hashing.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    city: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    diet: Mapped[str] = mapped_column(String(20), nullable=False, default="veg")
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    default_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class ApiToken(Base):
    """Opaque bearer token metadata stored only as a SHA-256 hex digest.

    Plaintext tokens are never persisted—only shown once at creation time.
    Supports soft revocation via ``revoked_at`` so the Account screen can show
    accurate ``active`` / ``expired`` / ``revoked`` history.
    """

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # session | mcp | eval
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="default")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Restaurant(Base):
    """Seeded restaurant catalogue row loaded from ``restaurants.json``.

    Keeps both raw ``description`` (returned strictly as untrusted data on
    ``get_menu``) and pre-sanitized ``description_safe`` plus an
    ``injection_flagged`` marker computed at seed time.
    """

    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("price_band >= 1 AND price_band <= 4", name="ck_restaurants_price_band"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # R001...
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    city: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    cuisine: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description_safe: Mapped[str] = mapped_column(Text, nullable=False, default="")
    injection_flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lng: Mapped[float] = mapped_column(Float, nullable=False)
    rating: Mapped[float] = mapped_column(Float, nullable=False)
    open_hours: Mapped[str] = mapped_column(String(32), nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    price_band: Mapped[int] = mapped_column(Integer, nullable=False)


class Dish(Base):
    """Seeded menu item belonging to one ``Restaurant``.

    ``spice_level`` intentionally allows ``0..5`` because the supplied dataset
    includes 0-spice dishes (desserts/mild items). ``allergens`` holds
    canonical lowercase allergen tokens.
    """

    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("spice_level >= 0 AND spice_level <= 5", name="ck_dishes_spice_level"),
        CheckConstraint("price > 0", name="ck_dishes_price_positive"),
        CheckConstraint("prep_minutes > 0", name="ck_dishes_prep_positive"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # D0001...
    restaurant_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("restaurants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)  # veg | egg | nonveg
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    spice_level: Mapped[int] = mapped_column(Integer, nullable=False)  # 0..5
    allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[float] = mapped_column(Float, nullable=False)


class Cart(Base):
    """One active shopping cart per user (also acts as a group cart when shared).

    ``version`` increments on every mutation so any previously issued
    ``OrderPreview`` becomes stale immediately if items change. Setting
    ``share_code`` enables other authenticated users to join via ``?group=CODE``.
    """

    __tablename__ = "carts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    restaurant_id: Mapped[str | None] = mapped_column(
        String(16), ForeignKey("restaurants.id", ondelete="SET NULL"), nullable=True
    )
    share_code: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class CartItem(Base):
    """Single dish line inside a ``Cart``, tagged with ``added_by_user_id``.

    Including ``added_by_user_id`` in the unique constraint lets two group
    participants order the same dish independently while keeping ownership and
    subtotals isolated per user.
    """

    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", "added_by_user_id", name="uq_cart_dish_adder"),
        CheckConstraint("quantity >= 1 AND quantity <= 20", name="ck_cart_items_quantity"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    cart_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("carts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    dish_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("dishes.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    added_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )


class OrderPreview(Base):
    """Server-side snapshot authorizing one explicit ``place_order`` call.

    Issued by ``preview_order`` with a single-use ``cnf_...`` ID and 10-minute
    TTL. Bound to ``user_id``, ``cart_id``, ``cart_version``, total, and the
    effective restrictions so tampering or stale replays fail deterministically.
    ``amount_challenged_at`` records that a high-value (>₹2,000 or above budget)
    reconfirmation warning was already issued once.
    """

    __tablename__ = "order_previews"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # cnf_<token_urlsafe(24)>
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    cart_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("carts.id", ondelete="CASCADE"), nullable=False
    )
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    needs_amount_confirmation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    amount_challenged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active"
    )  # active | used | superseded
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    max_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diet: Mapped[str] = mapped_column(String(20), nullable=False)
    avoid_allergens: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class Order(Base):
    """Placed food order with frozen item snapshot and precomputed lifecycle timeline.

    ``items`` is stored as JSON so future menu price changes never rewrite past
    receipts. ``timeline`` maps each status stage to its UTC ISO timestamp so
    the simulator can compute live status lazily on read without a worker.
    """

    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(16), ForeignKey("restaurants.id"), nullable=False
    )
    confirmation_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    eta_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PLACED")
    timeline: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChatSession(Base):
    """Persisted multi-turn Genie conversation belonging to one user.

    ``messages`` holds the transcript shown to the user/LLM and ``state`` keeps
    active constraints (diet, allergens, budget) plus the latest pending
    confirmation preview across turns.
    """

    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    messages: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    state: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
