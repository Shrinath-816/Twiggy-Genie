"""FastAPI entrypoint serving REST APIs, SSE chat/order streams, CORS, and the mounted /mcp server.
Handles startup database initialization, idempotent dataset seeding, and MCP session manager lifespan.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend import agent, commerce
from backend.commerce import CommerceError
from backend.database import SessionLocal, as_utc, engine, get_db, init_db, utcnow
from backend.guardrails import normalize_allergens
from backend.mcp_server import mcp, mcp_app
from backend.models import ApiToken, ChatSession, User
from backend.schemas import (
    AddCartItemRequest,
    AuthResponse,
    CartOut,
    ChatRequest,
    ChatSessionOut,
    CreateTokenRequest,
    CreateTokenResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    GroupCartOut,
    LoginRequest,
    MenuOut,
    MetaResponse,
    OrderOut,
    OrderPreviewOut,
    PlaceOrderRequest,
    PreviewOrderRequest,
    SearchResult,
    ShareCartResponse,
    SignupRequest,
    TokenInfo,
    UpdateCartItemRequest,
    UpdateProfileRequest,
    UserProfile,
)
from backend.security import (
    auth_rate_limiter,
    client_ip,
    eval_token_rate_limiter,
    extract_bearer,
    get_current_auth,
    get_current_user,
    hash_password,
    issue_token,
    verify_password,
)
from backend.seed import seed_database

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("twiggy.main")


def _allowed_origins() -> list[str]:
    """Build the exact CORS origin list (no wildcard) from ``FRONTEND_ORIGIN`` + local dev."""
    origins: list[str] = []
    frontend_origin = os.environ.get("FRONTEND_ORIGIN", "").strip().rstrip("/")
    if frontend_origin:
        origins.append(frontend_origin)
    for local_origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
        if local_origin not in origins:
            origins.append(local_origin)
    return origins


def _user_profile(db: Session, user: User, *, include_usuals: bool = False) -> UserProfile:
    """Serialize a ``User`` ORM row to ``UserProfile``, optionally attaching guardrail-safe usuals."""
    usuals = commerce.compute_usuals(db, user) if include_usuals else None
    return UserProfile(
        id=user.id,
        email=user.email,
        name=user.name,
        address=user.address,
        city=user.city,
        lat=user.lat,
        lng=user.lng,
        diet=user.diet,  # type: ignore[arg-type]
        allergens=list(user.allergens or []),
        default_budget=user.default_budget,
        is_eval=user.is_eval,
        created_at=as_utc(user.created_at) or utcnow(),
        usuals=usuals,
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Run startup/shutdown tasks: schema init, idempotent seed, and MCP session manager."""
    init_db()
    with SessionLocal() as db:
        seed_database(db, only_if_empty=True)
    async with mcp.session_manager.run():
        logger.info("Twiggy Genie backend + MCP server started")
        yield
    logger.info("Twiggy Genie backend shutting down")


