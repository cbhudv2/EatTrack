import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId

from app.ai import AIUnavailable, CloudflareClient
from app.bot import confirmation, summary_text
from app.config import Settings
from app.exports import build_export
from app.journal import Journal
from app.models import Extraction, Translation, stored_meals, totals


def coffee(slot="snack", period="unknown"):
    return Extraction.model_validate(
        {
            "kind": "food",
            "meals": [
                {
                    "date": None,
                    "meal_slot": slot,
                    "meal_slot_basis": "explicit",
                    "consumption_time": period,
                    "consumption_time_basis": "unknown" if period == "unknown" else "explicit",
                    "tags": [],
                    "assumptions": ["Assumed one ~30ml espresso shot, ~63mg caffeine"],
                    "items": [
                        {
                            "name": "Espresso",
                            "portion": "1 shot (~30ml)",
                            "kcal": 3,
                            "protein_g": 0.1,
                            "carbs_g": 0.5,
                            "fat_g": 0,
                            "fiber_g": 0,
                            "sugar_g": 0,
                            "saturated_fat_g": 0,
                            "sodium_mg": 4,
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


CONTEXT = {"reference_date": "2026-12-14", "default_date": "2026-12-14"}


@pytest.mark.parametrize(
    ("slot", "expected"),
    [
        ("breakfast", "morning"),
        ("lunch", "midday"),
        ("dinner", "evening"),
        ("snack", "unknown"),
    ],
)
def test_meal_names_supply_approximate_times_only_when_needed(slot, expected):
    meal = stored_meals(coffee(slot), CONTEXT)[0]
    assert meal["consumption_time"] == expected
    assert meal["consumption_time_basis"] == ("unknown" if expected == "unknown" else "meal_slot")
    assert "late_meal" not in meal["tags"]


def test_explicit_time_overrides_meal_default_and_caffeine_is_visible():
    meals = stored_meals(coffee("breakfast", "late_night"), CONTEXT)
    meal = meals[0]
    assert meal["consumption_time"] == "late_night"
    assert meal["consumption_time_basis"] == "explicit"
    assert set(meal["tags"]) == {"coffee", "caffeine", "late_meal"}
    assert meal["items"][0]["tags"] == ["caffeine", "coffee"]
    assert "63mg caffeine" in confirmation({"meals": meals})


def test_assumed_ingredients_contribute_to_all_nutrient_totals():
    extraction = coffee()
    oil = (
        extraction.meals[0]
        .items[0]
        .model_copy(
            update={
                "name": "Assumed olive oil",
                "portion": "~5g consumed in cooking",
                "kcal": 45,
                "protein_g": 0,
                "carbs_g": 0,
                "fat_g": 5,
                "saturated_fat_g": 0.7,
                "sodium_mg": 0,
                "caffeine_mg": 0,
                "tags": [],
                "is_assumed": True,
            }
        )
    )
    extraction.meals[0].items.append(oil)
    meals = stored_meals(extraction, CONTEXT)
    total = totals(meals)
    assert (total["kcal"], total["fat_g"], total["saturated_fat_g"]) == (48, 5, 0.7)
    assert total["caffeine_mg"] == 63
    assert meals[0]["items"][1]["is_assumed"] is True


def test_legacy_export_does_not_turn_unestimated_nutrients_into_zero():
    log = {
        "_id": "old",
        "schema_version": 1,
        "status": "logged",
        "current_text": "coffee",
        "received_at": datetime(2026, 12, 14, tzinfo=UTC),
        "timezone": "Europe/Budapest",
        "estimator": {"prompt_version": 1},
        "meals": [
            {
                "date": "2026-12-14",
                "meal_slot": "breakfast",
                "tags": ["caffeine"],
                "items": [{"name": "Coffee", "kcal": 3, "protein_g": 0, "carbs_g": 0, "fat_g": 0}],
            }
        ],
    }
    day = build_export([log], "2026-12-14", "2026-12-14", "Europe/Budapest")["days"][0]
    assert day["totals"]["kcal"] == 3
    assert day["totals"]["caffeine_mg"] is None
    assert day["meals"][0]["items"][0]["sodium_mg"] is None
    assert day["meals"][0]["english_description"] is None
    assert day["meals"][0]["original_description"] == "coffee"
    assert day["meals"][0]["consumption_time"] == "unknown"
    assert "caffeine: unknown" in summary_text(day)
    mixed = totals(log["meals"] + stored_meals(coffee(), CONTEXT))
    assert mixed["kcal"] == 6
    assert mixed["caffeine_mg"] is None


def settings():
    return Settings(
        _env_file=None,
        telegram_bot_token="123456:synthetic",
        telegram_user_id=42,
        cloudflare_api_key="synthetic",
        cloudflare_account_id="a" * 32,
    )


def pending():
    return {
        "_id": ObjectId(),
        "revision": 1,
        "status": "logged",
        "meals": [{"old": True}],
        "original_description": "Previous description",
        "english_description": "Previous English",
        "date_context": CONTEXT,
        "operation": {"message_id": 2, "text": "Popodne sam popio kafu.", "status": "pending"},
    }


def test_translation_is_persisted_before_english_only_estimation():
    async def scenario():
        repository = AsyncMock()
        document = pending()
        english = "I had a coffee in the afternoon."
        events = []

        async def save_translation(source, translated, translator):
            assert translated == english
            assert source["english_description"] == "Previous English"
            translated_doc = deepcopy(source)
            translated_doc["operation"]["english_description"] = translated
            translated_doc["operation"]["translator"] = translator
            events.append("saved")
            return translated_doc

        repository.save_translation.side_effect = save_translation
        repository.complete.return_value = {"done": True}

        def respond(request):
            payload = json.loads(request.content)
            text = json.loads(payload["messages"][-1]["content"])["text"]
            if not events:
                assert text == document["operation"]["text"]
                events.append("translated")
                result = {"english_description": english}
            else:
                assert events == ["translated", "saved"]
                assert text == english
                assert document["operation"]["text"] not in request.content.decode()
                events.append("estimated")
                result = coffee(period="afternoon").model_dump()
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(result)},
                        }
                    ]
                },
            )

        client = CloudflareClient(settings())
        await client.http.aclose()
        client.http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            result = await Journal(settings(), repository, client).process(document)
        finally:
            await client.close()
        assert result.kind == "logged"
        assert events == ["translated", "saved", "estimated"]
        committed = repository.complete.call_args.args[0]
        assert committed["operation"]["english_description"] == english
        assert committed["operation"]["text"] == document["operation"]["text"]

    asyncio.run(scenario())


def test_retry_reuses_saved_translation_after_estimation_failure():
    async def scenario():
        repository, ai = AsyncMock(), AsyncMock()
        document = pending()
        english = "I had a coffee in the afternoon."
        ai.translate.return_value = Translation(english_description=english)
        translated_doc = deepcopy(document)
        translated_doc["operation"]["english_description"] = english
        repository.save_translation.return_value = translated_doc
        repository.fail.return_value = translated_doc
        ai.extract.side_effect = [AIUnavailable("provider_timeout"), coffee(period="afternoon")]
        journal = Journal(settings(), repository, ai)
        result = await journal.process(document)
        assert result.kind == "failed"
        assert translated_doc["english_description"] == "Previous English"
        repository.complete.assert_not_awaited()
        assert (await journal.process(translated_doc)).kind == "logged"
        ai.translate.assert_awaited_once()
        repository.save_translation.assert_awaited_once()
        assert ai.extract.call_args.args[0] == english

    asyncio.run(scenario())
