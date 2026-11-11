from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from nameless.command.chatbot.service import ChatbotService


@pytest.mark.asyncio
async def test_generate_response_success():
    service = ChatbotService()

    mock_choice = MagicMock()
    mock_choice.message.content = "yeah that sounds right to me"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_response

        reply = await service.generate_response("Alice: hello", "Nameless")
        assert reply == "yeah that sounds right to me"
        mock_create.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_response_silent_token():
    service = ChatbotService()

    mock_choice = MagicMock()
    mock_choice.message.content = "[SILENT]"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_response

        reply = await service.generate_response("Alice: random background chatter", "Nameless")
        assert reply is None


@pytest.mark.asyncio
async def test_generate_response_error_handling():
    service = ChatbotService()

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.side_effect = RuntimeError("network connection failed")

        reply = await service.generate_response("Alice: hello", "Nameless")
        assert reply is None


@pytest.mark.asyncio
async def test_generate_response_empty_history():
    service = ChatbotService()
    reply = await service.generate_response("   ", "Nameless")
    assert reply is None
