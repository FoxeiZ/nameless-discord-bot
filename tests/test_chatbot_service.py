from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from nameless.command.chatbot.personas import PERSONAS, resolve_system_prompt
from nameless.command.chatbot.service import ChatbotService
from nameless.config import NamelessChatbotConfig

if TYPE_CHECKING:
    from nameless.command.chatbot.models import ChatTurn


@pytest.mark.asyncio
async def test_generate_response_success():
    service = ChatbotService()

    mock_choice = MagicMock()
    mock_choice.message.content = "yeah that sounds right to me"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    history: list[ChatTurn] = [{"role": "user", "content": "Alice: hello"}]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_response

        reply = await service.generate_response(history, "Nameless")
        assert reply == "yeah that sounds right to me"
        mock_create.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_response_builds_roles():
    service = ChatbotService()
    history: list[ChatTurn] = [
        {"role": "user", "content": "Alice: hello"},
        {"role": "assistant", "content": "hey"},
        {"role": "user", "content": "Alice: what's up"},
    ]

    mock_choice = MagicMock()
    mock_choice.message.content = "not much"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_response
        await service.generate_response(history, "Nameless")

        sent = mock_create.call_args.kwargs["messages"]
        assert sent[0]["role"] == "system"
        assert [m["role"] for m in sent[1:]] == ["user", "assistant", "user"]


@pytest.mark.asyncio
async def test_generate_response_forwards_multimodal_content():
    service = ChatbotService()
    history: list[ChatTurn] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Alice: look"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/a.gif"}},
            ],
        }
    ]

    mock_choice = MagicMock()
    mock_choice.message.content = "nice one"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_response
        await service.generate_response(history, "Nameless")

        sent = mock_create.call_args.kwargs["messages"]
        assert sent[1]["content"][1]["image_url"]["url"] == "https://cdn.example/a.gif"


@pytest.mark.asyncio
async def test_generate_response_silent_token():
    service = ChatbotService()

    mock_choice = MagicMock()
    mock_choice.message.content = "[SILENT]"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    history: list[ChatTurn] = [{"role": "user", "content": "Alice: random background chatter"}]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_response

        reply = await service.generate_response(history, "Nameless")
        assert reply is None


@pytest.mark.asyncio
async def test_generate_response_error_handling():
    service = ChatbotService()

    history: list[ChatTurn] = [{"role": "user", "content": "Alice: hello"}]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.side_effect = RuntimeError("network connection failed")

        reply = await service.generate_response(history, "Nameless")
        assert reply is None


@pytest.mark.asyncio
async def test_generate_response_empty_history():
    service = ChatbotService()
    reply = await service.generate_response([], "Nameless")
    assert reply is None


def test_resolve_system_prompt_custom_override():
    config = NamelessChatbotConfig(persona="gremlin", system_prompt="be {bot_name} exactly")
    assert resolve_system_prompt(config, "huahua") == "be huahua exactly"


def test_resolve_system_prompt_preset_and_fallback():
    gremlin = resolve_system_prompt(NamelessChatbotConfig(persona="gremlin"), "huahua")
    assert "huahua" in gremlin
    assert gremlin == PERSONAS["gremlin"].format(bot_name="huahua")

    unknown = resolve_system_prompt(NamelessChatbotConfig(persona="not-a-real-persona"), "huahua")
    assert unknown == PERSONAS["gremlin"].format(bot_name="huahua")
