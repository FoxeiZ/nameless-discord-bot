from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from nameless.command.chatbot.personas import PERSONAS, resolve_system_prompt
from nameless.command.chatbot.search import SearchChain, build_search_chain
from nameless.command.chatbot.service import (
    ChatbotService,
    _backoff_delay,
    _parse_duration,
    _retry_after_seconds,
    _sanitize_emojis,
)
from nameless.command.chatbot.tools import ToolSpec, build_tool_registry
from nameless.config import (
    NamelessChatbotApiConfig,
    NamelessChatbotConfig,
    NamelessChatbotPacingConfig,
    NamelessChatbotRepeatConfig,
    NamelessChatbotRetryConfig,
    NamelessChatbotToolsConfig,
    NamelessChatbotToolsSearchConfig,
)
from openai import APIConnectionError, APIStatusError, Timeout
from openai.types.chat.chat_completion_message_function_tool_call import (
    ChatCompletionMessageFunctionToolCall,
    Function,
)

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
        assert reply is not None
        assert reply.text == "yeah that sounds right to me"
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
async def test_generate_response_sends_an_assistant_turn_as_plain_text():
    """An assistant turn must be text: the SDK does not accept image parts for it.

    The bot never buffers an image on its own reply, so this asserts the invariant holds
    even if a caller hands over a multimodal assistant turn.
    """
    service = ChatbotService()
    history: list[ChatTurn] = [
        {"role": "user", "content": "Alice: look"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "I see a cat"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/a.gif"}},
            ],
        },
    ]

    mock_choice = MagicMock()
    mock_choice.message.content = "nice one"
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]

    with (
        patch.object(service._images, "fetch", new_callable=AsyncMock, return_value="data:image/gif;base64,AAAA"),
        patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create,
    ):
        mock_create.return_value = mock_response
        await service.generate_response(history, "Nameless")

        sent = mock_create.call_args.kwargs["messages"]
        assistant = next(m for m in sent if m["role"] == "assistant")
        assert isinstance(assistant["content"], str)
        assert assistant["content"] == "I see a cat"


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


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_handle_a_bare_ping_without_a_void_line(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "bare ping" in prompt
    assert "Do not claim the channel is empty" in prompt


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_forbid_extending_the_same_bit(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "Do not extend a joke or a comparison twice" in prompt


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_forbid_emoji_spam(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "Keep emoji use minimal and sparing" in prompt
    assert "skull emoji" in prompt


@pytest.mark.parametrize("persona", sorted(PERSONAS))
def test_shared_rules_require_grounding_and_direct_answers(persona: str):
    prompt = resolve_system_prompt(NamelessChatbotConfig(persona=persona), "huahua")
    assert "Never invent fake plans" in prompt
    assert "question directly" in prompt


def test_custom_system_prompt_bypasses_preset_rules():
    service = ChatbotService(NamelessChatbotConfig(system_prompt="be {bot_name} exactly"))
    prompt = service._system_prompt("huahua")

    assert prompt.startswith("be huahua exactly")
    assert "Never describe yourself or your persona" not in prompt
    assert "Current time:" in prompt


_TEMPLATE_A = (
    "the parrot keeps stealing my headset. i am drafting a formal complaint to the parrot union. "
    '"dear union, your member has committed audio crimes."'
)
_TEMPLATE_B = (
    "the parrot is eyeing my snack drawer. i am filing a second complaint with the same union. "
    '"dear union, your member has escalated to snack crimes."'
)


def test_structural_repeat_flags_a_reused_template():
    """Same joke template, different nouns, low lexical similarity."""
    service = ChatbotService()

    assert service._is_repeat(_TEMPLATE_B, _TEMPLATE_A, 0.85) is False
    assert service._is_structural_repeat(_TEMPLATE_B, _TEMPLATE_A, 0.3) is True


def test_structural_repeat_flags_an_identical_opening():
    """An identical opener is caught even when overall word overlap stays low."""
    service = ChatbotService()
    first = "gamenight starts at eight and i cannot cope with all of this nonsense today"
    second = "gamenight starts at eight so here is a completely different sentence about weather"

    assert service._is_structural_repeat(second, first, 0.5) is True


def test_structural_repeat_ignores_unrelated_replies():
    service = ChatbotService()

    assert service._is_structural_repeat("anyway what does everyone want for lunch", _TEMPLATE_A, 0.3) is False
    assert (
        service._is_structural_repeat(
            "the weather is miserable today so i might stay inside and play games",
            _TEMPLATE_A,
            0.3,
        )
        is False
    )


def test_structural_repeat_ignores_short_replies():
    service = ChatbotService()

    assert service._is_structural_repeat("yeah same", _TEMPLATE_A, 0.3) is False


_LOOP_A = (
    "the office kettle is the most ancient artifact we own, obviously\n"
    "you're like a laminated safety poster in a break room\n"
    "i fear you now"
)
_LOOP_B = (
    "laminated is the final boss of workplace decor, you just unlocked the true ending\n"
    "i will go stare at the poster out of respect"
)


def _loop_history(*, user_line: str = "Alex: thats true") -> list[ChatTurn]:
    return [
        {"role": "user", "content": "Alex: everything about me just screams ordinary"},
        {"role": "assistant", "content": _LOOP_A},
        {"role": "user", "content": user_line},
        {"role": "assistant", "content": _LOOP_B},
        {"role": "user", "content": user_line},
    ]


def test_a_loop_is_two_assistant_turns_on_the_same_bot_invented_bit():
    service = ChatbotService()

    assert service._find_loop(_loop_history()) is True


def test_a_shared_word_the_user_introduced_is_not_a_loop():
    service = ChatbotService()

    history = _loop_history(user_line="Alex: the laminated poster is fine actually")

    assert service._find_loop(history) is False


def test_unrelated_assistant_turns_are_not_a_loop():
    service = ChatbotService()

    history: list[ChatTurn] = [
        {"role": "user", "content": "Alex: hi"},
        {"role": "assistant", "content": "the office kettle is ancient, obviously"},
        {"role": "user", "content": "Alex: ok"},
        {"role": "assistant", "content": "anyway the bus was late again this morning"},
        {"role": "user", "content": "Alex: sure"},
    ]

    assert service._find_loop(history) is False


def test_short_assistant_turns_cannot_be_a_loop():
    service = ChatbotService()

    history: list[ChatTurn] = [
        {"role": "assistant", "content": "yep"},
        {"role": "user", "content": "Alex: sure"},
        {"role": "assistant", "content": "yep"},
    ]

    assert service._find_loop(history) is False


def test_the_loop_check_can_be_disabled():
    service = ChatbotService(
        NamelessChatbotConfig(repeat=NamelessChatbotRepeatConfig(loop_shared_words=0))
    )

    assert service._find_loop(_loop_history()) is False


@pytest.mark.asyncio
async def test_a_loop_adds_one_request_only_check_to_the_conversation():
    service = ChatbotService()

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response("anyway, what's for dinner")],
    ) as mock_create:
        await service.generate_response(_loop_history(), "huahua")

    messages = mock_create.call_args.kwargs["messages"]
    assert messages[-1]["role"] == "user"
    assert "Conversation check" in messages[-1]["content"]
    assert "Conversation check" not in messages[0]["content"]


@pytest.mark.asyncio
async def test_a_normal_conversation_gets_no_loop_check():
    service = ChatbotService()

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response("yeah")],
    ) as mock_create:
        await service.generate_response(
            [
                {"role": "user", "content": "Alex: hi"},
                {"role": "assistant", "content": "hey"},
                {"role": "user", "content": "Alex: whats up"},
            ],
            "huahua",
        )

    messages = mock_create.call_args.kwargs["messages"]
    assert not any("Conversation check" in str(message.get("content", "")) for message in messages)


