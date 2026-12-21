"""Day 5 tests for group orders: creation, joining, auth, isolation, subtotals, guardrails, and owner confirmation."""

from __future__ import annotations

import httpx2


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _eval_user(
    client: httpx2.Client,
    *,
    name: str,
    city: str = "Bengaluru",
    diet: str = "nonveg",
    allergens: list[str] | None = None,
) -> dict:
    resp = client.post(
        "/api/eval/token",
        json={"name": name, "city": city, "diet": diet, "allergens": allergens or []},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_group_orders_full_lifecycle_isolation_and_subtotals(client: httpx2.Client) -> None:
    owner = _eval_user(client, name="Asha", diet="nonveg")
    friend_jain = _eval_user(client, name="Ravi", diet="jain")
    friend_peanut = _eval_user(client, name="Meera", diet="veg", allergens=["peanut"])

    # Invalid group code returns 404 (requires auth)
    assert client.get("/api/group/NOPE1234").status_code == 401
    assert client.get("/api/group/NOPE1234", headers=_auth(owner["token"])).status_code == 404

    # Owner adds D0001 (₹343, veg, jain=False) and shares group cart
    assert (
        client.post(
            "/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=_auth(owner["token"])
        ).status_code
        == 200
    )
    share = client.post("/api/cart/share", headers=_auth(owner["token"]))
    assert share.status_code == 200
    code = share.json()["share_code"]
    assert code

    # Unauthenticated join/read blocked with 401
    assert client.get(f"/api/group/{code}").status_code == 401
    assert (
        client.post(f"/api/group/{code}/items", json={"dish_id": "D0005", "quantity": 1}).status_code
        == 401
    )

    # Owner sees is_owner=True; friends see is_owner=False
    g_owner = client.get(f"/api/group/{code}", headers=_auth(owner["token"])).json()
    assert g_owner["is_owner"] is True
    assert g_owner["owner_name"] == "Asha"

    g_friend = client.get(f"/api/group/{code}", headers=_auth(friend_jain["token"])).json()
    assert g_friend["is_owner"] is False

    # Per-participant guardrails: Jain friend blocked on non-Jain D0001
    assert (
        client.post(
            f"/api/group/{code}/items",
            json={"dish_id": "D0001", "quantity": 1},
            headers=_auth(friend_jain["token"]),
        ).status_code
        == 409
    )

    # Peanut-allergic friend blocked on D0010 (contains peanut)
    assert (
        client.post(
            f"/api/group/{code}/items",
            json={"dish_id": "D0010", "quantity": 1},
            headers=_auth(friend_peanut["token"]),
        ).status_code
        == 409
    )

    # Different restaurant blocked inside group cart
    assert (
        client.post(
            f"/api/group/{code}/items",
            json={"dish_id": "D0026", "quantity": 1},
            headers=_auth(friend_jain["token"]),
        ).status_code
        == 409
    )

    # Ravi adds D0005 (Idli Sambar, Jain, ₹286)
    r_add = client.post(
        f"/api/group/{code}/items",
        json={"dish_id": "D0005", "quantity": 1},
        headers=_auth(friend_jain["token"]),
    )
    assert r_add.status_code == 200

    # Meera adds D0005 x 2 (₹572, veg, peanut-free)
    m_add = client.post(
        f"/api/group/{code}/items",
        json={"dish_id": "D0005", "quantity": 2},
        headers=_auth(friend_peanut["token"]),
    )
    assert m_add.status_code == 200

    # Participant isolation: Ravi CANNOT modify or delete Asha's D0001!
    forbid_patch = client.patch(
        f"/api/group/{code}/items/D0001",
        json={"quantity": 5},
        headers=_auth(friend_jain["token"]),
    )
    assert forbid_patch.status_code == 403
    forbid_del = client.delete(
        f"/api/group/{code}/items/D0001",
        headers=_auth(friend_jain["token"]),
    )
    assert forbid_del.status_code == 403

    # Ravi CAN update his own D0005 (does NOT affect Meera's D0005!)
    r_upd = client.patch(
        f"/api/group/{code}/items/D0005",
        json={"quantity": 2},
        headers=_auth(friend_jain["token"]),
    )
    assert r_upd.status_code == 200
    g_data = r_upd.json()
    subtotals = {s["user_id"]: s for s in g_data["subtotals_by_user"]}
    assert subtotals[owner["user_id"]]["subtotal"] == 343
    assert subtotals[friend_jain["user_id"]]["subtotal"] == 286 * 2
    assert subtotals[friend_peanut["user_id"]]["subtotal"] == 286 * 2
    assert g_data["total"] == 343 + 286 * 2 + 286 * 2
    assert g_data["item_count"] == 5

    # Only owner can preview/place the group cart; friends have empty own carts
    assert client.post("/api/orders/preview", json={}, headers=_auth(friend_jain["token"])).status_code == 400

    prev = client.post("/api/orders/preview", json={}, headers=_auth(owner["token"]))
    assert prev.status_code == 200
    cid = prev.json()["confirmation_id"]
    assert prev.json()["total"] == g_data["total"]

    # Meera removing her own item invalidates owner's preview!
    m_del = client.delete(f"/api/group/{code}/items/D0005", headers=_auth(friend_peanut["token"]))
    assert m_del.status_code == 200
    assert (
        client.post("/api/orders", json={"confirmation_id": cid}, headers=_auth(owner["token"])).status_code
        == 409
    )

    # Friend cannot use owner's confirmation ID
    prev2 = client.post("/api/orders/preview", json={}, headers=_auth(owner["token"])).json()
    assert (
        client.post(
            "/api/orders",
            json={"confirmation_id": prev2["confirmation_id"]},
            headers=_auth(friend_jain["token"]),
        ).status_code
        == 404
    )

    # Owner completes final deterministic confirmation
    placed = client.post(
        "/api/orders",
        json={"confirmation_id": prev2["confirmation_id"]},
        headers=_auth(owner["token"]),
    )
    assert placed.status_code == 201
    assert placed.json()["total"] == 343 + 286 * 2
