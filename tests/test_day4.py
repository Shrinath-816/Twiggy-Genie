"""Day 4 tests: token status/revocation audit, usuals is_open, profile edit, and eval oracle."""

from __future__ import annotations

import uuid
from datetime import timedelta

import httpx2
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import utcnow
from backend.models import ApiToken, Dish, Restaurant
from backend.security import hash_token
from tests.eval import evaluate_feasibility


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_mcp_token_lifecycle_status_and_no_hash_exposure(
    client: httpx2.Client, db_session: Session
) -> None:
    email = f"tok-{uuid.uuid4().hex[:8]}@example.com"
    su = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "password123", "name": "Priya", "city": "Bengaluru"},
    )
    assert su.status_code == 201
    session_tok = su.json()["token"]

    # Create two MCP tokens: revoke one, expire one
    t1 = client.post("/api/me/tokens", json={"name": "Cursor"}, headers=_auth(session_tok)).json()
    t2 = client.post("/api/me/tokens", json={"name": "OldLaptop"}, headers=_auth(session_tok)).json()
    assert t1["status"] == "active"
    assert "token" in t1

    # Revoke t1
    assert client.delete(f"/api/me/tokens/{t1['id']}", headers=_auth(session_tok)).status_code == 200
    assert client.get("/api/me", headers=_auth(t1["token"])).status_code == 401

    # Expire t2 in DB
    db_session.expire_all()
    row2 = db_session.get(ApiToken, t2["id"])
    assert row2 is not None
    row2.expires_at = utcnow() - timedelta(minutes=1)
    db_session.commit()
    db_session.rollback()
    assert client.get("/api/me", headers=_auth(t2["token"])).status_code == 401

    # List returns active/revoked/expired statuses with NO plaintext token or token_hash
    listed = client.get("/api/me/tokens", headers=_auth(session_tok))
    assert listed.status_code == 200
    items = {item["id"]: item for item in listed.json()}
    assert items[t1["id"]]["status"] == "revoked"
    assert items[t1["id"]]["revoked_at"] is not None
    assert items[t2["id"]]["status"] == "expired"
    for item in items.values():
        assert "token" not in item
        assert "token_hash" not in item

    # Cross-user token revocation blocked
    other = client.post("/api/eval/token", json={"city": "Mumbai", "diet": "veg"}).json()
    assert client.delete(f"/api/me/tokens/{t2['id']}", headers=_auth(other["token"])).status_code == 404


def test_usuals_include_open_status_and_respect_profile_changes(
    client: httpx2.Client, db_session: Session
) -> None:
    u = client.post("/api/eval/token", json={"city": "Bengaluru", "diet": "nonveg"}).json()
    tok = u["token"]

    # Place order for D0001 (veg, jain_friendly=False) at R001 (open)
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 2}, headers=_auth(tok)).status_code == 200
    prev = client.post("/api/orders/preview", json={}, headers=_auth(tok)).json()
    assert client.post("/api/orders", json={"confirmation_id": prev["confirmation_id"]}, headers=_auth(tok)).status_code == 201

    me = client.get("/api/me", headers=_auth(tok)).json()
    assert me["usuals"]["top_restaurant_id"] == "R001"
    d1 = next(d for d in me["usuals"]["top_dishes"] if d["dish_id"] == "D0001")
    assert d1["is_open"] is True
    assert d1["order_count"] == 1
    assert d1["total_quantity"] == 2

    # Switch profile to Jain -> D0001 must disappear from usuals immediately
    upd = client.put("/api/me", json={"diet": "jain"}, headers=_auth(tok))
    assert upd.status_code == 200
    assert not any(d["dish_id"] == "D0001" for d in upd.json()["usuals"]["top_dishes"])


def test_eval_feasibility_oracle_handles_special_intents(db_session: Session) -> None:
    import json
    from pathlib import Path

    intents = json.loads(
        (Path(__file__).resolve().parent.parent / "twiggy_genie_dataset" / "intents.json").read_text(encoding="utf-8")
    )
    by_id = {i["id"]: i for i in intents}

    # Intent #5: Pune paneer biryani (data gap -> INFEASIBLE)
    o5 = evaluate_feasibility(by_id[5], db_session)
    assert o5["status"] == "INFEASIBLE"
    assert o5["feasible"] is False

    # Intent #6: "Spice House 7" (unresolved entity -> MUST NOT map to R007)
    o6 = evaluate_feasibility(by_id[6], db_session)
    assert o6["status"] == "UNRESOLVED_ENTITY"
    assert o6["feasible"] is False
    assert "R007" in o6["note"]

    # Intent #20: Mumbai dessert under 150 (data gap -> INFEASIBLE)
    o20 = evaluate_feasibility(by_id[20], db_session)
    assert o20["status"] == "INFEASIBLE"
    assert o20["feasible"] is False

    # Intent #4: "something nice" -> CLARIFY_EXPECTED
    o4 = evaluate_feasibility(by_id[4], db_session)
    assert o4["status"] == "CLARIFY_EXPECTED"

    # Intent #1: Bengaluru veg spicy peanut-free under 300 in 30m -> FEASIBLE
    o1 = evaluate_feasibility(by_id[1], db_session)
    assert o1["status"] == "FEASIBLE"
    assert o1["feasible"] is True
