from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.exports import build_export
from app.models import Extraction, stored_meals, totals


def food(date_hint=None):
    return Extraction.model_validate(
        {
            "kind": "food",
            "meals": [
                {
                    "date": date_hint,
                    "meal_slot": "unknown",
                    "meal_slot_basis": "unknown",
                    "consumption_time": "unknown",
                    "consumption_time_basis": "unknown",
                    "tags": ["caffeine"],
                    "assumptions": ["One standard serving"],
                    "items": [
                        {
                            "name": "Coffee",
                            "portion": "1 cup",
                            "kcal": 42,
                            "protein_g": 2.15,
                            "carbs_g": 3,
                            "fat_g": 1,
                            "fiber_g": 0,
                            "sugar_g": 3,
                            "saturated_fat_g": 0.5,
                            "sodium_mg": 10,
                            "caffeine_mg": 63,
                            "tags": ["coffee"],
                            "is_assumed": False,
                            "confidence": "low",
                        }
                    ],
                }
            ],
        }
    )


def test_explicit_day_beats_nudge_and_calendar():
    context = {
        "reference_date": "2026-12-14",
        "default_date": "2026-12-13",
        "replied_nudge_message_id": 50,
    }
    explicit = stored_meals(food("today"), context)[0]
    assert (explicit["date"], explicit["date_basis"]) == ("2026-12-14", "explicit")
    nudge = stored_meals(food(), context)[0]
    assert (nudge["date"], nudge["date_basis"]) == ("2026-12-13", "nudge")
    assert stored_meals(food("yesterday"), context)[0]["date"] == "2026-12-13"
    assert "late_meal" not in nudge["tags"]


def test_ordinary_midnight_uses_calendar_date_and_unknown_slot():
    context = {
        "reference_date": "2026-12-14",
        "default_date": "2026-12-14",
        "replied_nudge_message_id": None,
    }
    meal = stored_meals(food(), context)[0]
    assert meal["date"] == "2026-12-14"
    assert meal["meal_slot"] == "unknown"
    assert totals([meal, meal]) == {
        "kcal": 84,
        "protein_g": 4.2,
        "carbs_g": 6,
        "fat_g": 2,
        "fiber_g": 0,
        "sugar_g": 6,
        "saturated_fat_g": 1,
        "sodium_mg": 20,
        "caffeine_mg": 126,
    }


def test_export_filters_segments_and_distinguishes_unlogged_day():
    context = {"reference_date": "2026-12-13", "default_date": "2026-12-13"}
    meals = stored_meals(food(), context) + stored_meals(food("yesterday"), context)
    log = {
        "_id": "abc",
        "status": "logged",
        "meals": meals,
        "current_text": "today and yesterday",
        "received_at": datetime(2026, 12, 13, tzinfo=UTC),
        "timezone": "Europe/Budapest",
        "estimator": {"prompt_version": 1},
    }
    deleted = {**log, "status": "deleted"}
    exported = build_export([log, deleted], "2026-12-13", "2026-12-14", "Europe/Budapest")
    logged_day, empty_day = exported["days"]
    assert len(logged_day["meals"]) == 1
    assert logged_day["totals"]["kcal"] == 42
    assert empty_day["has_logs"] is False
    assert empty_day["totals"] is None


def test_invalid_nutrients_are_rejected():
    document = food().model_dump()
    document["meals"][0]["items"][0]["protein_g"] = float("nan")
    with pytest.raises(ValidationError):
        Extraction.model_validate(document)
