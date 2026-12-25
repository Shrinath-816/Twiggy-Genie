"""Single business-logic layer for Twiggy Genie.

Both REST routes and MCP tools wrap this module so all guardrails,
confirmation guarantees, and concurrency rules run at one choke point.
"""

from __future__ import annotations

import logging
import math
import os
import secrets
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database import as_utc, utcnow
from backend.guardrails import (
    check_amount_confirmation,
    check_dish_safety,
    check_max_total,
    merge_restrictions,
    normalize_allergens,
    stricter_diet,
)
from backend.models import Cart, CartItem, Dish, Order, OrderPreview, Restaurant, User
from backend.schemas import (
    CartItemOut,
    CartOut,
    CityMeta,
    DishSummary,
    GroupCartOut,
    GroupParticipantSubtotal,
    MenuOut,
    MetaResponse,
    OrderOut,
    OrderPreviewOut,
    PreviewItemOut,
    RestaurantSearchHit,
    SearchResult,
    UsualDishOut,
    UsualsOut,
)

logger = logging.getLogger("twiggy.commerce")

CONFIRMATION_TTL = timedelta(minutes=10)
IST = timezone(timedelta(hours=5, minutes=30))
MAX_ITEM_QTY = 20
TOP_DISHES_PER_RESTAURANT = 5

ACTIVE_CANCELABLE_STATUSES = {"PLACED", "ACCEPTED"}
STATUS_ORDER = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")

# SQLite lacks row-level SELECT ... FOR UPDATE, so serialize concurrent place_order
# attempts on SQLite to avoid SHARED->RESERVED upgrade deadlocks. Postgres uses FOR UPDATE.
_SQLITE_PLACE_LOCK = threading.Lock()


class CommerceError(Exception):
    """Expected domain error mapped to REST 4xx JSON and MCP ToolError."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _sim_scale() -> float:
    """Read ``SIM_SCALE`` (default ``1.0``) to speed up or slow down order ETA simulation."""
    raw = os.environ.get("SIM_SCALE", "1.0")
    try:
        val = float(raw)
        return val if val >= 0 else 1.0
    except ValueError:
        return 1.0


def _enforce_open_hours() -> bool:
    """Check whether ``ENFORCE_OPEN_HOURS`` enables IST clock-window checks."""
    return os.environ.get("ENFORCE_OPEN_HOURS", "false").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two GPS coordinates."""
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * radius * math.asin(min(1.0, math.sqrt(a)))


def travel_minutes(lat1: float, lng1: float, lat2: float, lng2: float) -> int:
    """Estimate courier travel minutes from Haversine distance.

    Applies a 1.3× road-distance factor, assumes 20 km/h city speed, and adds a
    5-minute pickup/handoff buffer.
    """
    km = haversine_km(lat1, lng1, lat2, lng2)
    return math.ceil((km * 1.3 / 20.0) * 60.0) + 5


def is_within_open_hours(open_hours: str, now: datetime | None = None) -> bool:
    """Check HH:MM-HH:MM window in IST, properly handling overnight windows (e.g. 18:00-02:00)."""
    try:
        start_s, end_s = open_hours.strip().split("-", 1)
        sh, sm = (int(x) for x in start_s.split(":", 1))
        eh, em = (int(x) for x in end_s.split(":", 1))
    except Exception:
        return True
    ref = (as_utc(now) or utcnow()).astimezone(IST)
    cur_min = ref.hour * 60 + ref.minute
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min <= end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def check_restaurant_accepting_orders(restaurant: Restaurant, now: datetime | None = None) -> None:
    """Reject orders for closed restaurants with HTTP 409 ``RESTAURANT_CLOSED``.

    Always checks the dataset's ``is_open`` flag; additionally checks IST
    ``open_hours`` only when ``ENFORCE_OPEN_HOURS=true``.
    """
    if not restaurant.is_open:
        raise CommerceError(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} ({restaurant.id}) is currently closed and not accepting orders.",
            status_code=409,
        )
    if _enforce_open_hours() and not is_within_open_hours(restaurant.open_hours, now):
        raise CommerceError(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} ({restaurant.id}) is outside open hours ({restaurant.open_hours}).",
            status_code=409,
        )


def get_city_centroids(db: Session) -> dict[str, tuple[float, float, int]]:
    """Aggregate average lat/lng and restaurant count per city from the DB."""
    rows = db.execute(
        select(
            Restaurant.city,
            func.avg(Restaurant.lat),
            func.avg(Restaurant.lng),
            func.count(Restaurant.id),
        ).group_by(Restaurant.city)
    ).all()
    return {
        str(city): (round(float(lat), 5), round(float(lng), 5), int(cnt))
        for city, lat, lng, cnt in rows
    }


def resolve_city_coords(
    db: Session, city: str, lat: float | None = None, lng: float | None = None
) -> tuple[str, float, float]:
    """Canonicalize city casing and supply default coordinates from the city centroid.

    Falls back to Bengaluru's centroid only if the catalogue has not been seeded yet.
    """
    centroids = get_city_centroids(db)
    matched_city = city.strip()
    for name in centroids:
        if name.lower() == matched_city.lower():
            matched_city = name
            break

    if lat is not None and lng is not None:
        return matched_city, lat, lng

    if matched_city in centroids:
        clat, clng, _ = centroids[matched_city]
        return matched_city, clat, clng

    # Fallback when catalogue is empty (before seeding)
    return matched_city, 12.9716, 77.5946


def get_meta(db: Session) -> MetaResponse:
    """Return public catalogue metadata used to populate signup/filter dropdowns."""
    centroids = get_city_centroids(db)
    cities = [
        CityMeta(name=name, restaurant_count=cnt, centroid_lat=clat, centroid_lng=clng)
        for name, (clat, clng, cnt) in sorted(centroids.items())
    ]
    cuisines = sorted(
        str(c) for c in db.scalars(select(Restaurant.cuisine).distinct()).all() if c
    )
    dish_count = int(db.scalar(select(func.count()).select_from(Dish)) or 0)
    rest_count = sum(c.restaurant_count for c in cities)
    flagged_count = int(
        db.scalar(
            select(func.count())
            .select_from(Restaurant)
            .where(Restaurant.injection_flagged.is_(True))
        )
        or 0
    )

    allergen_set: set[str] = set()
    for row_allergens in db.scalars(select(Dish.allergens)).all():
        if isinstance(row_allergens, list):
            allergen_set.update(str(a).strip().lower() for a in row_allergens if str(a).strip())

    return MetaResponse(
        catalogue_loaded=rest_count > 0 and dish_count > 0,
        restaurant_count=rest_count,
        dish_count=dish_count,
        cities=cities,
        cuisines=cuisines,
        allergens=sorted(allergen_set),
        flagged_restaurants_count=flagged_count,
        spice_level_min=0,
        spice_level_max=5,
    )