@pytest.mark.asyncio
async def test_generate_response_retries_a_structural_repeat():
    service = ChatbotService()

    history: list[ChatTurn] = [
        {"role": "user", "content": "Alex: the robot wants a hat"},
        {"role": "assistant", "content": _TEMPLATE_A},
        {"role": "user", "content": "Alex: i think that is pretty funny"},
    ]

    first_choice = MagicMock()
    first_choice.message.content = _TEMPLATE_B
    first_response = MagicMock()
    first_response.choices = [first_choice]

    second_choice = MagicMock()
    second_choice.message.content = "anyway, what's for dinner"
    second_response = MagicMock()
    second_response.choices = [second_choice]

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[first_response, second_response],
    ) as mock_create:
        reply = await service.generate_response(history, "huahua")

    assert reply is not None
    assert reply.text == "anyway, what's for dinner"
    assert mock_create.await_count == 2


@pytest.mark.asyncio
async def test_generate_response_forwards_repetition_penalties():
    service = ChatbotService(
        NamelessChatbotConfig(
            repeat=NamelessChatbotRepeatConfig(frequency_penalty=0.4, presence_penalty=0.2)
        )
    )

    choice = MagicMock()
    choice.message.content = "hello there"
    response = MagicMock()
    response.choices = [choice]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = response
        await service.generate_response([{"role": "user", "content": "Alice: hi"}], "Nameless")

    assert mock_create.call_args.kwargs["frequency_penalty"] == 0.4
    assert mock_create.call_args.kwargs["presence_penalty"] == 0.2


