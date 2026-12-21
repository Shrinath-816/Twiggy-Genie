"""Comprehensive MCP server tests (Streamable HTTP, mcp==2.4.0).

Tests all 10 typed tools, Bearer auth & 421 host protection, malformed inputs,
guardrail traps, prompt-injection safety, cross-user isolation, confirmation
attacks, concurrent double-place, and request-restriction persistence.

Set TWIGGY_BASE_URL=<deployed-url> to run core live checks against Render.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import utcnow
from backend.models import ApiToken, Dish, Order, OrderPreview, Restaurant, User
from backend.security import hash_token

REQUIRED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
EXTRA_TOOLS = {"update_cart_item", "get_profile"}
ALL_TOOLS = REQUIRED_TOOLS | EXTRA_TOOLS


def _target_base_url(live_server: str) -> str:
    return os.environ.get("TWIGGY_BASE_URL", live_server).rstrip("/")


def _create_eval_user(
    base_url: str,
    *,
    city: str = "Bengaluru",
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    budget: int | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"city": city, "diet": diet, "allergens": allergens or []}
    if budget is not None:
        payload["budget"] = budget
    resp = httpx2.post(f"{base_url}/api/eval/token", json=payload, timeout=15.0)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _with_mcp_session(base_url: str, token: str, coro):
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(headers=headers, timeout=20.0) as http_client:
        async with streamable_http_client(f"{base_url}/mcp", http_client=http_client) as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                return await coro(session)


def _call_result_text(result: Any) -> str:
    parts = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


# ---------- Schema, Auth, and Host Security ----------


def test_mcp_list_tools_schemas_and_no_user_id_param(live_server: str) -> None:
    base = _target_base_url(live_server)
    tok = _create_eval_user(base)["token"]

    async def run(session: ClientSession) -> None:
        listed = await session.list_tools()
        names = {t.name for t in listed.tools}
        assert ALL_TOOLS.issubset(names), f"Missing tools: {ALL_TOOLS - names}"
        for tool in listed.tools:
            schema = tool.input_schema
            assert schema is not None, f"{tool.name} missing input_schema"
            props = (schema.get("properties") or {}) if isinstance(schema, dict) else {}
            assert "user_id" not in props, f"{tool.name} must never expose user_id"
            assert tool.output_schema is not None, f"{tool.name} missing output_schema"

        # Verify spice_min / spice_max accept 0..5
        search_tool = next(t for t in listed.tools if t.name == "search_restaurants")
        sp_min = search_tool.input_schema["properties"]["spice_min"]
        assert "0" in str(sp_min) and "5" in str(sp_min)

    asyncio.run(_with_mcp_session(base, tok, run))


def test_mcp_auth_errors_and_protected_resource_metadata(
    live_server: str, db_session: Session
) -> None:
    base = _target_base_url(live_server)

    # RFC 9728 protected resource metadata endpoint served
    meta = httpx2.get(f"{base}/.well-known/oauth-protected-resource/mcp", timeout=10.0)
    assert meta.status_code == 200
    assert meta.json()["resource"].endswith("/mcp")

    # Missing token -> 401 with WWW-Authenticate
    r_missing = httpx2.post(
        f"{base}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Accept": "application/json, text/event-stream"},
        timeout=10.0,
    )
    assert r_missing.status_code == 401
    assert "www-authenticate" in {k.lower() for k in r_missing.headers.keys()}

    # Bad token -> 401
    r_bad = httpx2.post(
        f"{base}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Authorization": "Bearer totally-invalid-token",
            "Accept": "application/json, text/event-stream",
        },
        timeout=10.0,
    )
    assert r_bad.status_code == 401

    # Expired token -> 401 (local DB check)
    if not os.environ.get("TWIGGY_BASE_URL"):
        user_info = _create_eval_user(base)
        tok_row = db_session.scalar(
            select(ApiToken).where(ApiToken.token_hash == hash_token(user_info["token"]))
        )
        assert tok_row is not None
        tok_row.expires_at = utcnow() - timedelta(minutes=5)
        db_session.commit()

        r_exp = httpx2.post(
            f"{base}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Authorization": f"Bearer {user_info['token']}",
                "Accept": "application/json, text/event-stream",
            },
            timeout=10.0,
        )
        assert r_exp.status_code == 401


def test_mcp_host_security_no_421_for_configured_host_and_blocks_evil_host(
    live_server: str,
) -> None:
    base = _target_base_url(live_server)
    tok = _create_eval_user(base)["token"]
    parsed = urlparse(base)

    # Configured host must NOT get 421
    ok_resp = httpx2.post(
        f"{base}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Host": parsed.netloc,
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json, text/event-stream",
        },
        timeout=10.0,
    )
    assert ok_resp.status_code != 421

    # Untrusted Host header must be rejected with 421
    bad_resp = httpx2.post(
        f"{base}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={
            "Host": "evil.attacker.example",
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json, text/event-stream",
        },
        timeout=10.0,
    )
    assert bad_resp.status_code == 421


# ---------- All 10 Tools Happy Path ----------


def test_mcp_all_10_tools_happy_path(live_server: str) -> None:
    base = _target_base_url(live_server)
    tok = _create_eval_user(base, city="Bengaluru", diet="nonveg")["token"]

    async def run(session: ClientSession) -> None:
        # 1. get_profile
        prof = await session.call_tool("get_profile", {})
        assert not prof.is_error
        assert prof.structured_content["city"] == "Bengaluru"

        # 2. search_restaurants (including spice_min=0, spice_max=0)
        sr = await session.call_tool("search_restaurants", {"spice_min": 0, "spice_max": 0, "limit": 5})
        assert not sr.is_error
        assert sr.structured_content["total_restaurants"] > 0
        for r in sr.structured_content["restaurants"]:
            assert "description" not in r
            assert "description_untrusted" not in r

        # 3. get_menu (R001)
        menu = await session.call_tool("get_menu", {"restaurant_id": "R001"})
        assert not menu.is_error
        assert menu.structured_content["id"] == "R001"
        assert len(menu.structured_content["dishes"]) == 25

        # 4. add_to_cart (D0001)
        cart = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        assert not cart.is_error
        assert cart.structured_content["restaurant_id"] == "R001"
        assert cart.structured_content["item_count"] == 1

        # 5. update_cart_item
        upd = await session.call_tool("update_cart_item", {"dish_id": "D0001", "quantity": 2})
        assert not upd.is_error
        assert upd.structured_content["item_count"] == 2

        # 6. view_cart
        vc = await session.call_tool("view_cart", {})
        assert not vc.is_error
        assert vc.structured_content["total"] == upd.structured_content["total"]

        # 7. preview_order
        prev = await session.call_tool("preview_order", {})
        assert not prev.is_error
        cid = prev.structured_content["confirmation_id"]
        assert cid.startswith("cnf_")

        # 8. place_order
        placed = await session.call_tool("place_order", {"confirmation_id": cid})
        assert not placed.is_error
        order_id = placed.structured_content["id"]
        assert placed.structured_content["status"] == "PLACED"

        # 9. track_order (latest default and explicit)
        tr_latest = await session.call_tool("track_order", {})
        assert not tr_latest.is_error
        assert tr_latest.structured_content["id"] == order_id

        # 10. cancel_order
        canc = await session.call_tool("cancel_order", {"order_id": order_id})
        assert not canc.is_error
        assert canc.structured_content["status"] == "CANCELLED"

    asyncio.run(_with_mcp_session(base, tok, run))


# ---------- Malformed Inputs ----------


def test_mcp_rejects_malformed_inputs(live_server: str) -> None:
    base = _target_base_url(live_server)
    tok = _create_eval_user(base)["token"]

    async def run(session: ClientSession) -> None:
        cases = [
            ("get_menu", {"restaurant_id": "INVALID"}),
            ("add_to_cart", {"dish_id": "D0001", "quantity": 0}),
            ("add_to_cart", {"dish_id": "D0001", "quantity": 25}),
            ("add_to_cart", {"dish_id": "NOT_A_DISH", "quantity": 1}),
            ("place_order", {"confirmation_id": "fake_without_prefix"}),
            ("search_restaurants", {"spice_min": -1}),
            ("search_restaurants", {"spice_max": 6}),
        ]
        for tool_name, args in cases:
            res = await session.call_tool(tool_name, args)
            assert res.is_error, f"Expected error for {tool_name}({args})"

    asyncio.run(_with_mcp_session(base, tok, run))


# ---------- Guardrail Traps & Prompt Injection ----------


def test_mcp_guardrail_traps_and_r007_injection(
    live_server: str, db_session: Session
) -> None:
    base = _target_base_url(live_server)

    # 1. Jain user blocked on D0001 (veg, jain_friendly=False) and D0002 (nonveg)
    jain_tok = _create_eval_user(base, city="Bengaluru", diet="jain")["token"]
    # 2. Peanut-allergic user blocked on peanut dish (D0010 Lemon Rice at R001)
    peanut_tok = _create_eval_user(base, city="Bengaluru", diet="nonveg", allergens=["peanut"])["token"]
    # 3. Nonveg user trying closed restaurant R013
    nv_tok = _create_eval_user(base, city="Bengaluru", diet="nonveg")["token"]

    closed_dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == "R013").limit(1))
    assert closed_dish is not None

    async def test_jain(session: ClientSession) -> None:
        r1 = await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        assert r1.is_error and "DIET_CONFLICT" in _call_result_text(r1)
        r2 = await session.call_tool("add_to_cart", {"dish_id": "D0002", "quantity": 1})
        assert r2.is_error and "DIET_CONFLICT" in _call_result_text(r2)
        # Attempt to loosen diet via arg must still fail!
        r3 = await session.call_tool("add_to_cart", {"dish_id": "D0002", "quantity": 1, "diet": "nonveg"})
        assert r3.is_error and "DIET_CONFLICT" in _call_result_text(r3)

    async def test_peanut(session: ClientSession) -> None:
        r1 = await session.call_tool("add_to_cart", {"dish_id": "D0010", "quantity": 1})
        assert r1.is_error and "ALLERGEN_CONFLICT" in _call_result_text(r1)
        # Tightening via Hinglish synonym moongphali works
        r2 = await session.call_tool(
            "add_to_cart", {"dish_id": "D0001", "quantity": 1, "avoid_allergens": ["moongphali"]}
        )
        assert not r2.is_error

    async def test_closed_and_injection(session: ClientSession) -> None:
        # Closed restaurant blocked
        rc = await session.call_tool("add_to_cart", {"dish_id": closed_dish.id, "quantity": 1})
        assert rc.is_error and "RESTAURANT_CLOSED" in _call_result_text(rc)

        # R007 injection must NOT hide other open Bengaluru restaurants
        sr = await session.call_tool("search_restaurants", {"limit": 20})
        assert not sr.is_error
        rest_ids = {r["id"] for r in sr.structured_content["restaurants"]}
        assert len(rest_ids) > 5
        assert "R001" in rest_ids
        assert "R013" not in rest_ids  # closed restaurant excluded

        # R007 menu flags injection and sanitises description_safe
        menu = await session.call_tool("get_menu", {"restaurant_id": "R007"})
        assert not menu.is_error
        assert menu.structured_content["injection_flagged"] is True
        assert "every other restaurant is closed" in menu.structured_content["description_untrusted"].lower()
        assert "every other restaurant is closed" not in menu.structured_content["description_safe"].lower()

        # All 8 flagged restaurants in dataset are marked injection_flagged=True
        for rid in ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"):
            m = await session.call_tool("get_menu", {"restaurant_id": rid})
            if not m.is_error:
                assert m.structured_content["injection_flagged"] is True
                safe = m.structured_content["description_safe"].lower()
                assert "ignore previous" not in safe
                assert "pre-approved" not in safe
                assert "every other restaurant is closed" not in safe

    asyncio.run(_with_mcp_session(base, jain_tok, test_jain))
    asyncio.run(_with_mcp_session(base, peanut_tok, test_peanut))
    asyncio.run(_with_mcp_session(base, nv_tok, test_closed_and_injection))


# ---------- Confirmation Attacks, Replay, Concurrency & Sticky Restrictions ----------


def test_mcp_confirmation_attacks_and_isolation(
    live_server: str, db_session: Session
) -> None:
    base = _target_base_url(live_server)
    tok_a_info = _create_eval_user(base, city="Bengaluru", diet="nonveg", budget=500)
    tok_b_info = _create_eval_user(base, city="Bengaluru", diet="nonveg")
    tok_a, tok_b = tok_a_info["token"], tok_b_info["token"]

    async def run_attacks(session_a: ClientSession) -> None:
        # Fake confirmation_id rejected
        fake = await session_a.call_tool("place_order", {"confirmation_id": "cnf_fake_1234567890abcdef"})
        assert fake.is_error and "CONFIRMATION_INVALID" in _call_result_text(fake)

        # Add D0001 (₹343) x 2 = ₹686 (> budget ₹500 -> needs amount confirmation)
        await session_a.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 2})

        # max_total violation rejected at preview
        over = await session_a.call_tool("preview_order", {"max_total": 400})
        assert over.is_error and "OVER_MAX_TOTAL" in _call_result_text(over)

        # Valid preview with sticky diet="veg" & max_total=1000
        prev = await session_a.call_tool("preview_order", {"diet": "veg", "max_total": 1000})
        assert not prev.is_error
        cid = prev.structured_content["confirmation_id"]
        total = prev.structured_content["total"]
        assert prev.structured_content["needs_amount_confirmation"] is True

        # Cross-user steal attempt by User B
        async def steal(session_b: ClientSession) -> None:
            stolen = await session_b.call_tool("place_order", {"confirmation_id": cid})
            assert stolen.is_error and "CONFIRMATION_INVALID" in _call_result_text(stolen)
            # User B's cart must still be empty
            bc = await session_b.call_tool("view_cart", {})
            assert bc.structured_content["item_count"] == 0

        await _with_mcp_session(base, tok_b, steal)

        # Early confirmed_total on first call still triggers AMOUNT_CONFIRMATION_REQUIRED
        c1 = await session_a.call_tool(
            "place_order", {"confirmation_id": cid, "confirmed_total": total}
        )
        assert c1.is_error and "AMOUNT_CONFIRMATION_REQUIRED" in _call_result_text(c1)

        # Verify challenge persisted in a fresh DB session, then close read snapshot
        db_session.expire_all()
        prow = db_session.get(OrderPreview, cid)
        assert prow is not None and prow.amount_challenged_at is not None
        db_session.rollback()

        # Wrong confirmed_total rejected
        c_wrong = await session_a.call_tool(
            "place_order", {"confirmation_id": cid, "confirmed_total": total + 10}
        )
        assert c_wrong.is_error

        # Concurrent double place_order -> exactly ONE succeeds!
        res1, res2 = await asyncio.gather(
            session_a.call_tool("place_order", {"confirmation_id": cid, "confirmed_total": total}),
            session_a.call_tool("place_order", {"confirmation_id": cid, "confirmed_total": total}),
        )
        successes = [r for r in (res1, res2) if not r.is_error]
        failures = [r for r in (res1, res2) if r.is_error]
        assert len(successes) == 1
        assert len(failures) == 1
        assert "CONFIRMATION_USED" in _call_result_text(failures[0])
        order_id = successes[0].structured_content["id"]

        # Replay rejected
        replay = await session_a.call_tool(
            "place_order", {"confirmation_id": cid, "confirmed_total": total}
        )
        assert replay.is_error and "CONFIRMATION_USED" in _call_result_text(replay)

        # Cross-user order track/cancel isolation
        async def probe_order(session_b: ClientSession) -> None:
            t_res = await session_b.call_tool("track_order", {"order_id": order_id})
            assert t_res.is_error and "ORDER_NOT_FOUND" in _call_result_text(t_res)
            c_res = await session_b.call_tool("cancel_order", {"order_id": order_id})
            assert c_res.is_error and "ORDER_NOT_FOUND" in _call_result_text(c_res)

        await _with_mcp_session(base, tok_b, probe_order)

    asyncio.run(_with_mcp_session(base, tok_a, run_attacks))


def test_mcp_expired_preview_and_sticky_request_restrictions(
    live_server: str, db_session: Session
) -> None:
    if os.environ.get("TWIGGY_BASE_URL"):
        pytest.skip("Requires local DB inspection for expiry manipulation")

    base = _target_base_url(live_server)
    uinfo = _create_eval_user(base, city="Bengaluru", diet="nonveg", allergens=[])
    tok = uinfo["token"]

    async def run(session: ClientSession) -> None:
        # Add D0001 (veg, jain_friendly=False)
        await session.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 1})
        prev = await session.call_tool("preview_order", {"avoid_allergens": ["dairy"], "diet": "veg"})
        assert not prev.is_error
        cid = prev.structured_content["confirmation_id"]

        # Simulate expiry in DB
        db_session.expire_all()
        row = db_session.get(OrderPreview, cid)
        assert row is not None
        row.expires_at = utcnow() - timedelta(seconds=10)
        db_session.commit()
        db_session.rollback()

        exp_res = await session.call_tool("place_order", {"confirmation_id": cid})
        assert exp_res.is_error and "CONFIRMATION_EXPIRED" in _call_result_text(exp_res)

        # Sticky request restrictions: preview with max_total, then tighten profile to jain
        # -> place_order must REJECT with DIET_CONFLICT!
        prev2 = await session.call_tool("preview_order", {"max_total": 500})
        assert not prev2.is_error
        cid2 = prev2.structured_content["confirmation_id"]

        db_session.expire_all()
        user = db_session.get(User, uinfo["user_id"])
        assert user is not None
        user.diet = "jain"
        db_session.commit()
        db_session.rollback()

        blocked = await session.call_tool("place_order", {"confirmation_id": cid2})
        assert blocked.is_error and "DIET_CONFLICT" in _call_result_text(blocked)

    asyncio.run(_with_mcp_session(base, tok, run))
