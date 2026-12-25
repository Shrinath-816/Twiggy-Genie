"""Shared Pydantic I/O schemas for dataset validation, REST API, and MCP tools."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DietType = Literal["veg", "eggetarian", "jain", "nonveg"]
VegType = Literal["veg", "egg", "nonveg"]
TokenKind = Literal["session", "mcp", "eval"]
OrderStatus = Literal[
    "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
]

VALID_DIETS: set[str] = {"veg", "eggetarian", "jain", "nonveg"}
VALID_VEG_TYPES: set[str] = {"veg", "egg", "nonveg"}


# ---------- Dataset validation schemas ----------


class RestaurantSeed(BaseModel):
    """Strict validation schema for entries in ``restaurants.json``.

    ``extra="forbid"`` catches unexpected dataset changes immediately during
    seeding instead of silently dropping fields.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^R\d{3}$")
    name: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=80)
    cuisine: str = Field(min_length=1, max_length=80)
    description: str = ""
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)
    rating: float = Field(ge=0.0, le=5.0)
    open_hours: str = Field(pattern=r"^\d{2}:\d{2}-\d{2}:\d{2}$")
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class DishSeed(BaseModel):
    """Strict validation schema for entries in ``dishes.json``.

    Allows ``spice_level`` from ``0`` to ``5`` to match the actual dataset.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^D\d{4}$")
    restaurant_id: str = Field(pattern=r"^R\d{3}$")
    name: str = Field(min_length=1, max_length=200)
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str] = Field(default_factory=list)
    price: int = Field(gt=0)
    prep_minutes: int = Field(gt=0)
    rating: float = Field(ge=0.0, le=5.0)

    @field_validator("allergens", mode="before")
    @classmethod
    def _clean_allergens(cls, value: object) -> list[str]:
        """Accept either a list or semicolon-delimited string and normalize casing.

        CSV-derived records sometimes encode allergens as ``"dairy;gluten"``;
        normalizing here keeps downstream allergen checks uniform.
        """
        if value is None:
            return []
        if isinstance(value, str):
            return [item.strip().lower() for item in value.split(";") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip().lower() for item in value if str(item).strip()]
        raise ValueError("allergens must be a list of strings")


# ---------- Error ----------


class ErrorResponse(BaseModel):
    code: str
    message: str


# ---------- Auth & Profile ----------


class SignupRequest(BaseModel):
    """Input schema for ``POST /api/auth/signup``; normalizes and checks email."""

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=6, max_length=200)
    name: str = Field(min_length=1, max_length=120)
    address: str = Field(default="", max_length=500)
    city: str = Field(min_length=1, max_length=80)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int | None = Field(default=None, gt=0)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        email = value.strip().lower()
        if "@" not in email or "." not in email.split("@", 1)[-1]:
            raise ValueError("Invalid email address")
        return email


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=200)

    @field_validator("email")
    @classmethod
    def _norm_email(cls, value: str) -> str:
        return value.strip().lower()


class EvalTokenRequest(BaseModel):
    """Payload accepted by ``POST /api/eval/token`` to provision a test user."""

    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(min_length=1, max_length=80)
    budget: int | None = Field(default=None, gt=0)
    name: str | None = Field(default=None, max_length=120)


class EvalTokenResponse(BaseModel):
    """Response returned by ``POST /api/eval/token`` with the usable bearer token."""

    token: str
    user_id: str
    city: str
    diet: DietType
    allergens: list[str]
    default_budget: int | None = None
    expires_at: datetime


class UpdateProfileRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, min_length=1, max_length=80)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    diet: DietType | None = None
    allergens: list[str] | None = None
    default_budget: int | None = Field(default=None, gt=0)
    clear_default_budget: bool = False


class UsualDishOut(BaseModel):
    dish_id: str
    name: str
    restaurant_id: str
    restaurant_name: str
    order_count: int
    total_quantity: int
    price: int
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    is_open: bool = True


class UsualsOut(BaseModel):
    top_restaurant_id: str | None = None
    top_restaurant_name: str | None = None
    top_dishes: list[UsualDishOut] = Field(default_factory=list)


class UserProfile(BaseModel):
    id: str
    email: str
    name: str
    address: str
    city: str
    lat: float
    lng: float
    diet: DietType
    allergens: list[str]
    default_budget: int | None = None
    is_eval: bool = False
    created_at: datetime
    usuals: UsualsOut | None = None


class AuthResponse(BaseModel):
    token: str
    expires_at: datetime
    user: UserProfile


class CreateTokenRequest(BaseModel):
    name: str = Field(default="MCP Client", min_length=1, max_length=120)


class TokenInfo(BaseModel):
    id: str
    name: str
    kind: TokenKind
    expires_at: datetime
    created_at: datetime
    revoked_at: datetime | None = None
    status: Literal["active", "expired", "revoked"] = "active"


class CreateTokenResponse(TokenInfo):
    token: str


# ---------- Meta & Catalogue ----------


class CityMeta(BaseModel):
    name: str
    restaurant_count: int
    centroid_lat: float
    centroid_lng: float


class MetaResponse(BaseModel):
    catalogue_loaded: bool
    restaurant_count: int
    dish_count: int
    cities: list[CityMeta]
    cuisines: list[str]
    allergens: list[str]
    flagged_restaurants_count: int
    spice_level_min: int = 0
    spice_level_max: int = 5


class DishSummary(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int
    safe_for_you: bool = True
    unsafe_reason: str | None = None


class RestaurantSearchHit(BaseModel):
    """Search result deliberately excludes free-text descriptions (minimal exposure)."""

    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int = Field(ge=1, le=4)
    open_hours: str
    is_open: bool
    distance_km: float
    eta_minutes: int | None = None
    hidden_dishes_count: int = 0
    matching_dishes: list[DishSummary] = Field(default_factory=list)


class SearchResult(BaseModel):
    city: str
    applied_diet: DietType
    applied_avoid_allergens: list[str]
    total_restaurants: int
    total_hidden_dishes: int
    restaurants: list[RestaurantSearchHit]


class MenuOut(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    description_untrusted: str
    description_safe: str
    injection_flagged: bool
    rating: float
    price_band: int = Field(ge=1, le=4)
    open_hours: str
    is_open: bool
    distance_km: float
    travel_minutes: int
    dishes: list[DishSummary]


# ---------- Cart & Group Cart ----------


class AddCartItemRequest(BaseModel):
    dish_id: str = Field(min_length=1, max_length=32)
    quantity: int = Field(default=1, ge=1, le=20)
    replace_cart: bool = False
    avoid_allergens: list[str] | None = None
    diet: DietType | None = None


class UpdateCartItemRequest(BaseModel):
    quantity: int = Field(ge=0, le=20)


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    unit_price: int
    quantity: int
    line_total: int
    prep_minutes: int
    added_by_user_id: str
    added_by_name: str
    safe_for_you: bool = True
    unsafe_reason: str | None = None


class CartOut(BaseModel):
    cart_id: str
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    restaurant_is_open: bool | None = None
    share_code: str | None = None
    version: int
    items: list[CartItemOut]
    total: int
    item_count: int
    eta_minutes: int | None = None
    invalidated_preview: bool = False


class ShareCartResponse(BaseModel):
    share_code: str
    cart_id: str
    restaurant_id: str | None = None
    restaurant_name: str | None = None


class GroupParticipantSubtotal(BaseModel):
    user_id: str
    user_name: str
    item_count: int
    subtotal: int


class GroupCartOut(BaseModel):
    """Shared group cart response including participant-level subtotals.

    ``is_owner`` tells the frontend whether the authenticated caller may
    preview and place the final group order.
    """

    share_code: str
    owner_name: str
    is_owner: bool = False
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    restaurant_is_open: bool | None = None
    version: int
    items: list[CartItemOut]
    subtotals_by_user: list[GroupParticipantSubtotal] = Field(default_factory=list)
    total: int
    item_count: int


# ---------- Preview & Orders ----------


class PreviewOrderRequest(BaseModel):
    max_total: int | None = Field(default=None, gt=0)
    avoid_allergens: list[str] | None = None
    diet: DietType | None = None


class PreviewItemOut(BaseModel):
    dish_id: str
    name: str
    unit_price: int
    quantity: int
    line_total: int
    added_by_user_id: str
    added_by_name: str
    veg_type: VegType
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]


class OrderPreviewOut(BaseModel):
    """Validated preview snapshot returned by ``preview_order`` (REST and MCP).

    Clients must display ``total``, ``items``, and any high-value challenge
    ``reasons`` to the user before passing ``confirmation_id`` to ``place_order``.
    """

    confirmation_id: str
    cart_id: str
    cart_version: int
    restaurant_id: str
    restaurant_name: str
    items: list[PreviewItemOut]
    total: int
    eta_minutes: int
    address: str
    needs_amount_confirmation: bool
    amount_challenge_threshold: int | None = None
    effective_diet: DietType
    effective_avoid_allergens: list[str]
    max_total: int | None = None
    expires_at: datetime
    reasons: list[str] = Field(default_factory=list)
    next_step: str


class PlaceOrderRequest(BaseModel):
    confirmation_id: str = Field(pattern=r"^cnf_[A-Za-z0-9_\-]+$")
    confirmed_total: int | None = Field(default=None, gt=0)


class OrderOut(BaseModel):
    """Serialized order state with live simulated status and remaining ETA."""

    id: str
    restaurant_id: str
    restaurant_name: str
    confirmation_id: str
    items: list[PreviewItemOut]
    total: int
    eta_minutes: int
    remaining_eta_minutes: int
    address: str
    status: OrderStatus
    timeline: dict[str, str]
    placed_at: datetime
    cancelled_at: datetime | None = None
    can_cancel: bool


# ---------- Chat / Genie Agent ----------


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)


class ChatSessionOut(BaseModel):
    id: str
    messages: list[dict]
    state: dict
    updated_at: datetime
