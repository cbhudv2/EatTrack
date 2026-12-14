import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
from aiogram.types import Update
from bson import ObjectId

from app.ai import AIUnavailable, CloudflareClient
from app.bot import authorized
from app.config import Settings
from app.journal import Journal


def settings():
    return Settings(
        _env_file=None,
        telegram_bot_token="123456:test-token",
        telegram_user_id=42,
        cloudflare_api_key="synthetic-token",
        cloudflare_account_id="a" * 32,
        mongodb_uri="mongodb://localhost:27017",
    )


def test_authorization_requires_matching_private_chat_and_sender():
    message = {
        "message_id": 1,
        "date": datetime.now(UTC),
        "chat": {"id": 42, "type": "private"},
        "from": {"id": 42, "is_bot": False, "first_name": "Owner"},
        "text": "eggs",
    }
    assert authorized(Update.model_validate({"update_id": 1, "message": message}), 42)
    message["from"]["id"] = 99
    assert not authorized(Update.model_validate({"update_id": 2, "message": message}), 42)
    message["from"]["id"] = 42
    message["chat"]["type"] = "group"
    assert not authorized(Update.model_validate({"update_id": 3, "message": message}), 42)


def test_failed_replacement_does_not_commit_or_clear_previous_meals():
    async def scenario():
        repository = AsyncMock()
        ai = AsyncMock()
        ai.extract.side_effect = AIUnavailable("provider_timeout")
        original_meals = [{"date": "2026-12-13", "items": [{"kcal": 500}]}]
        document = {
            "_id": ObjectId(),
            "revision": 1,
            "status": "logged",
            "meals": original_meals,
            "date_context": {"reference_date": "2026-12-13", "default_date": "2026-12-13"},
            "operation": {
                "message_id": 2,
                "text": "a smaller sandwich",
                "status": "pending",
                "english_description": "a smaller sandwich",
            },
        }
        repository.fail.return_value = document
        result = await Journal(settings(), repository, ai).process(document)
        assert result.kind == "failed"
        assert document["meals"] == original_meals
        repository.complete.assert_not_awaited()
        repository.fail.assert_awaited_once_with(document, "estimation_provider_timeout")
        ai.translate.assert_not_awaited()

    asyncio.run(scenario())


def test_cloudflare_uses_glm_json_without_thinking():
    async def scenario():
        def respond(request):
            payload = json.loads(request.content)
            assert payload["model"] == "@cf/zai-org/glm-4.7-flash"
            assert payload["chat_template_kwargs"]["enable_thinking"] is False
            assert payload["response_format"] == {"type": "json_object"}
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"kind":"other","meals":[]}'},
                        }
                    ]
                },
            )

        client = CloudflareClient(settings())
        await client.http.aclose()
        client.http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            assert (await client.extract("hello", {"reference_date": "2026-12-13"})).kind == "other"
        finally:
            await client.close()

    asyncio.run(scenario())