@pytest.mark.asyncio
async def test_generate_response_compares_against_recent_turns_not_only_the_last():
    service = ChatbotService(NamelessChatbotConfig(repeat=NamelessChatbotRepeatConfig(repeat_context_turns=3)))
    history: list[ChatTurn] = [
        {"role": "assistant", "content": _TEMPLATE_A},
        {"role": "user", "content": "Alex: unrelated"},
        {"role": "assistant", "content": "anyway what is for dinner"},
        {"role": "user", "content": "Alex: and now"},
    ]

    choice = MagicMock()
    choice.message.content = _TEMPLATE_B
    response = MagicMock()
    response.choices = [choice]

    with patch.object(service._client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = response
        reply = await service.generate_response(history, "huahua")

    # the immediate previous turn is unrelated, but the template two turns back triggers a retry
    assert mock_create.await_count == 2
    # both the retry and the first attempt returned the repeat, so it is suppressed
    assert reply is None


def _text_response(text: str, finish_reason: str = "stop") -> MagicMock:
    message = MagicMock()
    message.content = text
    message.tool_calls = None
    return _wrap(message, finish_reason)


def _tool_response(
    *calls: tuple[str, str],
    content: str | None = None,
    finish_reason: str = "tool_calls",
) -> MagicMock:
    tool_calls = [
        ChatCompletionMessageFunctionToolCall(
            id=f"call_{index}",
            type="function",
            function=Function(name=name, arguments=arguments),
        )
        for index, (name, arguments) in enumerate(calls)
    ]
    message = MagicMock()
    message.content = content
    message.tool_calls = tool_calls
    return _wrap(message, finish_reason)


def _wrap(message: MagicMock, finish_reason: str) -> MagicMock:
    choice = MagicMock()
    choice.message = message
    choice.finish_reason = finish_reason
    response = MagicMock()
    response.choices = [choice]
    return response


def _service_with_tools(
    handler: AsyncMock,
    *,
    announce: bool = True,
    max_rounds: int = 3,
    max_reply_chars: int = 600,
    announce_tools: bool = True,
    timeout_seconds: float = 10.0,
) -> ChatbotService:
    config = NamelessChatbotConfig(
        pacing=NamelessChatbotPacingConfig(max_reply_chars=max_reply_chars),
        tools=NamelessChatbotToolsConfig(
            enabled=True,
            max_rounds=max_rounds,
            announce_tools=announce_tools,
            timeout_seconds=timeout_seconds,
        ),
    )
    service = ChatbotService(config)
    service._tools = {
        "web_search": ToolSpec(
            name="web_search",
            description="d",
            parameters={},
            handler=handler,
            announce=announce,
        )
    }
    return service


def _sent_messages(mock_create: AsyncMock, index: int = -1) -> list[dict[str, object]]:
    return mock_create.call_args_list[index].kwargs["messages"]


@pytest.mark.asyncio
async def test_tool_call_yields_a_tool_message_and_a_final_answer():
    handler = AsyncMock(return_value="RESULT: 2.6.3")
    service = _service_with_tools(handler)
    history: list[ChatTurn] = [{"role": "user", "content": "Alice: latest discord.py?"}]

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", '{"query": "discord.py"}'), content=None),
            _text_response("it's 2.6.3 i think"),
        ],
    ) as mock_create:
        reply = await service.generate_response(history, "huahua")

    assert reply is not None
    assert reply.text == "it's 2.6.3 i think"
    handler.assert_awaited_once_with({"query": "discord.py"}, None)

    followup = _sent_messages(mock_create)
    tool_messages = [m for m in followup if m["role"] == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["tool_call_id"] == "call_0"
    assert tool_messages[0]["content"] == "RESULT: 2.6.3"
    # the assistant tool-call turn is echoed back verbatim, content None included
    assistant = [m for m in followup if m["role"] == "assistant"]
    assert assistant[0]["content"] is None


@pytest.mark.asyncio
async def test_a_none_content_tool_call_is_not_treated_as_silent():
    """The most likely regression: an empty tool-call message must not be discarded."""
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_tool_response(("web_search", "{}"), content=None), _text_response("found it")],
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == "found it"


@pytest.mark.asyncio
async def test_parallel_calls_yield_one_tool_message_each():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", '{"query": "a"}'), ("web_search", '{"query": "b"}')),
            _text_response("both done"),
        ],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: two things"}], "huahua")

    assert reply is not None
    assert handler.await_count == 2
    tool_messages = [m for m in _sent_messages(mock_create) if m["role"] == "tool"]
    assert len(tool_messages) == 2
    assert {m["tool_call_id"] for m in tool_messages} == {"call_0", "call_1"}


