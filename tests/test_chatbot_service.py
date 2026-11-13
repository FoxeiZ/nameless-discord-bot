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

    data_uri = "data:image/gif;base64,AAAA"
    with (
        patch.object(service._images, "fetch", new_callable=AsyncMock, return_value=data_uri) as mock_fetch,
        patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create,
    ):
        mock_create.return_value = mock_response
        await service.generate_response(history, "Nameless")

        mock_fetch.assert_awaited_once_with("https://cdn.example/a.gif")
        sent = mock_create.call_args.kwargs["messages"]
        # the remote URL is replaced with the fetched base64 data URI
        assert sent[1]["content"][1]["image_url"]["url"] == data_uri


@pytest.mark.asyncio
async def test_generate_response_drops_unfetchable_image():
    service = ChatbotService()
    history: list[ChatTurn] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Alice: look"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/broken"}},
            ],
        }
    ]

    mock_choice = MagicMock()
    mock_choice.message.content = "ok"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with (
        patch.object(service._images, "fetch", new_callable=AsyncMock, return_value=None),
        patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create,
    ):
        mock_create.return_value = mock_response
        await service.generate_response(history, "Nameless")

        sent = mock_create.call_args.kwargs["messages"]
        # the image part is gone, the text part remains
        assert [part["type"] for part in sent[1]["content"]] == ["text"]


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


def test_system_prompt_uses_terse_time_metadata():
    service = ChatbotService(NamelessChatbotConfig())
    prompt = service._system_prompt("huahua")

    assert "Current time:" in prompt
    assert "time is not a conversation topic" in prompt
    assert "The current local time is" not in prompt


def test_system_prompt_keeps_the_ghosting_protection():
    """The short clock block must not drop the fix from CP-29."""
    service = ChatbotService(NamelessChatbotConfig())
    prompt = service._system_prompt("huahua")

    assert "ghosting" in prompt


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_forbid_persona_self_description(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "Never describe yourself or your persona" in prompt


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_forbid_unprompted_time_talk(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "are metadata" in prompt
    assert "directly asks" in prompt


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_cover_a_fresh_greeting(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "holds only a greeting" in prompt


def test_custom_system_prompt_bypasses_preset_rules():
    service = ChatbotService(NamelessChatbotConfig(system_prompt="be {bot_name} exactly"))
    prompt = service._system_prompt("huahua")

    assert prompt.startswith("be huahua exactly")
    assert "Never describe yourself or your persona" not in prompt
    assert "Current time:" in prompt
