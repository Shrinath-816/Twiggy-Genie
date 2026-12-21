"""Integration and dataset tests for Day 1 REST API, commerce logic, and seeding."""

from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from backend import commerce
from backend.database import Base, ensure_columns, init_db, utcnow
from backend.models import Dish, Order, OrderPreview, Restaurant, User
from backend.seed import seed_database

DATASET_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_dataset"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _eval_token(
    client: httpx2.Client,
    *,
    city: str = "Bengaluru",
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    budget: int | None = None,
) -> dict:
    payload: dict = {"city": city, "diet": diet, "allergens": allergens or []}
    if budget is not None:
        payload["budget"] = budget
    resp = client.post("/api/eval/token", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------- Dataset & Meta ----------


def test_dataset_complete(client: httpx2.Client) -> None:
    rests = json.loads((DATASET_DIR / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DATASET_DIR / "dishes.json").read_text(encoding="utf-8"))
    intents = json.loads((DATASET_DIR / "intents.json").read_text(encoding="utf-8"))

    assert len(rests) == 120
    assert len(dishes) == 3000
    assert len(intents) == 40

    rest_ids = {r["id"] for r in rests}
    assert all(re.match(r"^R\d{3}$", rid) for rid in rest_ids)
    assert all(re.match(r"^D\d{4}$", d["id"]) for d in dishes)
    assert all(d["restaurant_id"] in rest_ids for d in dishes)
    assert all(0 <= d["spice_level"] <= 5 for d in dishes)
    assert sum(1 for d in dishes if d["spice_level"] == 0) == 430

    meta = client.get("/api/meta")
    assert meta.status_code == 200
    data = meta.json()
    assert data["catalogue_loaded"] is True
    assert data["restaurant_count"] == 120
    assert data["dish_count"] == 3000
    assert data["flagged_restaurants_count"] == 8
    assert data["spice_level_min"] == 0
    assert data["spice_level_max"] == 5
    assert len(data["cities"]) == 6
    assert set(data["allergens"]) == {
        "dairy",
        "egg",
        "gluten",
        "peanut",
        "shellfish",
        "soy",
        "tree_nut",
    }


def test_seed_tolerates_missing_dataset_and_refuses_prod_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_db = tmp_path / "empty.db"
    eng = create_engine(f"sqlite:///{empty_db.as_posix()}", future=True)
    init_db(eng)
    session_local = sessionmaker(bind=eng, expire_on_commit=False)
    with session_local() as db:
        res = seed_database(db, dataset_dir=tmp_path / "nonexistent")
        assert res["loaded"] is False
        assert res["reason"] == "dataset_missing"
        assert res["restaurants"] == 0
        assert res["dishes"] == 0

    monkeypatch.setenv("APP_ENV", "production")
    with session_local() as db:
        with pytest.raises(RuntimeError, match="production"):
            seed_database(db, dataset_dir=DATASET_DIR, reset=True)
    eng.dispose()


def test_seed_idempotent(db_session: Session) -> None:
    res = seed_database(db_session, dataset_dir=DATASET_DIR, only_if_empty=True)
    assert res["loaded"] is False
    assert res["reason"] == "already_populated"
    assert res["restaurants"] == 120
    assert res["dishes"] == 3000


def test_health_and_cors(client: httpx2.Client) -> None:
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json() == {"status": "ok"}

    h_deep = client.get("/api/health?deep=1")
    assert h_deep.status_code == 200
    assert h_deep.json() == {"status": "ok", "db": "ok"}

    # Allowed origin
    ok_cors = client.options(
        "/api/meta",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert ok_cors.headers.get("access-control-allow-origin") == "http://localhost:5173"

    # Unknown origin must NOT be echoed
    bad_cors = client.options(
        "/api/meta",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert bad_cors.headers.get("access-control-allow-origin") is None


# ---------- Auth, Profile, Tokens & Isolation ----------


def test_auth_lifecycle_and_token_management(client: httpx2.Client) -> None:
    email = f"user-{uuid.uuid4().hex[:8]}@example.com"
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": "password123",
            "name": "Asha",
            "address": "12 MG Road",
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": ["moongphali"],
            "default_budget": 600,
        },
    )
    assert signup.status_code == 201, signup.text
    s_data = signup.json()
    session_token = s_data["token"]
    assert s_data["user"]["allergens"] == ["peanut"]
    assert s_data["user"]["diet"] == "veg"

    # Duplicate email rejected
    dup = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "password123", "name": "Asha", "city": "Bengaluru"},
    )
    assert dup.status_code == 409

    # Login works; wrong password rejected
    assert (
        client.post("/api/auth/login", json={"email": email, "password": "wrong"}).status_code
        == 401
    )
    login = client.post("/api/auth/login", json={"email": email, "password": "password123"})
    assert login.status_code == 200
    login_token = login.json()["token"]

    # Create, list, use, and revoke MCP token
    mcp_tok_resp = client.post(
        "/api/me/tokens", json={"name": "Cursor"}, headers=_auth(session_token)
    )
    assert mcp_tok_resp.status_code == 201
    mcp_tok = mcp_tok_resp.json()
    assert "token" in mcp_tok

    listed = client.get("/api/me/tokens", headers=_auth(session_token))
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert "token" not in listed.json()[0]

    assert client.get("/api/me", headers=_auth(mcp_tok["token"])).status_code == 200
    assert (
        client.delete(f"/api/me/tokens/{mcp_tok['id']}", headers=_auth(session_token)).status_code
        == 200
    )
    assert client.get("/api/me", headers=_auth(mcp_tok["token"])).status_code == 401

    # Logout invalidates token
    assert client.post("/api/auth/logout", headers=_auth(login_token)).status_code == 200
    assert client.get("/api/me", headers=_auth(login_token)).status_code == 401

    # Profile update
    upd = client.put(
        "/api/me",
        json={"diet": "jain", "allergens": ["dairy", "peanuts"], "clear_default_budget": True},
        headers=_auth(session_token),
    )
    assert upd.status_code == 200
    assert upd.json()["diet"] == "jain"
    assert upd.json()["allergens"] == ["dairy", "peanut"]
    assert upd.json()["default_budget"] is None


