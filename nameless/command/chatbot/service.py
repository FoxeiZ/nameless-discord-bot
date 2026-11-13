from __future__ import annotations

import difflib
import logging
from typing import TYPE_CHECKING

from openai import AsyncOpenAI

from nameless.command.chatbot.personas import resolve_system_prompt
from nameless.config import NamelessChatbotConfig

if TYPE_CHECKING:
    from nameless.command.chatbot.models import ChatTurn

logger = logging.getLogger(__name__)

__all__ = ["ChatbotService"]

_SIMILARITY_RETRY_NUDGE = (
    "Your previous reply was too similar to what you already said. Say something new, "
    "move the conversation forward, or reply with exactly [SILENT]."
)


class ChatbotService:
    def __init__(self, config: NamelessChatbotConfig | None = None) -> None:
        cfg = config if config is not None else NamelessChatbotConfig()

        self._client = AsyncOpenAI(
            base_url=cfg.base_url,
            api_key=cfg.api_key or "none",
        )
        self._model = cfg.model
        self._temperature = cfg.temperature
        self._config = cfg

    @property
    def client(self) -> AsyncOpenAI:
        return self._client

    async def close(self) -> None:
        await self._client.close()

    def _build_messages(
        self,
        history: list[ChatTurn],
        bot_name: str,
        extra_user: str | None = None,
    ) -> list[dict[str, object]]:
        messages: list[dict[str, object]] = [
            {"role": "system", "content": resolve_system_prompt(self._config, bot_name)}
        ]
        messages.extend(dict(turn) for turn in history)
        if extra_user:
            messages.append({"role": "user", "content": extra_user})
        return messages

    async def _complete(self, messages: list[dict[str, object]]) -> str | None:
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=messages,  # pyright: ignore[reportArgumentType]
            temperature=self._temperature,
            max_tokens=600,
        )
        first_choice = response.choices[0]
        raw_content = first_choice.message.content
        if not raw_content:
            return None

        cleaned = raw_content.strip()
        # check for silence escape token
        if cleaned.upper().startswith("[SILENT]") or cleaned.upper().startswith("[PASS]"):
            logger.debug("Chatbot elected to remain silent")
            return None
        return cleaned

    @staticmethod
    def _is_repeat(candidate: str, previous: str, threshold: float) -> bool:
        if not previous.strip():
            return False
        ratio = difflib.SequenceMatcher(None, candidate.lower().strip(), previous.lower().strip()).ratio()
        return ratio >= threshold

    async def generate_response(self, history: list[ChatTurn], bot_name: str) -> str | None:
        if not history:
            return None

        messages = self._build_messages(history, bot_name)
        try:
            reply = await self._complete(messages)
            if reply is None:
                return None

            previous = next(
                (
                    turn["content"]
                    for turn in reversed(history)
                    if turn["role"] == "assistant" and isinstance(turn["content"], str)
                ),
                None,
            )
            if previous and self._is_repeat(reply, previous, self._config.repeat_similarity_threshold):
                logger.debug("Chatbot reply was near-duplicate of its previous turn, retrying once")
                retry_messages = self._build_messages(history, bot_name, extra_user=_SIMILARITY_RETRY_NUDGE)
                retry = await self._complete(retry_messages)
                if retry is None or self._is_repeat(retry, previous, self._config.repeat_similarity_threshold):
                    logger.debug("Chatbot repeat persisted, suppressing reply")
                    return None
                return retry

            return reply

        except Exception:
            logger.error("Failed to generate chatbot response from endpoint", exc_info=True)
            return None