def _get_or_create_cart(db: Session, user_id: str, *, lock: bool = False) -> Cart:
    """Fetch the user's single ``Cart`` row, creating it lazily if absent.

    On Postgres, ``lock=True`` applies ``SELECT ... FOR UPDATE`` to prevent
    racing cart mutations or double order placement. On SQLite (which lacks row
    locks), concurrency is handled via ``_SQLITE_PLACE_LOCK`` in ``place_order``.
    Handles rare concurrent first-create races by catching ``IntegrityError``.
    """
    stmt = select(Cart).where(Cart.user_id == user_id)
    if lock and db.bind is not None and db.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    cart = db.scalar(stmt)
    if cart is not None:
        return cart
    cart = Cart(user_id=user_id, restaurant_id=None, version=0)
    db.add(cart)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        cart = db.scalar(stmt)
        if cart is None:
            raise
    return cart


def _supersede_active_previews(db: Session, cart_id: str) -> bool:
    """Mark any active ``OrderPreview`` rows for ``cart_id`` as ``superseded``.

    Why this exists:
        Guarantees latest-only semantics: any cart edit or new preview
        immediately invalidates earlier ``confirmation_id`` tokens so a stale
        confirmation can never place a modified cart.

    Returns:
        ``True`` if at least one previously active preview was invalidated.
    """
    result = db.execute(
        update(OrderPreview)
        .where(OrderPreview.cart_id == cart_id, OrderPreview.status == "active")
        .values(status="superseded")
        .execution_options(synchronize_session=False)
    )
    return (result.rowcount or 0) > 0


# ---------- Search & Menu ----------


def search_restaurants(
    db: Session,
    user: User,
    *,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    spice_min: int | None = None,
    spice_max: int | None = None,
    exclude_allergens: list[str] | None = None,
    diet: str | None = None,
    open_only: bool = True,
    city: str | None = None,
    limit: int = 10,
    now: datetime | None = None,
) -> SearchResult:
    """Search open restaurants and guardrail-safe dishes for the given user.

    Execution flow:
        1. Validate spice filters (0..5) and tighten-merge profile restrictions
           with any per-call ``veg_only`` / ``diet`` / ``exclude_allergens``.
        2. Query matching restaurants in ``city`` (default: ``user.city``).
        3. Load all dishes for those restaurants in one query (avoids N+1).
        4. Filter each dish through ``check_dish_safety()`` plus price, spice,
           query, and ETA filters; count blocked dishes in ``hidden_dishes_count``.
        5. Deliberately omit free-text restaurant descriptions so prompt
           injections cannot enter search results.

    Returns:
        ``SearchResult`` sorted by ``(-rating, eta_minutes, id)``. Read-only.
    """
    if spice_min is not None and not (0 <= spice_min <= 5):
        raise CommerceError("INVALID_FILTER", "spice_min must be between 0 and 5")
    if spice_max is not None and not (0 <= spice_max <= 5):
        raise CommerceError("INVALID_FILTER", "spice_max must be between 0 and 5")
    if spice_min is not None and spice_max is not None and spice_min > spice_max:
        raise CommerceError("INVALID_FILTER", "spice_min cannot exceed spice_max")

    req_diet = stricter_diet("veg", diet) if veg_only else diet
    eff_diet, eff_allergens = merge_restrictions(
        user.diet, user.allergens, req_diet, exclude_allergens
    )

    target_city = (city or user.city).strip()
    limit = max(1, min(int(limit), 50))

    stmt = select(Restaurant).where(func.lower(Restaurant.city) == target_city.lower())
    if cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.strip().lower())
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if open_only:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    restaurants = list(db.scalars(stmt).all())
    if open_only and _enforce_open_hours():
        restaurants = [r for r in restaurants if is_within_open_hours(r.open_hours, now)]

    if not restaurants:
        return SearchResult(
            city=target_city,
            applied_diet=eff_diet,  # type: ignore[arg-type]
            applied_avoid_allergens=eff_allergens,
            total_restaurants=0,
            total_hidden_dishes=0,
            restaurants=[],
        )

    rest_ids = [r.id for r in restaurants]
    all_dishes = list(db.scalars(select(Dish).where(Dish.restaurant_id.in_(rest_ids))).all())
    dishes_by_rest: dict[str, list[Dish]] = defaultdict(list)
    for dish in all_dishes:
        dishes_by_rest[dish.restaurant_id].append(dish)

    q = (query or "").strip().lower()
    hits: list[RestaurantSearchHit] = []
    total_hidden = 0

    for rest in restaurants:
        dist_km = round(haversine_km(user.lat, user.lng, rest.lat, rest.lng), 2)
        trav = travel_minutes(user.lat, user.lng, rest.lat, rest.lng)
        rest_name_match = bool(q) and (q in rest.name.lower() or q in rest.cuisine.lower())

        matching: list[DishSummary] = []
        hidden_count = 0

        for dish in dishes_by_rest.get(rest.id, []):
            safe, reason = check_dish_safety(
                dish.veg_type, dish.jain_friendly, dish.allergens, eff_diet, eff_allergens
            )
            if not safe:
                hidden_count += 1
                continue

            if q and not rest_name_match and q not in dish.name.lower():
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if spice_min is not None and dish.spice_level < spice_min:
                continue
            if spice_max is not None and dish.spice_level > spice_max:
                continue

            dish_eta = dish.prep_minutes + trav
            if max_eta_minutes is not None and dish_eta > max_eta_minutes:
                continue

            matching.append(
                DishSummary(
                    id=dish.id,
                    restaurant_id=dish.restaurant_id,
                    name=dish.name,
                    veg_type=dish.veg_type,  # type: ignore[arg-type]
                    jain_friendly=dish.jain_friendly,
                    spice_level=dish.spice_level,
                    allergens=list(dish.allergens or []),
                    price=dish.price,
                    prep_minutes=dish.prep_minutes,
                    rating=dish.rating,
                    eta_minutes=dish_eta,
                    safe_for_you=True,
                    unsafe_reason=None,
                )
            )

        if not matching:
            continue

        total_hidden += hidden_count
        matching.sort(key=lambda d: (-d.rating, d.price, d.id))
        top_dishes = matching[:TOP_DISHES_PER_RESTAURANT]
        rest_eta = min(d.eta_minutes for d in matching)

        hits.append(
            RestaurantSearchHit(
                id=rest.id,
                name=rest.name,
                city=rest.city,
                cuisine=rest.cuisine,
                rating=rest.rating,
                price_band=rest.price_band,
                open_hours=rest.open_hours,
                is_open=rest.is_open,
                distance_km=dist_km,
                eta_minutes=rest_eta,
                hidden_dishes_count=hidden_count,
                matching_dishes=top_dishes,
            )
        )

    hits.sort(key=lambda r: (-r.rating, r.eta_minutes or 9999, r.id))
    limited_hits = hits[:limit]

    return SearchResult(
        city=target_city,
        applied_diet=eff_diet,  # type: ignore[arg-type]
        applied_avoid_allergens=eff_allergens,
        total_restaurants=len(limited_hits),
        total_hidden_dishes=total_hidden,
        restaurants=limited_hits,
    )