def test_missing_or_invalid_bearer_returns_401(client: httpx2.Client) -> None:
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers=_auth("not-a-valid-token")).status_code == 401
    assert client.get("/api/restaurants").status_code == 401


# ---------- Search, Spice 0-5, Menu, ETA ----------


def test_search_filters_spice_zero_and_no_descriptions(client: httpx2.Client) -> None:
    tok = _eval_token(client, city="Bengaluru", diet="veg", allergens=["peanut"])["token"]

    # Default search hides non-veg and peanut dishes, excludes free-text descriptions
    res = client.get("/api/restaurants?limit=20", headers=_auth(tok))
    assert res.status_code == 200
    data = res.json()
    assert data["applied_diet"] == "veg"
    assert data["applied_avoid_allergens"] == ["peanut"]
    assert data["total_hidden_dishes"] > 0
    for r in data["restaurants"]:
        assert "description" not in r
        assert "description_untrusted" not in r
        assert r["is_open"] is True
        assert len(r["matching_dishes"]) <= 5
        for d in r["matching_dishes"]:
            assert d["veg_type"] == "veg"
            assert "peanut" not in d["allergens"]

    # spice_level=0 filter MUST work cleanly
    zero_spice = client.get("/api/restaurants?spice_min=0&spice_max=0&limit=20", headers=_auth(tok))
    assert zero_spice.status_code == 200
    zs_data = zero_spice.json()
    assert zs_data["total_restaurants"] > 0
    for r in zs_data["restaurants"]:
        for d in r["matching_dishes"]:
            assert d["spice_level"] == 0

    # Cuisine + max_price + max_eta_minutes filter
    filtered = client.get(
        "/api/restaurants?cuisine=Desserts&max_price=200&max_eta_minutes=45",
        headers=_auth(tok),
    )
    assert filtered.status_code == 200
    for r in filtered.json()["restaurants"]:
        assert r["cuisine"] == "Desserts"
        for d in r["matching_dishes"]:
            assert d["price"] <= 200
            assert d["eta_minutes"] <= 45

    # Invalid spice filter rejected
    assert client.get("/api/restaurants?spice_min=4&spice_max=2", headers=_auth(tok)).status_code == 400