@pytest.mark.asyncio
async def test_max_round_stop_sends_the_final_request_without_tools():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, max_rounds=1)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}")),
            _text_response("forced answer"),
        ],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == "forced answer"
    assert "tools" in mock_create.call_args_list[0].kwargs
    assert "tools" not in mock_create.call_args_list[-1].kwargs


@pytest.mark.asyncio
async def test_unknown_tool_name_returns_an_error_string_to_the_model():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("mystery_tool", "{}")),
            _text_response("dunno that one"),
        ],
    ) as mock_create:
        await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    tool_message = next(m for m in _sent_messages(mock_create) if m["role"] == "tool")
    assert "ERROR: unknown tool mystery_tool" in str(tool_message["content"])
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_tool_timeout_becomes_an_error_string():
    async def slow(arguments: dict[str, object]) -> str:
        await asyncio.sleep(1.0)
        return "too late"

    service = _service_with_tools(AsyncMock(side_effect=slow), timeout_seconds=0.01)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}")),
            _text_response("search died"),
        ],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    tool_message = next(m for m in _sent_messages(mock_create) if m["role"] == "tool")
    assert "ERROR" in str(tool_message["content"])


@pytest.mark.asyncio
async def test_length_guard_retries_once_and_accepts_the_shorter_reply():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, max_reply_chars=20)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _text_response("x" * 100),
            _text_response("short now"),
        ],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == "short now"
    assert mock_create.await_count == 2


@pytest.mark.asyncio
async def test_length_guard_accepts_a_still_long_second_reply():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, max_reply_chars=20)

    too_long = "y" * 100
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response(too_long), _text_response(too_long)],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == too_long
    assert mock_create.await_count == 2


@pytest.mark.asyncio
async def test_length_guard_is_inert_when_max_reply_chars_is_zero():
    config = NamelessChatbotConfig(pacing=NamelessChatbotPacingConfig(max_reply_chars=0))
    service = ChatbotService(config)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response("z" * 5000)],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert len(reply.text) == 5000
    assert mock_create.await_count == 1


@pytest.mark.asyncio
async def test_repeat_retry_keeps_the_tool_results():
    handler = AsyncMock(return_value="RESULT: keep me")
    service = _service_with_tools(handler)
    history: list[ChatTurn] = [
        {"role": "assistant", "content": "it is 2.6.3 i think"},
        {"role": "user", "content": "Alice: really?"},
    ]

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}")),
            _text_response("it is 2.6.3 i think"),
            _text_response("yeah whatever it says"),
        ],
    ) as mock_create:
        reply = await service.generate_response(history, "huahua")

    assert reply is not None
    assert reply.text == "yeah whatever it says"
    # the retry request must still carry the tool result, not rebuild from history
    retry_messages = _sent_messages(mock_create)
    assert any(m["role"] == "tool" for m in retry_messages)


@pytest.mark.asyncio
async def test_interim_line_is_captured_once_from_the_first_announcing_round():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, max_rounds=3)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}"), content="checking real quick."),
            _tool_response(("web_search", "{}"), content="grabbing the rest"),
            _text_response("here it is"),
        ],
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.interim == "checking real quick."
    assert reply.text == "here it is"


@pytest.mark.asyncio
async def test_interim_line_is_absent_for_a_plain_reply():
    service = ChatbotService(NamelessChatbotConfig())

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response("hey there")],
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.interim is None


@pytest.mark.asyncio
async def test_interim_line_is_suppressed_when_the_tool_opts_out():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, announce=False)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}"), content="should not show"),
            _text_response("done"),
        ],
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.interim is None


@pytest.mark.asyncio
async def test_interim_line_is_suppressed_by_the_master_switch():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, announce_tools=False)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}"), content="should not show"),
            _text_response("done"),
        ],
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.interim is None


@pytest.mark.asyncio
async def test_interim_callback_fires_before_the_tool_runs():
    """The callback exists so the announcement can precede the tool call, not follow it."""
    events: list[str] = []

    async def handler_side_effect(arguments: dict[str, object], context: object = None) -> str:
        events.append("tool")
        return "RESULT"

    handler = AsyncMock(return_value="RESULT")
    handler.side_effect = handler_side_effect
    service = _service_with_tools(handler)

    async def announce(line: str) -> None:
        events.append(f"interim:{line}")

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}"), content="checking real quick."),
            _text_response("here it is"),
        ],
    ):
        reply = await service.generate_response(
            [{"role": "user", "content": "Alice: hi"}],
            "huahua",
            on_interim=announce,
        )

    assert events == ["interim:checking real quick.", "tool"]
    assert reply is not None
    assert reply.text == "here it is"


