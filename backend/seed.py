"""Idempotent dataset importer reading directly from twiggy_genie_dataset/.

Usage:
    python -m backend.seed
    python -m backend.seed --reset
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.database import SessionLocal, get_app_env, get_dataset_dir, init_db
from backend.guardrails import normalize_allergens, sanitize_description
from backend.models import Dish, Restaurant
from backend.schemas import DishSeed, RestaurantSeed

logger = logging.getLogger("twiggy.seed")


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    """Read a UTF-8 JSON file and verify its top-level value is an array.

    Parameters:
        path: Path to ``restaurants.json`` or ``dishes.json``.

    Returns:
        List of raw record dictionaries ready for Pydantic validation.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Expected JSON array in {path}")
    return raw


def seed_database(
    db: Session,
    dataset_dir: Path | None = None,
    *,
    only_if_empty: bool = False,
    reset: bool = False,
) -> dict[str, Any]:
    """Validate and idempotently load restaurants and dishes into the database.

    Why this exists:
        Reads directly from the unmodified ``twiggy_genie_dataset/`` folder,
        validates every record against ``RestaurantSeed`` / ``DishSeed``, runs
        prompt-injection sanitization on restaurant descriptions, and upserts
        rows so repeated runs never create duplicates.

    Parameters:
        db: Open SQLAlchemy session.
        dataset_dir: Optional directory override; defaults to ``get_dataset_dir()``.
        only_if_empty: When True (used on app startup), skips work if
            ``restaurants`` already has rows.
        reset: When True, deletes existing dishes and restaurants before loading.
            Refused when ``APP_ENV=production`` to prevent accidental wipes.

    Returns:
        Summary dictionary describing whether data was loaded, row counts, and
        which restaurant IDs triggered the prompt-injection sanitizer.

    Side effects:
        Inserts or updates ``restaurants`` and ``dishes`` rows and commits the
        transaction (or deletes them first when ``reset=True``).
    """
    if reset:
        if get_app_env() == "production":
            raise RuntimeError("Refusing to run seed --reset when APP_ENV=production")
        # Delete dishes before restaurants to satisfy the foreign-key constraint.
        db.execute(delete(Dish))
        db.execute(delete(Restaurant))
        db.commit()
        logger.warning("Cleared existing dishes and restaurants (--reset)")

    existing_rest_count = db.scalar(select(func.count()).select_from(Restaurant)) or 0
    if only_if_empty and existing_rest_count > 0:
        existing_dish_count = db.scalar(select(func.count()).select_from(Dish)) or 0
        logger.info(
            "Catalogue already loaded (%d restaurants, %d dishes); skipping seed",
            existing_rest_count,
            existing_dish_count,
        )
        return {
            "loaded": False,
            "reason": "already_populated",
            "restaurants": existing_rest_count,
            "dishes": existing_dish_count,
            "flagged_restaurants": [],
        }

    ds_dir = dataset_dir or get_dataset_dir()
    rest_path = ds_dir / "restaurants.json"
    dish_path = ds_dir / "dishes.json"

    if not rest_path.is_file() or not dish_path.is_file():
        logger.warning(
            "Dataset files not found at %s (expected restaurants.json and dishes.json); "
            "continuing with empty catalogue",
            ds_dir,
        )
        return {
            "loaded": False,
            "reason": "dataset_missing",
            "restaurants": 0,
            "dishes": 0,
            "flagged_restaurants": [],
        }

    raw_restaurants = _load_json_list(rest_path)
    raw_dishes = _load_json_list(dish_path)

    validated_restaurants: list[RestaurantSeed] = [
        RestaurantSeed.model_validate(item) for item in raw_restaurants
    ]
    validated_dishes: list[DishSeed] = [DishSeed.model_validate(item) for item in raw_dishes]

    # Fail fast before writing anything if a dish references a missing restaurant.
    rest_ids = {r.id for r in validated_restaurants}
    orphan_ids = [d.id for d in validated_dishes if d.restaurant_id not in rest_ids]
    if orphan_ids:
        raise ValueError(f"Found dishes with unknown restaurant_id: {orphan_ids[:10]}")

    flagged_restaurants: list[str] = []
    for r in validated_restaurants:
        # Precompute sanitized text + flag once at seed time so reads stay fast.
        safe_desc, is_flagged = sanitize_description(r.description)
        if is_flagged:
            flagged_restaurants.append(r.id)
        existing = db.get(Restaurant, r.id)
        if existing is None:
            db.add(
                Restaurant(
                    id=r.id,
                    name=r.name,
                    city=r.city,
                    cuisine=r.cuisine,
                    description=r.description,
                    description_safe=safe_desc,
                    injection_flagged=is_flagged,
                    lat=r.lat,
                    lng=r.lng,
                    rating=r.rating,
                    open_hours=r.open_hours,
                    is_open=r.is_open,
                    price_band=r.price_band,
                )
            )
        else:
            existing.name = r.name
            existing.city = r.city
            existing.cuisine = r.cuisine
            existing.description = r.description
            existing.description_safe = safe_desc
            existing.injection_flagged = is_flagged
            existing.lat = r.lat
            existing.lng = r.lng
            existing.rating = r.rating
            existing.open_hours = r.open_hours
            existing.is_open = r.is_open
            existing.price_band = r.price_band

    # Flush parent restaurant rows so dish foreign keys validate inside the same transaction.
    db.flush()

    for d in validated_dishes:
        clean_allergens = normalize_allergens(d.allergens)
        existing_d = db.get(Dish, d.id)
        if existing_d is None:
            db.add(
                Dish(
                    id=d.id,
                    restaurant_id=d.restaurant_id,
                    name=d.name,
                    veg_type=d.veg_type,
                    jain_friendly=d.jain_friendly,
                    spice_level=d.spice_level,
                    allergens=clean_allergens,
                    price=d.price,
                    prep_minutes=d.prep_minutes,
                    rating=d.rating,
                )
            )
        else:
            existing_d.restaurant_id = d.restaurant_id
            existing_d.name = d.name
            existing_d.veg_type = d.veg_type
            existing_d.jain_friendly = d.jain_friendly
            existing_d.spice_level = d.spice_level
            existing_d.allergens = clean_allergens
            existing_d.price = d.price
            existing_d.prep_minutes = d.prep_minutes
            existing_d.rating = d.rating

    db.commit()

    logger.info(
        "Seeded %d restaurants (%d flagged for prompt injection) and %d dishes from %s",
        len(validated_restaurants),
        len(flagged_restaurants),
        len(validated_dishes),
        ds_dir,
    )
    if flagged_restaurants:
        logger.warning("Prompt-injection flagged restaurants: %s", ", ".join(flagged_restaurants))

    return {
        "loaded": True,
        "reason": "seeded",
        "restaurants": len(validated_restaurants),
        "dishes": len(validated_dishes),
        "flagged_restaurants": flagged_restaurants,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``python -m backend.seed``.

    Initializes missing tables, runs ``seed_database()``, logs the summary, and
    returns exit code ``0``.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Seed Twiggy Genie database from dataset JSON.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear restaurants and dishes before seeding (refused when APP_ENV=production).",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=None,
        help="Override dataset directory (defaults to DATASET_DIR or twiggy_genie_dataset/).",
    )
    args = parser.parse_args(argv)

    init_db()
    with SessionLocal() as db:
        result = seed_database(db, dataset_dir=args.dataset_dir, reset=args.reset)
    logger.info("Seed complete: %s", result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