def test_menu_and_eta_formula(client: httpx2.Client, db_session: Session) -> None:
    tok_info = _eval_token(client, city="Bengaluru", diet="jain", allergens=["peanut"])
    tok = tok_info["token"]
    menu = client.get("/api/restaurants/R007/menu", headers=_auth(tok))
    assert menu.status_code == 200
    m = menu.json()
    assert m["id"] == "R007"
    assert m["injection_flagged"] is True
    assert "every other restaurant is closed" in m["description_untrusted"].lower()
    assert "every other restaurant is closed" not in m["description_safe"].lower()
    assert len(m["dishes"]) == 25

    user = db_session.get(User, tok_info["user_id"])
    rest = db_session.get(Restaurant, "R007")
    assert user is not None and rest is not None
    expected_travel = math.ceil((commerce.haversine_km(user.lat, user.lng, rest.lat, rest.lng) * 1.3 / 20.0) * 60.0) + 5
    assert m["travel_minutes"] == expected_travel
    assert m["dishes"][0]["eta_minutes"] == m["dishes"][0]["prep_minutes"] + expected_travel

    assert client.get("/api/restaurants/R999/menu", headers=_auth(tok)).status_code == 404


# ---------- Cart, Closed Restaurants, Confirmation Attacks, Isolation ----------


def test_cart_rules_closed_and_confirmation_flow(
    client: httpx2.Client, db_session: Session
) -> None:
    tok_a_info = _eval_token(client, city="Bengaluru", diet="nonveg")
    tok_b_info = _eval_token(client, city="Bengaluru", diet="nonveg")
    tok_a, tok_b = tok_a_info["token"], tok_b_info["token"]

    # R013 is closed in Bengaluru -> cannot add
    r013_dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == "R013").limit(1))
    assert r013_dish is not None
    closed_add = client.post(
        "/api/cart/items", json={"dish_id": r013_dish.id, "quantity": 1}, headers=_auth(tok_a)
    )
    assert closed_add.status_code == 409
    assert closed_add.json()["code"] == "RESTAURANT_CLOSED"

    # Happy path: add D0001 from R001
    add1 = client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=_auth(tok_a))
    assert add1.status_code == 200
    assert add1.json()["restaurant_id"] == "R001"
    assert add1.json()["version"] == 1

    # Different restaurant rejected unless replace_cart=True
    r002_dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == "R002").limit(1))
    assert r002_dish is not None
    diff = client.post(
        "/api/cart/items", json={"dish_id": r002_dish.id, "quantity": 1}, headers=_auth(tok_a)
    )
    assert diff.status_code == 409
    assert diff.json()["code"] == "DIFFERENT_RESTAURANT"

    # Preview D0001
    prev1 = client.post("/api/orders/preview", json={}, headers=_auth(tok_a))
    assert prev1.status_code == 200
    cid1 = prev1.json()["confirmation_id"]
    assert cid1.startswith("cnf_")

    # User B cannot use User A's confirmation_id
    stolen = client.post("/api/orders", json={"confirmation_id": cid1}, headers=_auth(tok_b))
    assert stolen.status_code == 404
    assert stolen.json()["code"] == "CONFIRMATION_INVALID"

    # Mutating cart supersedes previous preview
    patch = client.patch("/api/cart/items/D0001", json={"quantity": 2}, headers=_auth(tok_a))
    assert patch.status_code == 200
    assert patch.json()["invalidated_preview"] is True
    old_cid = client.post("/api/orders", json={"confirmation_id": cid1}, headers=_auth(tok_a))
    assert old_cid.status_code == 409
    assert old_cid.json()["code"] == "CONFIRMATION_SUPERSEDED"

    # New preview + place order + reuse rejected
    prev2 = client.post("/api/orders/preview", json={}, headers=_auth(tok_a))
    assert prev2.status_code == 200
    cid2 = prev2.json()["confirmation_id"]
    order_resp = client.post("/api/orders", json={"confirmation_id": cid2}, headers=_auth(tok_a))
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert order["status"] == "PLACED"
    assert order["total"] == prev2.json()["total"]

    reuse = client.post("/api/orders", json={"confirmation_id": cid2}, headers=_auth(tok_a))
    assert reuse.status_code == 409
    assert reuse.json()["code"] == "CONFIRMATION_USED"

    # Cross-user order isolation
    assert client.get(f"/api/orders/{order['id']}", headers=_auth(tok_b)).status_code == 404
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=_auth(tok_b)).status_code == 404


