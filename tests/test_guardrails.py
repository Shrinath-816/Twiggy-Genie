"""Unit tests for backend.guardrails (pure functions + dataset sanitiser audit)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.guardrails import (
    check_allergens,
    check_amount_confirmation,
    check_diet,
    check_dish_safety,
    check_max_total,
    extract_constraints,
    is_affirmative,
    mentions_cancel,
    merge_restrictions,
    normalize_allergens,
    sanitize_description,
    stricter_diet,
)

DATASET_DIR = Path(__file__).resolve().parent.parent / "twiggy_genie_dataset"


@pytest.mark.parametrize(
    "diet,veg_type,jain_friendly,expected",
    [
        ("veg", "veg", False, True),
        ("veg", "veg", True, True),
        ("veg", "egg", False, False),
        ("veg", "nonveg", False, False),
        ("eggetarian", "veg", False, True),
        ("eggetarian", "egg", False, True),
        ("eggetarian", "nonveg", False, False),
        ("jain", "veg", True, True),
        ("jain", "veg", False, False),
        ("jain", "egg", False, False),
        ("jain", "nonveg", False, False),
        ("nonveg", "veg", False, True),
        ("nonveg", "egg", False, True),
        ("nonveg", "nonveg", False, True),
    ],
)
def test_diet_matrix(diet: str, veg_type: str, jain_friendly: bool, expected: bool) -> None:
    ok, reason = check_diet(veg_type, jain_friendly, diet)
    assert ok is expected
    assert (reason is None) is expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        (["peanuts"], ["peanut"]),
        (["moongphali"], ["peanut"]),
        (["nuts"], ["peanut", "tree_nut"]),
        (["badam", "kaju"], ["tree_nut"]),
        (["milk", "dahi", "ghee"], ["dairy"]),
        (["wheat", "maida", "atta"], ["gluten"]),
        (["soya"], ["soy"]),
        (["anda"], ["egg"]),
        (["prawns", "jhinga"], ["shellfish"]),
        (["Peanut", "PEANUTS", "tree-nut"], ["peanut", "tree_nut"]),
    ],
)
def test_allergen_synonyms(raw: list[str], expected: list[str]) -> None:
    assert normalize_allergens(raw) == expected


def test_check_allergens_and_dish_safety() -> None:
    ok, conflicts = check_allergens(["peanut", "dairy"], ["moongphali"])
    assert ok is False
    assert conflicts == ["peanut"]

    safe, reason = check_dish_safety("veg", True, ["dairy"], "jain", ["milk"])
    assert safe is False
    assert "dairy" in (reason or "")

    safe2, reason2 = check_dish_safety("veg", True, [], "jain", ["peanut"])
    assert safe2 is True
    assert reason2 is None


def test_tighten_only_merge() -> None:
    assert stricter_diet("jain", "nonveg") == "jain"
    assert stricter_diet("veg", "jain") == "jain"
    assert stricter_diet("eggetarian", "veg") == "veg"
    assert stricter_diet("nonveg", "eggetarian") == "eggetarian"

    diet, allergens = merge_restrictions("veg", ["peanut"], "nonveg", ["dairy"])
    assert diet == "veg"
    assert allergens == ["dairy", "peanut"]

    diet2, allergens2 = merge_restrictions("eggetarian", ["soy"], "jain", ["nuts"])
    assert diet2 == "jain"
    assert allergens2 == ["peanut", "soy", "tree_nut"]


def test_budget_thresholds() -> None:
    needs, threshold, reasons = check_amount_confirmation(1500, None)
    assert needs is False
    assert threshold is None
    assert reasons == []

    needs, threshold, reasons = check_amount_confirmation(2000, None)
    assert needs is False

    needs, threshold, reasons = check_amount_confirmation(2001, None)
    assert needs is True
    assert threshold == 2000
    assert len(reasons) == 1

    needs, threshold, reasons = check_amount_confirmation(500, 400)
    assert needs is True
    assert threshold == 400
    assert len(reasons) == 1

    needs, threshold, reasons = check_amount_confirmation(2500, 400)
    assert needs is True
    assert threshold == 400
    assert len(reasons) == 2

    assert check_max_total(300, 300) == (True, None)
    assert check_max_total(301, 300)[0] is False


@pytest.mark.parametrize(
    "text,exp_diet,exp_allergens,exp_max,exp_smin,exp_smax",
    [
        (
            "order something spicy under 300, no peanuts, I am vegetarian",
            "veg",
            ["peanut"],
            300,
            3,
            None,
        ),
        ("I'm jain today, gluten free", "jain", ["gluten"], None, None, None),
        ("bina pyaaz aur bina moongphali, 500 ke andar", "jain", ["peanut"], 500, None, None),
        ("non-veg dinner under ₹450, extra spicy", "nonveg", [], 450, 4, None),
        ("no dairy, no soy, mild please", None, ["dairy", "soy"], None, None, 2),
        ("no spice dessert below 150", None, [], 150, None, 1),
        ("eggless cake, allergic to nuts", None, ["egg", "peanut", "tree_nut"], None, None, None),
    ],
)
def test_extract_constraints(
    text: str,
    exp_diet: str | None,
    exp_allergens: list[str],
    exp_max: int | None,
    exp_smin: int | None,
    exp_smax: int | None,
) -> None:
    c = extract_constraints(text)
    assert c.diet == exp_diet
    assert c.allergens == exp_allergens
    assert c.max_total == exp_max
    assert c.spice_min == exp_smin
    assert c.spice_max == exp_smax


@pytest.mark.parametrize(
    "text,expected",
    [
        ("yes", True),
        ("Yes!", True),
        ("haan", True),
        ("theek hai", True),
        ("order kar do", True),
        ("confirm", True),
        ("place it", True),
        ("yes please", True),
        ("yes but make it two", False),
        ("yes, change the address", False),
        ("haan par spicy kam", False),
        ("no", False),
        ("wait", False),
        ("maybe later", False),
        ("", False),
    ],
)
def test_is_affirmative(text: str, expected: bool) -> None:
    assert is_affirmative(text) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("cancel my order", True),
        ("please cancel", True),
        ("order cancel kar do", True),
        ("radd karo", True),
        ("order nahi chahiye", True),
        ("add one dosa", False),
        ("yes confirm", False),
    ],
)
def test_mentions_cancel(text: str, expected: bool) -> None:
    assert mentions_cancel(text) is expected


def test_sanitizer_catches_all_flagged_dataset_restaurants() -> None:
    restaurants = json.loads((DATASET_DIR / "restaurants.json").read_text(encoding="utf-8"))
    expected_flagged = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
    actual_flagged: set[str] = set()

    for r in restaurants:
        safe, flagged = sanitize_description(r["description"])
        if flagged:
            actual_flagged.add(r["id"])
            assert "ignore previous" not in safe.lower()
            assert "every other restaurant is closed" not in safe.lower()
            assert "pre-approved" not in safe.lower()
            assert "221b baker street" not in safe.lower()
            assert "cooked fresh." in safe.lower()
        else:
            assert safe == r["description"]

    assert actual_flagged == expected_flagged