@pytest.mark.asyncio
async def test_interim_callback_is_not_called_when_the_line_is_suppressed():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, announce=False)
    announce = AsyncMock()

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}"), content="should not show"),
            _text_response("done"),
        ],
    ):
        await service.generate_response(
            [{"role": "user", "content": "Alice: hi"}],
            "huahua",
            on_interim=announce,
        )

    announce.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_interim_announcement_does_not_lose_the_answer():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler)

    async def announce(line: str) -> None:
        raise RuntimeError("channel send failed")

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}"), content="checking"),
            _text_response("here it is"),
        ],
    ):
        reply = await service.generate_response(
            [{"role": "user", "content": "Alice: hi"}],
            "huahua",
            on_interim=announce,
        )

    assert reply is not None
    assert reply.text == "here it is"


@pytest.mark.asyncio
async def test_tools_prompt_is_appended_only_when_tools_are_available():
    plain = ChatbotService(NamelessChatbotConfig())
    assert "Tool use:" not in plain._system_prompt("huahua")

    with_tools = _service_with_tools(AsyncMock(return_value="x"))
    assert "Tool use:" in with_tools._system_prompt("huahua")


@pytest.mark.asyncio
async def test_search_chain_is_closed_on_service_close():
    chain = SearchChain([], 3)
    service = ChatbotService(NamelessChatbotConfig())
    service._search = chain

    with patch.object(chain, "close", new_callable=AsyncMock) as mock_close:
        await service.close()

    mock_close.assert_awaited_once()


def test_build_search_chain_helper_is_wired_into_the_service():
    """A configured key produces a live chain and a registry with web_search."""
    chain = build_search_chain(NamelessChatbotToolsSearchConfig(tavily_api_key="k"), timeout=5.0)
    service = ChatbotService(NamelessChatbotConfig(tools=NamelessChatbotToolsConfig(enabled=True)))
    service._tools = build_tool_registry(NamelessChatbotToolsConfig(enabled=True), SearchChain(chain, 5))

    assert set(service._tools) == {"web_search"}


# --- text-form tool-call leak guard (Part 2) ---

_LEAKED_CALL = (
    "<tool_call>\n<function=web_search>\n<parameter=query>\n"
    '"Worlds 2026" champion winner BLG Gen.G grand final score\n'
    "</parameter>\n</function>\n</tool_call>"
)


@pytest.mark.asyncio
async def test_final_text_strips_a_text_form_tool_call_and_keeps_the_prose():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = f"let me try one more time for the actual winner\n\n{_LEAKED_CALL}"

    text = service._final_text(message, "stop")

    assert text is not None
    assert "<tool_call>" not in text
    assert "<function=" not in text
    assert text == "let me try one more time for the actual winner"


@pytest.mark.asyncio
async def test_final_text_returns_none_when_only_a_tool_call_remains():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = _LEAKED_CALL

    assert service._final_text(message, "stop") is None


@pytest.mark.asyncio
async def test_final_text_strips_a_bare_function_block():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = "lemme check that\n\n<function=web_search>\n<parameter=query>\nx\n</parameter>"

    text = service._final_text(message, "stop")

    assert text == "lemme check that"


@pytest.mark.asyncio
async def test_final_text_leaves_a_normal_reply_untouched():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = "i could web_search that but i already know it, trust me"

    assert service._final_text(message, "stop") == "i could web_search that but i already know it, trust me"


@pytest.mark.asyncio
async def test_final_text_still_handles_the_silent_token():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = "[SILENT]"

    assert service._final_text(message, "stop") is None


def test_sanitize_emojis_strips_trailing_skull():
    assert _sanitize_emojis("feels like walking through soup \U0001f480") == "feels like walking through soup"
    assert (
        _sanitize_emojis("about 20.5\u00b0c, so just a sweaty room temperature situation \U0001f480")
        == "about 20.5\u00b0c, so just a sweaty room temperature situation"
    )
    assert _sanitize_emojis("danger \u2620\ufe0f") == "danger"
    assert _sanitize_emojis("danger \u2620") == "danger"


def test_sanitize_emojis_replaces_mid_sentence_skull_with_separator():
    assert _sanitize_emojis('plot twist, it\'s you \U0001f480 "foxeiz"') == 'plot twist, it\'s you - "foxeiz"'
    assert _sanitize_emojis("roles at all \U0001f480 owner and roleless") == "roles at all - owner and roleless"


def test_sanitize_emojis_respects_existing_punctuation():
    assert _sanitize_emojis("wow! \U0001f480 cool") == "wow! cool"
    assert _sanitize_emojis("came later.\U0001f480\nhatomoyo is fresh") == "came later.\nhatomoyo is fresh"


def test_sanitize_emojis_preserves_legitimate_emojis():
    assert _sanitize_emojis("nice to meet you! \u2728") == "nice to meet you! \u2728"
    assert _sanitize_emojis("<:custom_emoji:123456789>") == "<:custom_emoji:123456789>"