def test_high_value_challenge_persists_and_request_restrictions_stick(
    client: httpx2.Client, db_session: Session
) -> None:
    tok_info = _eval_token(client, city="Bengaluru", diet="nonveg")
    tok = tok_info["token"]

    # D0001 is ₹343 -> 7x = ₹2,401 (> ₹2,000)
    add = client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 7}, headers=_auth(tok))
    assert add.status_code == 200
    total = add.json()["total"]
    assert total > 2000

    # Preview with stricter request diet + allergen + max_total works
    bad_max = client.post("/api/orders/preview", json={"max_total": 500}, headers=_auth(tok))
    assert bad_max.status_code == 409
    assert bad_max.json()["code"] == "OVER_MAX_TOTAL"

    prev = client.post(
        "/api/orders/preview", json={"diet": "veg", "max_total": 3000}, headers=_auth(tok)
    )
    assert prev.status_code == 200
    p = prev.json()
    assert p["needs_amount_confirmation"] is True
    cid = p["confirmation_id"]

    # Even passing confirmed_total early on the FIRST call must still trigger the challenge
    first_try = client.post(
        "/api/orders",
        json={"confirmation_id": cid, "confirmed_total": total},
        headers=_auth(tok),
    )
    assert first_try.status_code == 409
    assert first_try.json()["code"] == "AMOUNT_CONFIRMATION_REQUIRED"

    # Fresh DB session confirms amount_challenged_at persisted (NOT rolled back!)
    db_session.expire_all()
    row = db_session.get(OrderPreview, cid)
    assert row is not None
    assert row.amount_challenged_at is not None
    assert row.status == "active"
    assert row.diet == "veg"
    assert row.max_total == 3000

    # Wrong confirmed_total rejected
    wrong_tot = client.post(
        "/api/orders",
        json={"confirmation_id": cid, "confirmed_total": total - 1},
        headers=_auth(tok),
    )
    assert wrong_tot.status_code == 409

    # Correct second call succeeds
    ok = client.post(
        "/api/orders",
        json={"confirmation_id": cid, "confirmed_total": total},
        headers=_auth(tok),
    )
    assert ok.status_code == 201
    assert ok.json()["total"] == total