def get_menu(db: Session, user: User, restaurant_id: str) -> MenuOut:
    """Fetch a restaurant's full menu annotated with per-user safety flags and ETA.

    Unlike ``search_restaurants``, ``get_menu`` returns unsafe dishes too so the
    UI can explain *why* an item is blocked (``safe_for_you=False`` + reason).
    Raw restaurant description is labeled ``description_untrusted`` alongside the
    pre-sanitized ``description_safe`` so callers know never to treat it as
    instructions. Read-only; raises 404 if restaurant does not exist.
    """
    rest = db.get(Restaurant, restaurant_id.strip().upper())
    if rest is None:
        raise CommerceError(
            "RESTAURANT_NOT_FOUND",
            f"Restaurant {restaurant_id} not found.",
            status_code=404,
        )

    dist_km = round(haversine_km(user.lat, user.lng, rest.lat, rest.lng), 2)
    trav = travel_minutes(user.lat, user.lng, rest.lat, rest.lng)
    dishes = list(
        db.scalars(
            select(Dish).where(Dish.restaurant_id == rest.id).order_by(Dish.id)
        ).all()
    )

    out_dishes: list[DishSummary] = []
    for dish in dishes:
        safe, reason = check_dish_safety(
            dish.veg_type, dish.jain_friendly, dish.allergens, user.diet, user.allergens
        )
        out_dishes.append(
            DishSummary(
                id=dish.id,
                restaurant_id=dish.restaurant_id,
                name=dish.name,
                veg_type=dish.veg_type,  # type: ignore[arg-type]
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
                price=dish.price,
                prep_minutes=dish.prep_minutes,
                rating=dish.rating,
                eta_minutes=dish.prep_minutes + trav,
                safe_for_you=safe,
                unsafe_reason=reason,
            )
        )

    return MenuOut(
        id=rest.id,
        name=rest.name,
        city=rest.city,
        cuisine=rest.cuisine,
        description_untrusted=rest.description,
        description_safe=rest.description_safe,
        injection_flagged=rest.injection_flagged,
        rating=rest.rating,
        price_band=rest.price_band,
        open_hours=rest.open_hours,
        is_open=rest.is_open,
        distance_km=dist_km,
        travel_minutes=trav,
        dishes=out_dishes,
    )


# ---------- Cart & Group Cart ----------


def _build_cart_out(
    db: Session,
    owner: User,
    cart: Cart,
    *,
    invalidated_preview: bool = False,
) -> CartOut:
    """Assemble a serialized ``CartOut`` view with live dish prices and ETA.

    Batch-loads dishes and item-adding users so each line shows who added it
    (important for group carts) and re-checks each dish against the *adder's*
    current profile restrictions. ETA uses the slowest dish prep time plus
    travel time to the cart owner's delivery address. Read-only.
    """
    items_rows = list(
        db.scalars(
            select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.dish_id)
        ).all()
    )
    rest = db.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None

    if not items_rows:
        return CartOut(
            cart_id=cart.id,
            restaurant_id=rest.id if rest else None,
            restaurant_name=rest.name if rest else None,
            restaurant_is_open=rest.is_open if rest else None,
            share_code=cart.share_code,
            version=cart.version,
            items=[],
            total=0,
            item_count=0,
            eta_minutes=None,
            invalidated_preview=invalidated_preview,
        )

    dish_ids = [ci.dish_id for ci in items_rows]
    adder_ids = {ci.added_by_user_id for ci in items_rows}
    dishes = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()}
    adders = {u.id: u for u in db.scalars(select(User).where(User.id.in_(adder_ids))).all()}

    items_out: list[CartItemOut] = []
    total = 0
    item_count = 0
    max_prep = 0

    for ci in items_rows:
        dish = dishes.get(ci.dish_id)
        if dish is None:
            continue
        adder = adders.get(ci.added_by_user_id, owner)
        safe, reason = check_dish_safety(
            dish.veg_type, dish.jain_friendly, dish.allergens, adder.diet, adder.allergens
        )
        line_total = dish.price * ci.quantity
        total += line_total
        item_count += ci.quantity
        max_prep = max(max_prep, dish.prep_minutes)
        items_out.append(
            CartItemOut(
                dish_id=dish.id,
                name=dish.name,
                veg_type=dish.veg_type,  # type: ignore[arg-type]
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
                unit_price=dish.price,
                quantity=ci.quantity,
                line_total=line_total,
                prep_minutes=dish.prep_minutes,
                added_by_user_id=ci.added_by_user_id,
                added_by_name=adder.name,
                safe_for_you=safe,
                unsafe_reason=reason,
            )
        )

    eta = None
    if rest is not None and items_out:
        eta = max_prep + travel_minutes(owner.lat, owner.lng, rest.lat, rest.lng)

    return CartOut(
        cart_id=cart.id,
        restaurant_id=rest.id if rest else None,
        restaurant_name=rest.name if rest else None,
        restaurant_is_open=rest.is_open if rest else None,
        share_code=cart.share_code,
        version=cart.version,
        items=items_out,
        total=total,
        item_count=item_count,
        eta_minutes=eta,
        invalidated_preview=invalidated_preview,
    )


def view_cart(db: Session, user: User) -> CartOut:
    """Return the authenticated user's cart (creating an empty row if first visit)."""
    cart = _get_or_create_cart(db, user.id)
    db.commit()
    return _build_cart_out(db, user, cart)