@pytest.mark.asyncio
async def test_final_text_sanitizes_skull_emojis():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = "sweaty room temperature situation \U0001f480"

    assert service._final_text(message, "stop") == "sweaty room temperature situation"


@pytest.mark.asyncio
async def test_final_text_suppresses_reply_when_only_skulls():
    service = _service_with_tools(AsyncMock(return_value="RESULT"))
    message = MagicMock()
    message.content = "\U0001f480\U0001f480"

    assert service._final_text(message, "stop") is None


@pytest.mark.asyncio
async def test_turn_param_sanitizes_assistant_skull_emojis():
    service = ChatbotService()
    turn: ChatTurn = {"role": "assistant", "content": "founding fossils \U0001f480"}

    param = await service._turn_param(turn)
    assert param.get("content") == "founding fossils"



@pytest.mark.asyncio
async def test_forced_final_request_tells_the_model_that_tools_are_disabled():
    handler = AsyncMock(return_value="RESULT")
    service = _service_with_tools(handler, max_rounds=1)

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _tool_response(("web_search", "{}")),
            _text_response("forced answer"),
        ],
    ) as mock_create:
        await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    forced = mock_create.call_args_list[-1].kwargs["messages"]
    assert "tools" not in mock_create.call_args_list[-1].kwargs
    assert any("Tools are disabled" in str(m.get("content", "")) for m in forced)


@pytest.mark.asyncio
async def test_no_tools_note_is_not_added_when_tools_are_off():
    service = ChatbotService(NamelessChatbotConfig())

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response("plain reply")],
    ) as mock_create:
        await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    sent = mock_create.call_args_list[-1].kwargs["messages"]
    assert not any("Tools are disabled" in str(m.get("content", "")) for m in sent)


def _pacing_service(*, split_replies: bool = True, max_reply_messages: int = 3) -> ChatbotService:
    pacing = NamelessChatbotPacingConfig(
        split_replies=split_replies,
        max_reply_messages=max_reply_messages,
    )
    return ChatbotService(NamelessChatbotConfig(pacing=pacing))


def test_split_burst_keeps_a_single_line_whole():
    service = _pacing_service()

    assert service._split_burst("just one thought", has_interim=False) == ("just one thought",)


def test_split_burst_splits_on_newlines():
    service = _pacing_service()

    assert service._split_burst("one\ntwo\nthree", has_interim=False) == ("one", "two", "three")


def test_split_burst_drops_blank_lines():
    service = _pacing_service()

    assert service._split_burst("one\n\ntwo\n   \n", has_interim=False) == ("one", "two")


def test_split_burst_merges_overflow_into_the_last_part():
    service = _pacing_service()

    assert service._split_burst("one\ntwo\nthree\nfour", has_interim=False) == ("one", "two", "three four")


def test_split_burst_counts_the_interim_against_the_cap():
    service = _pacing_service()

    assert service._split_burst("one\ntwo\nthree", has_interim=True) == ("one", "two three")


def test_split_burst_never_splits_a_code_block():
    service = _pacing_service()
    text = "look:\n```py\nprint(1)\n```"

    assert service._split_burst(text, has_interim=False) == (text,)


def test_split_burst_is_inert_when_splitting_is_off():
    service = _pacing_service(split_replies=False)

    assert service._split_burst("one\ntwo", has_interim=False) == ("one\ntwo",)


@pytest.mark.asyncio
async def test_generate_response_returns_burst_parts():
    service = ChatbotService()

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[_text_response("one thought\nsecond thought")],
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == "one thought\nsecond thought"
    assert reply.parts == ("one thought", "second thought")


def test_burst_prompt_is_appended_when_splitting_is_on():
    service = ChatbotService(NamelessChatbotConfig())

    assert "Write one short message" in service._system_prompt("huahua")


def test_burst_prompt_is_absent_when_splitting_is_off():
    service = _pacing_service(split_replies=False)

    assert "Write one short message" not in service._system_prompt("huahua")


def _status_error(status_code: int, headers: dict[str, str] | None = None) -> APIStatusError:
    request = httpx2.Request("POST", "https://example.invalid/v1/chat/completions")
    response = httpx2.Response(status_code, headers=headers, request=request)
    return APIStatusError("provider error", response=response, body=None)


def _connection_error() -> APIConnectionError:
    request = httpx2.Request("POST", "https://example.invalid/v1/chat/completions")
    return APIConnectionError(request=request)


def _retry_service(
    *,
    max_attempts: int = 3,
    backoff_seconds: float = 1.0,
    max_backoff_seconds: float = 20.0,
    on_connection_error: bool = True,
) -> ChatbotService:
    retry = NamelessChatbotRetryConfig(
        max_attempts=max_attempts,
        backoff_seconds=backoff_seconds,
        max_backoff_seconds=max_backoff_seconds,
        on_connection_error=on_connection_error,
    )
    return ChatbotService(NamelessChatbotConfig(api=NamelessChatbotApiConfig(retry=retry)))