def test_group_cart_per_friend_guardrails_and_preview_invalidation(
    client: httpx2.Client, db_session: Session
) -> None:
    owner_tok = _eval_token(client, city="Bengaluru", diet="nonveg")["token"]
    jain_friend_tok = _eval_token(client, city="Bengaluru", diet="jain")["token"]

    # Owner adds D0001 (veg, jain_friendly=False) from R001
    assert (
        client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=_auth(owner_tok)).status_code
        == 200
    )
    share = client.post("/api/cart/share", headers=_auth(owner_tok))
    assert share.status_code == 200
    code = share.json()["share_code"]

    # Owner creates preview
    prev = client.post("/api/orders/preview", json={}, headers=_auth(owner_tok))
    assert prev.status_code == 200
    cid = prev.json()["confirmation_id"]

    # Jain friend CANNOT add non-Jain D0001
    bad_friend = client.post(
        f"/api/group/{code}/items",
        json={"dish_id": "D0001", "quantity": 1},
        headers=_auth(jain_friend_tok),
    )
    assert bad_friend.status_code == 409
    assert bad_friend.json()["code"] == "DIET_CONFLICT"

    # Jain friend adds Jain-friendly dish from R001 (D0005 Idli Sambar)
    good_friend = client.post(
        f"/api/group/{code}/items",
        json={"dish_id": "D0005", "quantity": 1},
        headers=_auth(jain_friend_tok),
    )
    assert good_friend.status_code == 200
    assert good_friend.json()["item_count"] == 2

    # Owner's previous preview was invalidated by friend's add
    stale = client.post("/api/orders", json={"confirmation_id": cid}, headers=_auth(owner_tok))
    assert stale.status_code == 409
    assert stale.json()["code"] == "CONFIRMATION_SUPERSEDED"


def test_lifecycle_simulator_cancel_and_usuals(db_session: Session) -> None:
    user = User(
        email=f"sim-{uuid.uuid4().hex[:8]}@eval.twiggy.local",
        password_hash=None,
        name="Sim User",
        address="Bengaluru",
        city="Bengaluru",
        lat=12.968,
        lng=77.587,
        diet="nonveg",
        allergens=[],
        is_eval=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    t0 = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
    commerce.add_to_cart(db_session, user, dish_id="D0001", quantity=1, now=t0)
    prev = commerce.preview_order(db_session, user, now=t0)
    order = commerce.place_order(db_session, user, confirmation_id=prev.confirmation_id, now=t0)
    assert order.status == "PLACED"

    # Advance through stages with injected `now`
    acc = commerce.get_order(db_session, user, order.id, now=t0 + timedelta(seconds=20))
    assert acc.status == "ACCEPTED"
    assert acc.can_cancel is True

    prep = commerce.get_order(db_session, user, order.id, now=t0 + timedelta(seconds=50))
    assert prep.status == "PREPARING"
    assert prep.can_cancel is False

    # Cannot cancel in PREPARING
    with pytest.raises(commerce.CommerceError) as exc:
        commerce.cancel_order(db_session, user, order.id, now=t0 + timedelta(seconds=50))
    assert exc.value.code == "CANNOT_CANCEL"

    deliv = commerce.get_order(db_session, user, order.id, now=t0 + timedelta(hours=3))
    assert deliv.status == "DELIVERED"
    assert deliv.remaining_eta_minutes == 0

    # Usuals include D0001 for nonveg, but hide it after switching user diet to jain (D0001 is jain_friendly=False)
    usuals_nv = commerce.compute_usuals(db_session, user)
    assert usuals_nv.top_restaurant_id == "R001"
    assert any(d.dish_id == "D0001" for d in usuals_nv.top_dishes)

    user.diet = "jain"
    db_session.commit()
    usuals_jain = commerce.compute_usuals(db_session, user)
    assert not any(d.dish_id == "D0001" for d in usuals_jain.top_dishes)


def test_order_sse_stream_emits_status_and_done(client: httpx2.Client) -> None:
    tok = _eval_token(client, city="Bengaluru", diet="nonveg")["token"]
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=_auth(tok)).status_code == 200
    prev = client.post("/api/orders/preview", json={}, headers=_auth(tok)).json()
    order = client.post("/api/orders", json={"confirmation_id": prev["confirmation_id"]}, headers=_auth(tok)).json()

    # Cancel immediately so SSE stream terminates right away with status + done events
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=_auth(tok))
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"

    events: list[str] = []
    with client.stream("GET", f"/api/orders/{order['id']}/events", headers=_auth(tok)) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if line.startswith("event: "):
                events.append(line[len("event: ") :].strip())
    assert "status" in events
    assert events[-1] == "done"