def _add_item_to_cart(
    db: Session,
    owner: User,
    adder: User,
    cart: Cart,
    *,
    dish_id: str,
    quantity: int,
    replace_cart: bool = False,
    avoid_allergens: list[str] | None = None,
    diet: str | None = None,
    now: datetime | None = None,
) -> CartOut:
    """Shared helper adding a dish line to a personal or group cart.

    State changes (inside one commit):
        1. Validates quantity (1..20), dish/restaurant existence, open status,
           and ``adder``'s diet/allergen guardrails (tighten-only).
        2. Enforces single-restaurant carts: clears existing items only when
           ``replace_cart=True``; otherwise raises HTTP 409 ``DIFFERENT_RESTAURANT``.
        3. Inserts a new ``CartItem`` tagged with ``adder.id`` or increments the
           existing line (capped at 20).
        4. Increments ``cart.version`` and supersedes any active ``OrderPreview``.
    """
    if not (1 <= quantity <= MAX_ITEM_QTY):
        raise CommerceError("INVALID_QUANTITY", f"Quantity must be between 1 and {MAX_ITEM_QTY}.")

    dish = db.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise CommerceError("DISH_NOT_FOUND", f"Dish {dish_id} not found.", status_code=404)

    rest = db.get(Restaurant, dish.restaurant_id)
    if rest is None:
        raise CommerceError(
            "RESTAURANT_NOT_FOUND",
            f"Restaurant {dish.restaurant_id} not found.",
            status_code=404,
        )

    check_restaurant_accepting_orders(rest, now)

    # Guardrails enforced against the adder's profile (tighten-only with request args)
    eff_diet, eff_allergens = merge_restrictions(
        adder.diet, adder.allergens, diet, avoid_allergens
    )
    safe, reason = check_dish_safety(
        dish.veg_type, dish.jain_friendly, dish.allergens, eff_diet, eff_allergens
    )
    if not safe:
        code = "ALLERGEN_CONFLICT" if reason and reason.startswith("Contains allergen") else "DIET_CONFLICT"
        raise CommerceError(code, f"{dish.name} ({dish.id}) rejected: {reason}.", status_code=409)

    existing_items = list(db.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all())
    if cart.restaurant_id and cart.restaurant_id != rest.id and existing_items:
        if not replace_cart:
            raise CommerceError(
                "DIFFERENT_RESTAURANT",
                f"Cart already contains items from {cart.restaurant_id}. "
                "Set replace_cart=true to switch restaurants.",
                status_code=409,
            )
        db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
        cart.restaurant_id = rest.id
    elif cart.restaurant_id is None or not existing_items:
        cart.restaurant_id = rest.id

    existing_line = db.scalar(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.dish_id == dish.id,
            CartItem.added_by_user_id == adder.id,
        )
    )
    if existing_line is None:
        db.add(
            CartItem(
                cart_id=cart.id,
                dish_id=dish.id,
                quantity=quantity,
                added_by_user_id=adder.id,
            )
        )
    else:
        new_qty = existing_line.quantity + quantity
        if new_qty > MAX_ITEM_QTY:
            raise CommerceError(
                "INVALID_QUANTITY",
                f"Maximum quantity per dish line is {MAX_ITEM_QTY} (requested total {new_qty}).",
            )
        existing_line.quantity = new_qty

    cart.version += 1
    invalidated = _supersede_active_previews(db, cart.id)
    db.commit()
    db.refresh(cart)
    return _build_cart_out(db, owner, cart, invalidated_preview=invalidated)


def add_to_cart(
    db: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int = 1,
    replace_cart: bool = False,
    avoid_allergens: list[str] | None = None,
    diet: str | None = None,
    now: datetime | None = None,
) -> CartOut:
    """Add a dish to the authenticated user's own cart (locks cart row on Postgres)."""
    cart = _get_or_create_cart(db, user.id, lock=True)
    return _add_item_to_cart(
        db,
        user,
        user,
        cart,
        dish_id=dish_id,
        quantity=quantity,
        replace_cart=replace_cart,
        avoid_allergens=avoid_allergens,
        diet=diet,
        now=now,
    )


def update_cart_item(db: Session, user: User, *, dish_id: str, quantity: int) -> CartOut:
    """Set the exact quantity of a dish in ``user``'s cart (``0`` removes the line).

    State changes:
        Updates or deletes the ``CartItem`` row, clears ``cart.restaurant_id``
        when the cart becomes empty, bumps ``cart.version``, and supersedes any
        active ``OrderPreview``. Raises 404 if the dish is not in the cart.
    """
    if not (0 <= quantity <= MAX_ITEM_QTY):
        raise CommerceError("INVALID_QUANTITY", f"Quantity must be between 0 and {MAX_ITEM_QTY}.")

    cart = _get_or_create_cart(db, user.id, lock=True)
    target_dish_id = dish_id.strip().upper()

    line = db.scalar(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.dish_id == target_dish_id,
            CartItem.added_by_user_id == user.id,
        )
    )
    if line is None:
        # Also allow cart owner to adjust/remove any matching dish line if uniquely present
        matches = list(
            db.scalars(
                select(CartItem).where(
                    CartItem.cart_id == cart.id,
                    CartItem.dish_id == target_dish_id,
                )
            ).all()
        )
        if len(matches) == 1:
            line = matches[0]
        else:
            raise CommerceError(
                "CART_ITEM_NOT_FOUND",
                f"Dish {target_dish_id} is not in your cart.",
                status_code=404,
            )

    if quantity == 0:
        db.delete(line)
        db.flush()
    else:
        line.quantity = quantity
        db.flush()

    remaining = db.scalar(
        select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart.id)
    ) or 0
    if remaining == 0:
        cart.restaurant_id = None

    cart.version += 1
    invalidated = _supersede_active_previews(db, cart.id)
    db.commit()
    db.refresh(cart)
    return _build_cart_out(db, user, cart, invalidated_preview=invalidated)


def clear_cart(db: Session, user: User) -> CartOut:
    """Delete all items from ``user``'s cart, reset restaurant, and invalidate previews."""
    cart = _get_or_create_cart(db, user.id, lock=True)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.version += 1
    invalidated = _supersede_active_previews(db, cart.id)
    db.commit()
    db.refresh(cart)
    return _build_cart_out(db, user, cart, invalidated_preview=invalidated)


def share_cart(db: Session, user: User) -> Cart:
    """Generate (once) and persist a shareable uppercase group code on ``user``'s cart."""
    cart = _get_or_create_cart(db, user.id, lock=True)
    if not cart.share_code:
        cart.share_code = secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:10].upper()
        db.commit()
        db.refresh(cart)
    return cart


def _get_group_cart_and_owner(db: Session, share_code: str, *, lock: bool = False) -> tuple[Cart, User]:
    """Look up a shared cart and its owner by case-insensitive ``share_code`` (404 if missing)."""
    stmt = select(Cart).where(Cart.share_code == share_code.strip().upper())
    if lock and db.bind is not None and db.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    cart = db.scalar(stmt)
    if cart is None:
        raise CommerceError("GROUP_CART_NOT_FOUND", "Group cart not found.", status_code=404)
    owner = db.get(User, cart.user_id)
    if owner is None:
        raise CommerceError("GROUP_CART_NOT_FOUND", "Group cart owner not found.", status_code=404)
    return cart, owner