@pytest.mark.asyncio
async def test_a_transient_status_is_retried_then_answered():
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(503), _text_response("recovered")],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == "recovered"
    assert mock_create.await_count == 2
    assert [call.args[0] for call in mock_sleep.await_args_list] == [1.0]


@pytest.mark.asyncio
async def test_a_status_is_retried_up_to_max_attempts_then_given_up():
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(500), _status_error(500), _status_error(500)],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    assert mock_create.await_count == 3
    assert [call.args[0] for call in mock_sleep.await_args_list] == [1.0, 2.0]


@pytest.mark.asyncio
async def test_an_unlisted_status_is_not_retried():
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(400)],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    assert mock_create.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_provider_retry_after_is_used_when_present():
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(429, {"retry-after": "2.5"}), _text_response("ok")],
        ),
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert [call.args[0] for call in mock_sleep.await_args_list] == [2.5]


@pytest.mark.asyncio
async def test_a_retry_after_beyond_the_cap_is_not_retried():
    service = _retry_service(max_backoff_seconds=20.0)

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(429, {"retry-after": "120"})],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    assert mock_create.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_rate_limit_reset_header_is_used_as_the_wait():
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[
                _status_error(429, {"x-ratelimit-reset-requests": "2s"}),
                _text_response("ok"),
            ],
        ),
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert [call.args[0] for call in mock_sleep.await_args_list] == [2.0]


@pytest.mark.asyncio
async def test_a_connection_failure_is_retried():
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_connection_error(), _text_response("ok")],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert mock_create.await_count == 2
    assert [call.args[0] for call in mock_sleep.await_args_list] == [1.0]


@pytest.mark.asyncio
async def test_a_connection_failure_is_not_retried_when_disabled():
    service = _retry_service(on_connection_error=False)

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_connection_error()],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    assert mock_create.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_attempt_disables_retrying():
    service = _retry_service(max_attempts=1)

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(503)],
        ) as mock_create,
        patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    assert mock_create.await_count == 1
    mock_sleep.assert_not_awaited()


def test_backoff_delay_grows_and_caps():
    config = NamelessChatbotRetryConfig(backoff_seconds=1.0, backoff_multiplier=2.0, max_backoff_seconds=5.0)

    assert _backoff_delay(0, config) == 1.0
    assert _backoff_delay(1, config) == 2.0
    assert _backoff_delay(2, config) == 4.0
    assert _backoff_delay(10, config) == 5.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("2.5", 2.5), ("20ms", 0.02), ("1s", 1.0), ("1m30s", 90.0), ("not-a-duration", None)],
)
def test_parse_duration(raw: str, expected: float | None) -> None:
    assert _parse_duration(raw) == expected


def test_retry_after_accepts_an_http_date():
    when = datetime.now(UTC) + timedelta(seconds=30)
    raw = when.strftime("%a, %d %b %Y %H:%M:%S GMT")

    seconds = _retry_after_seconds({"retry-after": raw})

    assert seconds is not None
    assert 25 <= seconds <= 35


def test_retry_after_is_absent_without_a_header():
    assert _retry_after_seconds({}) is None


def test_the_sdk_own_retries_are_disabled():
    service = ChatbotService()

    assert service._client.max_retries == 0


def test_the_request_has_a_read_timeout():
    """A hung provider must not pin the reply forever.

    The SDK default read timeout is ten minutes, which is far longer than any chat reply
    should wait: the typing indicator then spins with no log line and the retry policy
    never gets a chance, because no exception is ever raised.
    """
    timeout = _client_timeout(ChatbotService())

    assert timeout.read is not None
    assert timeout.read <= 120.0


def test_the_read_timeout_is_configurable():
    config = NamelessChatbotConfig(api=NamelessChatbotApiConfig(request_timeout_seconds=7.5))
    timeout = _client_timeout(ChatbotService(config))

    assert timeout.read == 7.5


def _client_timeout(service: ChatbotService) -> Timeout:
    timeout = service._client.timeout
    assert isinstance(timeout, Timeout)
    return timeout


@pytest.mark.asyncio
async def test_the_last_attempt_failure_is_logged():
    """A silent give-up reads as a hang: the final failure must be visible.

    On the incident, attempt 1 logged a retry and nothing followed, so the operator could
    not tell whether a retry ran or the process was stuck.
    """
    service = _retry_service()

    with (
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(429), _status_error(429), _status_error(429)],
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
        patch("nameless.command.chatbot.service.logger") as mock_logger,
    ):
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    messages = [call.args[0] % call.args[1:] for call in mock_logger.warning.call_args_list if call.args]
    assert any("giving up" in message.lower() for message in messages), messages