app = FastAPI(title="Twiggy Genie API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(CommerceError)
async def commerce_error_handler(_request: Request, exc: CommerceError) -> JSONResponse:
    """Convert domain ``CommerceError`` exceptions into uniform ``{code, message}`` JSON."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


# ---------- Health (no DB access by default to preserve Neon CU-hours) ----------


@app.get("/api/health")
def health(deep: int = Query(default=0)) -> dict[str, object]:
    """Liveness probe (skips DB by default so Render keep-warm preserves Neon CU-hours).

    Pass ``?deep=1`` to also run ``SELECT 1`` against the database.
    """
    payload: dict[str, object] = {"status": "ok"}
    if deep == 1:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        payload["db"] = "ok"
    return payload


# ---------- Auth ----------


@app.post("/api/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(body: SignupRequest, request: Request, db: Session = Depends(get_db)) -> AuthResponse:
    """Register a new user account, hash password with Argon2, and issue a 14-day session token.

    State changes: inserts a ``users`` row and an ``api_tokens(kind="session")`` row.
    """
    auth_rate_limiter.check(f"signup:{client_ip(request)}")
    existing = db.scalar(select(User).where(User.email == body.email))
    if existing is not None:
        raise CommerceError("EMAIL_EXISTS", "An account with this email already exists.", status_code=409)

    city, lat, lng = commerce.resolve_city_coords(db, body.city, body.lat, body.lng)
    user = User(
        email=body.email,
        password_hash=hash_password(body.password),
        name=body.name.strip(),
        address=body.address.strip(),
        city=city,
        lat=lat,
        lng=lng,
        diet=body.diet,
        allergens=normalize_allergens(body.allergens),
        default_budget=body.default_budget,
        is_eval=False,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise CommerceError("EMAIL_EXISTS", "An account with this email already exists.", status_code=409) from exc
    db.refresh(user)

    raw_token, token_row = issue_token(db, user.id, kind="session", name="web-session")
    return AuthResponse(
        token=raw_token,
        expires_at=as_utc(token_row.expires_at) or utcnow(),
        user=_user_profile(db, user, include_usuals=True),
    )


@app.post("/api/auth/login", response_model=AuthResponse)
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)) -> AuthResponse:
    """Verify email/password (Argon2) and issue a fresh 14-day session token.

    Uses the same 401 message for unknown emails and wrong passwords to avoid
    email-enumeration leaks.
    """
    auth_rate_limiter.check(f"login:{client_ip(request)}")
    user = db.scalar(select(User).where(User.email == body.email))
    if user is None or not verify_password(user.password_hash, body.password):
        raise CommerceError("INVALID_CREDENTIALS", "Invalid email or password.", status_code=401)

    raw_token, token_row = issue_token(db, user.id, kind="session", name="web-session")
    return AuthResponse(
        token=raw_token,
        expires_at=as_utc(token_row.expires_at) or utcnow(),
        user=_user_profile(db, user, include_usuals=True),
    )


@app.post("/api/auth/logout")
def logout(
    auth: tuple[User, ApiToken] = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    """Delete only the current bearer token row from ``api_tokens`` (other sessions stay valid)."""
    _, token_row = auth
    db.delete(token_row)
    db.commit()
    return {"ok": True}


# ---------- Profile & Tokens ----------


@app.get("/api/me", response_model=UserProfile)
def get_me(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> UserProfile:
    return _user_profile(db, user, include_usuals=True)


@app.put("/api/me", response_model=UserProfile)
def update_me(
    body: UpdateProfileRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    """Update editable profile fields for the authenticated user and persist to ``users``.

    Normalizes allergens and resolves city centroid coordinates when ``city``
    changes without explicit ``lat``/``lng``.
    """
    if body.name is not None:
        user.name = body.name.strip()
    if body.address is not None:
        user.address = body.address.strip()
    if body.city is not None:
        city, lat, lng = commerce.resolve_city_coords(db, body.city, body.lat, body.lng)
        user.city = city
        user.lat = lat
        user.lng = lng
    else:
        if body.lat is not None:
            user.lat = body.lat
        if body.lng is not None:
            user.lng = body.lng
    if body.diet is not None:
        user.diet = body.diet
    if body.allergens is not None:
        user.allergens = normalize_allergens(body.allergens)
    if body.clear_default_budget:
        user.default_budget = None
    elif body.default_budget is not None:
        user.default_budget = body.default_budget

    db.commit()
    db.refresh(user)
    return _user_profile(db, user, include_usuals=True)


def _token_status(token_row: ApiToken) -> str:
    """Derive human-readable MCP token state: ``revoked``, ``expired``, or ``active``."""
    if token_row.revoked_at is not None:
        return "revoked"
    exp = as_utc(token_row.expires_at)
    if exp is None or exp <= utcnow():
        return "expired"
    return "active"


@app.post("/api/me/tokens", response_model=CreateTokenResponse, status_code=status.HTTP_201_CREATED)
def create_mcp_token(
    body: CreateTokenRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CreateTokenResponse:
    """Mint a 90-day opaque MCP bearer token; plaintext ``token`` is returned once only."""
    raw, token_row = issue_token(db, user.id, kind="mcp", name=body.name.strip())
    return CreateTokenResponse(
        id=token_row.id,
        name=token_row.name,
        kind=token_row.kind,  # type: ignore[arg-type]
        expires_at=as_utc(token_row.expires_at) or utcnow(),
        created_at=as_utc(token_row.created_at) or utcnow(),
        revoked_at=as_utc(token_row.revoked_at),
        status="active",
        token=raw,
    )


@app.get("/api/me/tokens", response_model=list[TokenInfo])
def list_mcp_tokens(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TokenInfo]:
    rows = list(
        db.scalars(
            select(ApiToken)
            .where(ApiToken.user_id == user.id, ApiToken.kind == "mcp")
            .order_by(ApiToken.created_at.desc())
        ).all()
    )
    return [
        TokenInfo(
            id=t.id,
            name=t.name,
            kind=t.kind,  # type: ignore[arg-type]
            expires_at=as_utc(t.expires_at) or utcnow(),
            created_at=as_utc(t.created_at) or utcnow(),
            revoked_at=as_utc(t.revoked_at),
            status=_token_status(t),  # type: ignore[arg-type]
        )
        for t in rows
    ]


@app.delete("/api/me/tokens/{token_id}")
def delete_mcp_token(
    token_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    """Soft-revoke a user-owned MCP token by stamping ``revoked_at`` (row stays for audit/UI)."""
    row = db.scalar(
        select(ApiToken).where(
            ApiToken.id == token_id,
            ApiToken.user_id == user.id,
            ApiToken.kind == "mcp",
        )
    )
    if row is None:
        raise CommerceError("TOKEN_NOT_FOUND", "Token not found.", status_code=404)
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        db.commit()
    return {"ok": True}


@app.post("/api/eval/token", response_model=EvalTokenResponse, status_code=status.HTTP_201_CREATED)
def create_eval_token(
    body: EvalTokenRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    """Provision an isolated disposable user and return a 7-day Bearer token for ``/mcp`` testing.

    Rate-limited per IP (60/min). Skips Argon2 hashing by leaving
    ``password_hash=None`` so evaluation bursts stay fast on free-tier CPU.
    State changes: inserts one ``users(is_eval=True)`` row and one
    ``api_tokens(kind="eval")`` row.
    """
    eval_token_rate_limiter.check(f"eval:{client_ip(request)}")
    city, lat, lng = commerce.resolve_city_coords(db, body.city)
    clean_allergens = normalize_allergens(body.allergens)
    short_id = uuid.uuid4().hex[:12]

    # password_hash=None skips Argon2 cost on Render's 0.1 CPU free tier
    eval_user = User(
        email=f"eval-{short_id}@eval.twiggy.local",
        password_hash=None,
        name=(body.name or f"Eval User ({city})").strip(),
        address=f"{city} city centroid",
        city=city,
        lat=lat,
        lng=lng,
        diet=body.diet,
        allergens=clean_allergens,
        default_budget=body.budget,
        is_eval=True,
    )
    db.add(eval_user)
    db.commit()
    db.refresh(eval_user)

    raw_token, token_row = issue_token(db, eval_user.id, kind="eval", name="eval-token")
    return EvalTokenResponse(
        token=raw_token,
        user_id=eval_user.id,
        city=eval_user.city,
        diet=eval_user.diet,  # type: ignore[arg-type]
        allergens=clean_allergens,
        default_budget=eval_user.default_budget,
        expires_at=as_utc(token_row.expires_at) or utcnow(),
    )


# ---------- Catalogue ----------


@app.get("/api/meta", response_model=MetaResponse)
def get_meta(db: Session = Depends(get_db)) -> MetaResponse:
    return commerce.get_meta(db)


@app.get("/api/restaurants", response_model=SearchResult)
def search_restaurants(
    query: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    veg_only: bool = Query(default=False),
    max_price: int | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    spice_min: int | None = Query(default=None, ge=0, le=5),
    spice_max: int | None = Query(default=None, ge=0, le=5),
    exclude_allergens: str | None = Query(default=None, description="Comma-separated allergens"),
    open_only: bool = Query(default=True),
    city: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SearchResult:
    excl = (
        [part.strip() for part in exclude_allergens.split(",") if part.strip()]
        if exclude_allergens
        else None
    )
    return commerce.search_restaurants(
        db,
        user,
        query=query,
        cuisine=cuisine,
        veg_only=veg_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        spice_min=spice_min,
        spice_max=spice_max,
        exclude_allergens=excl,
        open_only=open_only,
        city=city,
        limit=limit,
    )


@app.get("/api/restaurants/{restaurant_id}/menu", response_model=MenuOut)
def get_menu(
    restaurant_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MenuOut:
    return commerce.get_menu(db, user, restaurant_id)


# ---------- Cart & Group Cart ----------


@app.get("/api/cart", response_model=CartOut)
def get_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartOut:
    return commerce.view_cart(db, user)


@app.post("/api/cart/items", response_model=CartOut)
def add_cart_item(
    body: AddCartItemRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartOut:
    return commerce.add_to_cart(
        db,
        user,
        dish_id=body.dish_id,
        quantity=body.quantity,
        replace_cart=body.replace_cart,
        avoid_allergens=body.avoid_allergens,
        diet=body.diet,
    )


@app.patch("/api/cart/items/{dish_id}", response_model=CartOut)
def patch_cart_item(
    dish_id: str,
    body: UpdateCartItemRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartOut:
    return commerce.update_cart_item(db, user, dish_id=dish_id, quantity=body.quantity)


@app.delete("/api/cart/items/{dish_id}", response_model=CartOut)
def delete_cart_item(
    dish_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CartOut:
    return commerce.update_cart_item(db, user, dish_id=dish_id, quantity=0)


@app.delete("/api/cart", response_model=CartOut)
def clear_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartOut:
    return commerce.clear_cart(db, user)


@app.post("/api/cart/share", response_model=ShareCartResponse)
def share_cart(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ShareCartResponse:
    cart = commerce.share_cart(db, user)
    built = commerce.view_cart(db, user)
    return ShareCartResponse(
        share_code=cart.share_code or "",
        cart_id=cart.id,
        restaurant_id=built.restaurant_id,
        restaurant_name=built.restaurant_name,
    )


@app.get("/api/group/{code}", response_model=GroupCartOut)
def get_group_cart(
    code: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GroupCartOut:
    return commerce.get_group_cart(db, user, code)


@app.post("/api/group/{code}/items", response_model=GroupCartOut)
def add_group_item(
    code: str,
    body: AddCartItemRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GroupCartOut:
    return commerce.add_group_cart_item(
        db,
        user,
        code,
        dish_id=body.dish_id,
        quantity=body.quantity,
        avoid_allergens=body.avoid_allergens,
        diet=body.diet,
    )


@app.patch("/api/group/{code}/items/{dish_id}", response_model=GroupCartOut)
def patch_group_item(
    code: str,
    dish_id: str,
    body: UpdateCartItemRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GroupCartOut:
    return commerce.update_group_cart_item(
        db, user, code, dish_id=dish_id, quantity=body.quantity
    )


@app.delete("/api/group/{code}/items/{dish_id}", response_model=GroupCartOut)
def delete_group_item(
    code: str,
    dish_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GroupCartOut:
    return commerce.update_group_cart_item(db, user, code, dish_id=dish_id, quantity=0)


# ---------- Orders & Tracking ----------


@app.post("/api/orders/preview", response_model=OrderPreviewOut)
def create_order_preview(
    body: PreviewOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderPreviewOut:
    return commerce.preview_order(
        db,
        user,
        max_total=body.max_total,
        avoid_allergens=body.avoid_allergens,
        diet=body.diet,
    )


@app.post("/api/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(
    body: PlaceOrderRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderOut:
    return commerce.place_order(
        db,
        user,
        confirmation_id=body.confirmation_id,
        confirmed_total=body.confirmed_total,
    )


@app.get("/api/orders", response_model=list[OrderOut])
def list_orders(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrderOut]:
    return commerce.list_orders(db, user)


@app.get("/api/orders/{order_id}", response_model=OrderOut)
def get_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderOut:
    return commerce.get_order(db, user, order_id=order_id)


@app.post("/api/orders/{order_id}/cancel", response_model=OrderOut)
def cancel_order(
    order_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderOut:
    return commerce.cancel_order(db, user, order_id=order_id)


@app.get("/api/orders/{order_id}/events")
async def order_events(
    order_id: str,
    request: Request,
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Stream live simulated order status changes over SSE until ``DELIVERED`` or ``CANCELLED``.

    Verifies order ownership *before* opening the SSE stream so foreign IDs
    fail immediately with HTTP 404. Polls lazily via ``commerce.get_order`` at
    ``ORDER_SSE_POLL_SECONDS`` (clamped to 0.05..5.0s) and stops on disconnect.
    """
    # Verify ownership upfront before opening the stream
    with SessionLocal() as db:
        initial = commerce.get_order(db, user, order_id=order_id)

    poll_interval = float(os.environ.get("ORDER_SSE_POLL_SECONDS", "1.0"))
    poll_interval = max(0.05, min(poll_interval, 5.0))

    async def event_stream() -> AsyncIterator[str]:
        last_status = None
        current = initial
        while True:
            if await request.is_disconnected():
                break
            if current.status != last_status:
                last_status = current.status
                data = json.dumps(current.model_dump(mode="json"))
                yield f"event: status\ndata: {data}\n\n"
            if current.status in ("DELIVERED", "CANCELLED"):
                yield f"event: done\ndata: {json.dumps({'status': current.status})}\n\n"
                break
            await asyncio.sleep(poll_interval)
            with SessionLocal() as db:
                try:
                    current = commerce.get_order(db, user, order_id=order_id)
                except CommerceError:
                    break

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- Genie AI Chat (SSE) ----------


@app.post("/api/chat")
async def chat_turn(
    body: ChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Run one Genie AI turn and stream SSE events (text, tool traces, cart, preview, order).

    Forwards the caller's raw Bearer token to ``agent.stream_agent_turn`` so
    internal MCP calls run under the exact same authenticated user context.
    """
    raw_token = extract_bearer(request.headers.get("authorization"))
    return StreamingResponse(
        agent.stream_agent_turn(
            user_id=user.id,
            user_token=raw_token,
            message=body.message,
            session_id=body.session_id,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/chat/{session_id}", response_model=ChatSessionOut)
def get_chat_session(
    session_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChatSessionOut:
    """Load a persisted chat session owned by ``user`` (404 if missing or owned by another user)."""
    chat = db.get(ChatSession, session_id)
    if chat is None or chat.user_id != user.id:
        raise CommerceError("SESSION_NOT_FOUND", "Chat session not found.", status_code=404)
    return ChatSessionOut(
        id=chat.id,
        messages=list(chat.messages or []),
        state=dict(chat.state or {}),
        updated_at=as_utc(chat.updated_at) or utcnow(),
    )


# Mount MCP server AFTER all /api routes so endpoint is exactly /mcp
# and /.well-known/oauth-protected-resource/mcp is served cleanly.
app.mount("/", mcp_app)