def _build_group_cart_out(
    cart: Cart, owner: User, viewer: User, built: CartOut, share_code: str
) -> GroupCartOut:
    """Wrap a ``CartOut`` with per-participant subtotals and ``is_owner`` for ``viewer``.

    Sorts the cart owner's subtotal first so the UI highlights who can place the
    final group order. Pure transformation (no DB writes).
    """
    by_user: dict[str, GroupParticipantSubtotal] = {}
    for item in built.items:
        existing = by_user.get(item.added_by_user_id)
        if existing is None:
            by_user[item.added_by_user_id] = GroupParticipantSubtotal(
                user_id=item.added_by_user_id,
                user_name=item.added_by_name,
                item_count=item.quantity,
                subtotal=item.line_total,
            )
        else:
            existing.item_count += item.quantity
            existing.subtotal += item.line_total
    subtotals = sorted(by_user.values(), key=lambda s: (s.user_id != owner.id, s.user_name.lower()))
    return GroupCartOut(
        share_code=cart.share_code or share_code.upper(),
        owner_name=owner.name,
        is_owner=(viewer.id == owner.id),
        restaurant_id=built.restaurant_id,
        restaurant_name=built.restaurant_name,
        restaurant_is_open=built.restaurant_is_open,
        version=built.version,
        items=built.items,
        subtotals_by_user=subtotals,
        total=built.total,
        item_count=built.item_count,
    )


def get_group_cart(db: Session, viewer: User, share_code: str) -> GroupCartOut:
    """Load a shared group cart for an authenticated participant or owner."""
    cart, owner = _get_group_cart_and_owner(db, share_code)
    built = _build_cart_out(db, owner, cart)
    return _build_group_cart_out(cart, owner, viewer, built, share_code)


def add_group_cart_item(
    db: Session,
    friend: User,
    share_code: str,
    *,
    dish_id: str,
    quantity: int = 1,
    avoid_allergens: list[str] | None = None,
    diet: str | None = None,
    now: datetime | None = None,
) -> GroupCartOut:
    """Add a participant's item to a shared group cart without overwriting others.

    Enforces ``friend``'s own dietary/allergen guardrails and passes
    ``replace_cart=False`` so a guest can never wipe the group's restaurant.
    """
    cart, owner = _get_group_cart_and_owner(db, share_code, lock=True)
    built = _add_item_to_cart(
        db,
        owner,
        friend,
        cart,
        dish_id=dish_id,
        quantity=quantity,
        replace_cart=False,
        avoid_allergens=avoid_allergens,
        diet=diet,
        now=now,
    )
    return _build_group_cart_out(cart, owner, friend, built, share_code)


def update_group_cart_item(
    db: Session,
    participant: User,
    share_code: str,
    *,
    dish_id: str,
    quantity: int,
) -> GroupCartOut:
    """Update or remove only ``participant``'s own line inside a shared group cart.

    Raises HTTP 403 ``FORBIDDEN`` if the dish exists in the group cart but
    belongs to another participant—preserving per-user item ownership. Bumps
    ``cart.version`` and supersedes active previews on change.
    """
    if not (0 <= quantity <= MAX_ITEM_QTY):
        raise CommerceError("INVALID_QUANTITY", f"Quantity must be between 0 and {MAX_ITEM_QTY}.")

    cart, owner = _get_group_cart_and_owner(db, share_code, lock=True)
    target_dish_id = dish_id.strip().upper()

    line = db.scalar(
        select(CartItem).where(
            CartItem.cart_id == cart.id,
            CartItem.dish_id == target_dish_id,
            CartItem.added_by_user_id == participant.id,
        )
    )
    if line is None:
        other_line = db.scalar(
            select(CartItem).where(
                CartItem.cart_id == cart.id,
                CartItem.dish_id == target_dish_id,
            )
        )
        if other_line is not None:
            raise CommerceError(
                "FORBIDDEN",
                "You can only modify or remove your own items in a group cart.",
                status_code=403,
            )
        raise CommerceError(
            "CART_ITEM_NOT_FOUND",
            f"Dish {target_dish_id} is not in your items for this group cart.",
            status_code=404,
        )

    if quantity == 0:
        db.delete(line)
        db.flush()
    else:
        line.quantity = quantity
        db.flush()

    remaining = db.scalar(
        select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart.id)
    ) or 0
    if remaining == 0:
        cart.restaurant_id = None

    cart.version += 1
    _supersede_active_previews(db, cart.id)
    db.commit()
    db.refresh(cart)
    built = _build_cart_out(db, owner, cart)
    return _build_group_cart_out(cart, owner, participant, built, share_code)


# ---------- Preview & Place Order (PLAN.md §7) ----------


def _validate_cart_lines(
    db: Session,
    owner: User,
    cart: Cart,
    *,
    effective_diet: str,
    effective_allergens: list[str],
    now: datetime | None = None,
) -> tuple[Restaurant, list[PreviewItemOut], int, int]:
    """Re-validate every item in ``cart`` before issuing a preview or placing an order.

    Checks performed on each line:
        1. Cart is non-empty and restaurant is still open.
        2. Dish satisfies the preview/request effective restrictions.
        3. Dish also satisfies the *adder's current* profile (catches edits made
           after an item was added to a personal or group cart).

    Returns ``(restaurant, preview_items, total_inr, eta_minutes)``.
    """
    items_rows = list(
        db.scalars(
            select(CartItem).where(CartItem.cart_id == cart.id).order_by(CartItem.dish_id)
        ).all()
    )
    if not items_rows or not cart.restaurant_id:
        raise CommerceError("CART_EMPTY", "Your cart is empty. Add dishes before ordering.", status_code=400)

    rest = db.get(Restaurant, cart.restaurant_id)
    if rest is None:
        raise CommerceError("RESTAURANT_NOT_FOUND", "Cart restaurant no longer exists.", status_code=404)

    check_restaurant_accepting_orders(rest, now)

    dish_ids = [ci.dish_id for ci in items_rows]
    adder_ids = {ci.added_by_user_id for ci in items_rows}
    dishes = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()}
    adders = {u.id: u for u in db.scalars(select(User).where(User.id.in_(adder_ids))).all()}

    preview_items: list[PreviewItemOut] = []
    total = 0
    max_prep = 0

    for ci in items_rows:
        dish = dishes.get(ci.dish_id)
        if dish is None:
            raise CommerceError("DISH_NOT_FOUND", f"Dish {ci.dish_id} no longer exists.", status_code=404)
        adder = adders.get(ci.added_by_user_id, owner)

        # 1) Check against stored/effective request restrictions
        safe_req, reason_req = check_dish_safety(
            dish.veg_type, dish.jain_friendly, dish.allergens, effective_diet, effective_allergens
        )
        if not safe_req:
            code = "ALLERGEN_CONFLICT" if reason_req and reason_req.startswith("Contains allergen") else "DIET_CONFLICT"
            raise CommerceError(
                code,
                f"{dish.name} ({dish.id}) violates active restrictions: {reason_req}.",
                status_code=409,
            )

        # 2) Check against the adder's *current* profile (in case edited after adding)
        safe_adder, reason_adder = check_dish_safety(
            dish.veg_type, dish.jain_friendly, dish.allergens, adder.diet, adder.allergens
        )
        if not safe_adder:
            code = "ALLERGEN_CONFLICT" if reason_adder and reason_adder.startswith("Contains allergen") else "DIET_CONFLICT"
            raise CommerceError(
                code,
                f"{dish.name} ({dish.id}) conflicts with {adder.name}'s current profile: {reason_adder}.",
                status_code=409,
            )

        line_total = dish.price * ci.quantity
        total += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        preview_items.append(
            PreviewItemOut(
                dish_id=dish.id,
                name=dish.name,
                unit_price=dish.price,
                quantity=ci.quantity,
                line_total=line_total,
                added_by_user_id=ci.added_by_user_id,
                added_by_name=adder.name,
                veg_type=dish.veg_type,  # type: ignore[arg-type]
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
            )
        )

    trav = travel_minutes(owner.lat, owner.lng, rest.lat, rest.lng)
    return rest, preview_items, total, max_prep + trav