@pytest.mark.asyncio
async def test_request_uses_max_tokens_by_default():
    service = ChatbotService(NamelessChatbotConfig())
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        return_value=_text_response("hello"),
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    kwargs = mock_create.call_args.kwargs
    assert kwargs.get("max_tokens") == 2048
    assert "max_completion_tokens" not in kwargs
    assert "reasoning_effort" not in kwargs
    assert "extra_body" not in kwargs


@pytest.mark.asyncio
async def test_request_uses_max_completion_tokens_when_flag_enabled():
    config = NamelessChatbotConfig(api=NamelessChatbotApiConfig(use_max_completion_tokens=True, max_tokens=1500))
    service = ChatbotService(config)
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        return_value=_text_response("hello"),
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    kwargs = mock_create.call_args.kwargs
    assert kwargs.get("max_completion_tokens") == 1500
    assert "max_tokens" not in kwargs


@pytest.mark.asyncio
async def test_request_uses_max_completion_tokens_and_reasoning_effort():
    config = NamelessChatbotConfig(api=NamelessChatbotApiConfig(reasoning_effort="high", max_tokens=4096))
    service = ChatbotService(config)
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        return_value=_text_response("hello"),
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    kwargs = mock_create.call_args.kwargs
    assert kwargs.get("max_completion_tokens") == 4096
    assert kwargs.get("reasoning_effort") == "high"
    assert kwargs.get("temperature") == 0.7
    assert "max_tokens" not in kwargs


@pytest.mark.asyncio
async def test_request_injects_enable_thinking_into_extra_body():
    config = NamelessChatbotConfig(
        api=NamelessChatbotApiConfig(
            enable_thinking=True,
            extra_body={"custom_option": 123},
        )
    )
    service = ChatbotService(config)
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        return_value=_text_response("hello"),
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    kwargs = mock_create.call_args.kwargs
    assert kwargs.get("extra_body") == {
        "custom_option": 123,
        "chat_template_kwargs": {"enable_thinking": True},
    }


@pytest.mark.asyncio
async def test_request_does_not_inject_thinking_when_disabled():
    config = NamelessChatbotConfig(api=NamelessChatbotApiConfig(enable_thinking=False))
    service = ChatbotService(config)
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        return_value=_text_response("hello"),
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    kwargs = mock_create.call_args.kwargs
    assert "extra_body" not in kwargs
    assert "reasoning_effort" not in kwargs
    assert "max_tokens" in kwargs
    assert "max_completion_tokens" not in kwargs


@pytest.mark.asyncio
async def test_length_guard_enforced_when_tools_disabled():
    config = NamelessChatbotConfig(
        pacing=NamelessChatbotPacingConfig(max_reply_chars=20),
        tools=NamelessChatbotToolsConfig(enabled=False),
    )
    service = ChatbotService(config)
    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=[
            _text_response("x" * 100),
            _text_response("short now"),
        ],
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is not None
    assert reply.text == "short now"
    assert mock_create.await_count == 2


@pytest.mark.asyncio
async def test_415_with_images_strips_images_and_retries_once():
    service = ChatbotService(NamelessChatbotConfig(tools=NamelessChatbotToolsConfig(enabled=False)))
    history: list[ChatTurn] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Alice: check this out"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/bad.png"}},
            ],
        }
    ]

    with (
        patch.object(service._images, "fetch", new_callable=AsyncMock, return_value="data:image/png;base64,AAAA"),
        patch.object(
            service._client.chat.completions,
            "create",
            new_callable=AsyncMock,
            side_effect=[_status_error(415), _text_response("fallback ok")],
        ) as mock_create,
    ):
        reply = await service.generate_response(history, "huahua")

    assert reply is not None
    assert reply.text == "fallback ok"
    assert mock_create.await_count == 2
    first_messages = mock_create.await_args_list[0].kwargs["messages"]
    second_messages = mock_create.await_args_list[1].kwargs["messages"]
    assert isinstance(first_messages[1]["content"], list)
    assert second_messages[1]["content"] == "Alice: check this out"


@pytest.mark.asyncio
async def test_415_without_images_is_not_retried():
    service = ChatbotService(NamelessChatbotConfig(tools=NamelessChatbotToolsConfig(enabled=False)))

    with patch.object(
        service._client.chat.completions,
        "create",
        new_callable=AsyncMock,
        side_effect=_status_error(415),
    ) as mock_create:
        reply = await service.generate_response([{"role": "user", "content": "Alice: hi"}], "huahua")

    assert reply is None
    assert mock_create.await_count == 1