def preview_order(
    db: Session,
    user: User,
    *,
    max_total: int | None = None,
    avoid_allergens: list[str] | None = None,
    diet: str | None = None,
    now: datetime | None = None,
) -> OrderPreviewOut:
    """Validate ``user``'s cart and mint a single-use ``cnf_...`` confirmation ID.

    Why this step exists:
        Separates review from execution. The returned ``confirmation_id`` is
        stored in ``order_previews`` (10-minute TTL, bound to ``cart_version``,
        total, and restrictions) so ``place_order`` can verify that nothing
        changed between preview and confirmation.

    State changes:
        Supersedes any previous active preview for the cart, inserts a new
        ``OrderPreview(status="active")`` row, and commits.
    """
    if max_total is not None and max_total <= 0:
        raise CommerceError("INVALID_FILTER", "max_total must be a positive integer.")

    ref_now = as_utc(now) or utcnow()
    cart = _get_or_create_cart(db, user.id, lock=True)

    eff_diet, eff_allergens = merge_restrictions(
        user.diet, user.allergens, diet, avoid_allergens
    )

    rest, items, total, eta = _validate_cart_lines(
        db,
        user,
        cart,
        effective_diet=eff_diet,
        effective_allergens=eff_allergens,
        now=ref_now,
    )

    ok_max, max_reason = check_max_total(total, max_total)
    if not ok_max:
        raise CommerceError("OVER_MAX_TOTAL", max_reason or "Cart exceeds max_total.", status_code=409)

    needs_confirm, threshold, reasons = check_amount_confirmation(total, user.default_budget)

    # Latest-only: supersede any previous active preview for this cart
    _supersede_active_previews(db, cart.id)

    confirmation_id = f"cnf_{secrets.token_urlsafe(24)}"
    expires_at = ref_now + CONFIRMATION_TTL
    preview_row = OrderPreview(
        id=confirmation_id,
        user_id=user.id,
        cart_id=cart.id,
        cart_version=cart.version,
        total=total,
        needs_amount_confirmation=needs_confirm,
        amount_challenged_at=None,
        status="active",
        expires_at=expires_at,
        max_total=max_total,
        diet=eff_diet,
        avoid_allergens=eff_allergens,
        created_at=ref_now,
    )
    db.add(preview_row)
    db.commit()

    next_step = (
        f"Show this preview to the user. Because total ₹{total:,} requires extra confirmation, "
        f"call place_order(confirmation_id='{confirmation_id}') once they say yes, then ask again "
        f"and pass confirmed_total={total} on their second explicit yes."
        if needs_confirm
        else f"Show this preview to the user and get explicit confirmation before calling "
        f"place_order(confirmation_id='{confirmation_id}')."
    )

    return OrderPreviewOut(
        confirmation_id=confirmation_id,
        cart_id=cart.id,
        cart_version=cart.version,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        items=items,
        total=total,
        eta_minutes=eta,
        address=user.address or f"{user.city} centroid",
        needs_amount_confirmation=needs_confirm,
        amount_challenge_threshold=threshold,
        effective_diet=eff_diet,  # type: ignore[arg-type]
        effective_avoid_allergens=eff_allergens,
        max_total=max_total,
        expires_at=expires_at,
        reasons=reasons,
        next_step=next_step,
    )


def _build_timeline(placed_at: datetime, max_prep: int, travel_mins: int) -> dict[str, str]:
    """Precompute UTC ISO timestamps for all 5 simulated order lifecycle stages.

    Storing the schedule on the order lets status advance lazily on reads
    without running a background cron job or queue worker.
    """
    scale = _sim_scale()
    t_placed = as_utc(placed_at) or utcnow()
    t_accepted = t_placed + timedelta(seconds=15)
    t_preparing = t_placed + timedelta(seconds=45)
    t_out = t_preparing + timedelta(seconds=max(1.0, max_prep * 60.0 * scale))
    t_delivered = t_out + timedelta(seconds=max(1.0, travel_mins * 60.0 * scale))
    return {
        "PLACED": t_placed.isoformat(),
        "ACCEPTED": t_accepted.isoformat(),
        "PREPARING": t_preparing.isoformat(),
        "OUT_FOR_DELIVERY": t_out.isoformat(),
        "DELIVERED": t_delivered.isoformat(),
    }


def _compute_order_status(order: Order, now: datetime) -> tuple[str, int]:
    """Derive current order status and remaining ETA minutes from ``order.timeline``.

    Cancelled orders always stay ``CANCELLED`` with ``0`` remaining ETA.
    Otherwise walks ``STATUS_ORDER`` and selects the latest stage whose
    scheduled timestamp has passed at ``now``. Pure function (no DB writes).
    """
    if order.status == "CANCELLED":
        return "CANCELLED", 0
    ref = as_utc(now) or utcnow()
    timeline = order.timeline or {}
    current_status = "PLACED"
    for stage in STATUS_ORDER:
        raw_ts = timeline.get(stage)
        if not raw_ts:
            continue
        ts = as_utc(datetime.fromisoformat(raw_ts))
        if ts is not None and ref >= ts:
            current_status = stage

    if current_status == "DELIVERED":
        return current_status, 0
    delivered_raw = timeline.get("DELIVERED")
    if delivered_raw:
        delivered_ts = as_utc(datetime.fromisoformat(delivered_raw))
        if delivered_ts is not None:
            rem_sec = max(0.0, (delivered_ts - ref).total_seconds())
            return current_status, math.ceil(rem_sec / 60.0)
    return current_status, order.eta_minutes


def _to_order_out(db: Session, order: Order, now: datetime | None = None) -> OrderOut:
    """Serialize an ``Order``, persisting any lazy status advancement first.

    If the simulated timeline has moved past ``order.status``, updates and
    commits the new status in ``orders`` so DB queries match API responses.
    """
    ref = as_utc(now) or utcnow()
    status, rem_eta = _compute_order_status(order, ref)
    if status != order.status:
        order.status = status
        db.commit()
        db.refresh(order)

    rest = db.get(Restaurant, order.restaurant_id)
    items = [PreviewItemOut.model_validate(item) for item in (order.items or [])]
    return OrderOut(
        id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=rest.name if rest else order.restaurant_id,
        confirmation_id=order.confirmation_id,
        items=items,
        total=order.total,
        eta_minutes=order.eta_minutes,
        remaining_eta_minutes=rem_eta,
        address=order.address,
        status=order.status,  # type: ignore[arg-type]
        timeline=dict(order.timeline or {}),
        placed_at=as_utc(order.placed_at) or ref,
        cancelled_at=as_utc(order.cancelled_at),
        can_cancel=order.status in ACTIVE_CANCELABLE_STATUSES,
    )


def place_order(
    db: Session,
    user: User,
    *,
    confirmation_id: str,
    confirmed_total: int | None = None,
    now: datetime | None = None,
) -> OrderOut:
    """Convert a validated ``OrderPreview`` into a persisted ``Order``.

    Serializes execution with an in-process lock on SQLite (which lacks row-level
    ``FOR UPDATE``) so two concurrent replays of the same ``confirmation_id``
    cannot both succeed or hit a SQLite upgrade deadlock. Postgres relies on
    ``FOR UPDATE`` + the atomic conditional ``UPDATE`` inside ``_place_order_impl``.
    """
    is_sqlite = db.bind is not None and db.bind.dialect.name == "sqlite"
    if is_sqlite:
        with _SQLITE_PLACE_LOCK:
            return _place_order_impl(
                db, user, confirmation_id=confirmation_id, confirmed_total=confirmed_total, now=now
            )
    return _place_order_impl(
        db, user, confirmation_id=confirmation_id, confirmed_total=confirmed_total, now=now
    )


def _place_order_impl(
    db: Session,
    user: User,
    *,
    confirmation_id: str,
    confirmed_total: int | None = None,
    now: datetime | None = None,
) -> OrderOut:
    """Core transactional implementation of order placement.

    Before execution:
        User has an active ``OrderPreview`` (status=``"active"``) matching their
        non-empty ``Cart`` at ``cart.version``.

    State transitions:
        - Step 4 (high-value / over-budget orders only): records
          ``amount_challenged_at`` in a *separate commit* and raises HTTP 409
          ``AMOUNT_CONFIRMATION_REQUIRED`` so the user must confirm a second time.
        - Step 5: atomically flips ``order_previews.status`` from ``"active"``
          to ``"used"`` (prevents double-spend/replay attacks).
        - Step 6: inserts ``Order(status="PLACED")`` with a frozen item snapshot
          and timeline, deletes all ``CartItem`` rows, clears
          ``cart.restaurant_id``, and increments ``cart.version`` in one commit.

    Returns:
        Serialized ``OrderOut`` for the newly created order.
    """
    ref_now = as_utc(now) or utcnow()

    # Step 1: Lock the user's cart and load the user-scoped preview
    cart = _get_or_create_cart(db, user.id, lock=True)
    preview = db.scalar(
        select(OrderPreview).where(
            OrderPreview.id == confirmation_id,
            OrderPreview.user_id == user.id,
        )
    )
    if preview is None:
        raise CommerceError(
            "CONFIRMATION_INVALID",
            "Confirmation ID is invalid or does not belong to you.",
            status_code=404,
        )
    if preview.status == "used":
        raise CommerceError(
            "CONFIRMATION_USED",
            "This confirmation ID has already been used.",
            status_code=409,
        )
    if preview.status == "superseded":
        raise CommerceError(
            "CONFIRMATION_SUPERSEDED",
            "This preview was superseded by a newer preview or cart change. Call preview_order again.",
            status_code=409,
        )
    expires_at = as_utc(preview.expires_at)
    if expires_at is None or ref_now >= expires_at:
        raise CommerceError(
            "CONFIRMATION_EXPIRED",
            "This confirmation ID has expired. Call preview_order again.",
            status_code=409,
        )

    # Step 2: Cart identity & version check
    if preview.cart_id != cart.id or preview.cart_version != cart.version:
        raise CommerceError(
            "CART_CHANGED",
            "Your cart changed since the preview was created. Call preview_order again.",
            status_code=409,
        )

    # Step 3: Revalidate every line against stored preview restrictions + adder's current profile + open state
    rest, items, recomputed_total, eta = _validate_cart_lines(
        db,
        user,
        cart,
        effective_diet=preview.diet,
        effective_allergens=list(preview.avoid_allergens or []),
        now=ref_now,
    )
    if recomputed_total != preview.total:
        raise CommerceError(
            "CART_CHANGED",
            "Item prices or totals changed since the preview. Call preview_order again.",
            status_code=409,
        )
    ok_max, max_reason = check_max_total(recomputed_total, preview.max_total)
    if not ok_max:
        raise CommerceError("OVER_MAX_TOTAL", max_reason or "Total exceeds preview max_total.", status_code=409)

    # Step 4: Two-step amount challenge (MUST commit separately before raising so challenge persists!)
    if preview.needs_amount_confirmation and preview.amount_challenged_at is None:
        challenge_res = db.execute(
            update(OrderPreview)
            .where(
                OrderPreview.id == preview.id,
                OrderPreview.user_id == user.id,
                OrderPreview.status == "active",
            )
            .values(amount_challenged_at=ref_now)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        if (challenge_res.rowcount or 0) != 1:
            raise CommerceError(
                "CONFIRMATION_INVALID",
                "Could not record amount confirmation challenge. Call preview_order again.",
                status_code=409,
            )
        raise CommerceError(
            "AMOUNT_CONFIRMATION_REQUIRED",
            f"₹{preview.total:,} requires a second explicit confirmation. "
            f"Ask the user to confirm ₹{preview.total:,} and call place_order again with "
            f"confirmed_total={preview.total}.",
            status_code=409,
        )

    if preview.needs_amount_confirmation and preview.amount_challenged_at is not None:
        if confirmed_total is None or confirmed_total != preview.total:
            raise CommerceError(
                "AMOUNT_CONFIRMATION_REQUIRED",
                f"Expected confirmed_total={preview.total} to complete this high-value order.",
                status_code=409,
            )

    # Step 5: Atomic single-use claim in the same transaction as order creation
    claim_res = db.execute(
        update(OrderPreview)
        .where(
            OrderPreview.id == preview.id,
            OrderPreview.user_id == user.id,
            OrderPreview.status == "active",
            OrderPreview.expires_at > ref_now,
        )
        .values(status="used")
        .execution_options(synchronize_session=False)
    )
    if (claim_res.rowcount or 0) != 1:
        db.rollback()
        raise CommerceError(
            "CONFIRMATION_USED",
            "Confirmation ID is no longer active or was already claimed.",
            status_code=409,
        )
    db.expire(preview)

    # Step 6: Insert order and clear cart atomically
    trav = travel_minutes(user.lat, user.lng, rest.lat, rest.lng)
    max_prep = max(eta - trav, 1)
    timeline = _build_timeline(ref_now, max_prep, trav)

    order = Order(
        user_id=user.id,
        restaurant_id=rest.id,
        confirmation_id=preview.id,
        items=[item.model_dump() for item in items],
        total=recomputed_total,
        eta_minutes=eta,
        address=user.address or f"{user.city} centroid",
        status="PLACED",
        timeline=timeline,
        placed_at=ref_now,
    )
    db.add(order)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.version += 1

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        logger.warning("Concurrent place_order prevented for %s: %s", preview.id, exc)
        raise CommerceError(
            "CONFIRMATION_USED",
            "This confirmation ID was already used by a concurrent request.",
            status_code=409,
        ) from exc

    db.refresh(order)
    logger.info("Order placed: id=%s user=%s rest=%s total=%d", order.id, user.id, rest.id, order.total)
    return _to_order_out(db, order, now=ref_now)


# ---------- Orders, Tracking, Cancel, Usuals ----------


def list_orders(db: Session, user: User, now: datetime | None = None) -> list[OrderOut]:
    """List all orders owned by ``user`` (newest first), advancing simulated status."""
    orders = list(
        db.scalars(
            select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc())
        ).all()
    )
    return [_to_order_out(db, o, now=now) for o in orders]


def get_order(
    db: Session, user: User, order_id: str | None = None, now: datetime | None = None
) -> OrderOut:
    """Fetch one order owned by ``user`` (or their latest order when ``order_id`` is omitted).

    Always scopes the query by ``Order.user_id == user.id`` so foreign order
    IDs return 404 ``ORDER_NOT_FOUND`` without leaking existence.
    """
    if order_id:
        order = db.scalar(
            select(Order).where(Order.id == order_id, Order.user_id == user.id)
        )
    else:
        order = db.scalar(
            select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc())
        )
    if order is None:
        raise CommerceError("ORDER_NOT_FOUND", "Order not found.", status_code=404)
    return _to_order_out(db, order, now=now)


def cancel_order(
    db: Session, user: User, order_id: str, now: datetime | None = None
) -> OrderOut:
    """Cancel a user-owned order if it is still in ``PLACED`` or ``ACCEPTED``.

    Recomputes the live simulated status first so an order that has already
    entered ``PREPARING`` cannot be cancelled via a stale stored status.
    State change: sets ``status="CANCELLED"`` and ``cancelled_at=ref``, then commits.
    """
    ref = as_utc(now) or utcnow()
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user.id))
    if order is None:
        raise CommerceError("ORDER_NOT_FOUND", "Order not found.", status_code=404)

    current_status, _ = _compute_order_status(order, ref)
    order.status = current_status
    if current_status == "CANCELLED":
        return _to_order_out(db, order, now=ref)
    if current_status not in ACTIVE_CANCELABLE_STATUSES:
        db.commit()
        raise CommerceError(
            "CANNOT_CANCEL",
            f"Order cannot be cancelled once it is {current_status}. "
            "Cancellation is allowed only in PLACED or ACCEPTED.",
            status_code=409,
        )

    order.status = "CANCELLED"
    order.cancelled_at = ref
    db.commit()
    db.refresh(order)
    logger.info("Order cancelled: id=%s user=%s", order.id, user.id)
    return _to_order_out(db, order, now=ref)


def compute_usuals(db: Session, user: User) -> UsualsOut:
    """Compute up to 3 personalized reorder suggestions from ``user``'s past orders.

    Why re-filtering matters:
        If a user later adds a new allergen or tightens their diet, dishes from
        older orders are checked against their *current* guardrails so unsafe
        items are never suggested. Also surfaces live ``is_open`` status so the
        UI disables closed restaurants honestly. Read-only.
    """
    orders = list(
        db.scalars(
            select(Order).where(Order.user_id == user.id, Order.status != "CANCELLED")
        ).all()
    )
    if not orders:
        return UsualsOut()

    rest_counts: Counter[str] = Counter()
    dish_orders: Counter[str] = Counter()
    dish_qty: Counter[str] = Counter()

    for order in orders:
        rest_counts[order.restaurant_id] += 1
        seen_in_order: set[str] = set()
        for item in order.items or []:
            did = str(item.get("dish_id", ""))
            qty = int(item.get("quantity", 1))
            if not did:
                continue
            dish_qty[did] += qty
            if did not in seen_in_order:
                dish_orders[did] += 1
                seen_in_order.add(did)

    top_rest_id: str | None = None
    top_rest_name: str | None = None
    if rest_counts:
        cand_id, _ = rest_counts.most_common(1)[0]
        rest = db.get(Restaurant, cand_id)
        if rest is not None:
            top_rest_id = rest.id
            top_rest_name = rest.name

    top_dishes: list[UsualDishOut] = []
    if dish_orders:
        dish_ids = list(dish_orders.keys())
        dish_map = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()}
        rest_ids = {d.restaurant_id for d in dish_map.values()}
        rest_map = {
            r.id: r for r in db.scalars(select(Restaurant).where(Restaurant.id.in_(rest_ids))).all()
        }

        ranked = sorted(
            dish_orders.keys(),
            key=lambda did: (-dish_orders[did], -dish_qty[did], did),
        )
        for did in ranked:
            dish = dish_map.get(did)
            if dish is None:
                continue
            # Re-filter by the user's CURRENT guardrails
            safe, _ = check_dish_safety(
                dish.veg_type, dish.jain_friendly, dish.allergens, user.diet, user.allergens
            )
            if not safe:
                continue
            rest = rest_map.get(dish.restaurant_id)
            if rest is None:
                continue
            top_dishes.append(
                UsualDishOut(
                    dish_id=dish.id,
                    name=dish.name,
                    restaurant_id=dish.restaurant_id,
                    restaurant_name=rest.name,
                    order_count=dish_orders[did],
                    total_quantity=dish_qty[did],
                    price=dish.price,
                    veg_type=dish.veg_type,  # type: ignore[arg-type]
                    jain_friendly=dish.jain_friendly,
                    spice_level=dish.spice_level,
                    allergens=list(dish.allergens or []),
                    is_open=bool(rest.is_open),
                )
            )
            if len(top_dishes) >= 3:
                break

    return UsualsOut(
        top_restaurant_id=top_rest_id,
        top_restaurant_name=top_rest_name,
        top_dishes=top_dishes,
    )
