from __future__ import annotations

import difflib
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from openai import AsyncOpenAI

from nameless.command.chatbot.images import ImageFetcher
from nameless.command.chatbot.personas import resolve_system_prompt
from nameless.config import NamelessChatbotConfig

if TYPE_CHECKING:
    from nameless.command.chatbot.models import ChatTurn, ContentPart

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
        self._images = ImageFetcher(cfg)

    @property
    def client(self) -> AsyncOpenAI:
        return self._client

    async def close(self) -> None:
        await self._images.close()
        await self._client.close()

    def cached_image_size(self, url: str) -> int | None:
        """Length of a cached image data URI, or None when it is not cached."""
        return self._images.cached_size(url)

    def _system_prompt(self, bot_name: str) -> str:
        prompt = resolve_system_prompt(self._config, bot_name)
        now = datetime.now(UTC).astimezone()
        return (
            f"{prompt}\n\n"
            f"Current time: {now:%H:%M} on {now:%Y-%m-%d}. The transcript time stamps are "
            "metadata for judging how long ago something was said; time is not a conversation "
            "topic. You only see messages when they arrive, so never accuse anyone of ignoring "
            "or ghosting you because of a gap."
        )

    async def _build_messages(
        self,
        history: list[ChatTurn],
        bot_name: str,
        extra_user: str | None = None,
    ) -> list[dict[str, object]]:
        messages: list[dict[str, object]] = [{"role": "system", "content": self._system_prompt(bot_name)}]
        messages.extend(
            [{"role": turn["role"], "content": await self._resolve_content(turn["content"])} for turn in history]
        )
        if extra_user:
            messages.append({"role": "user", "content": extra_user})
        return messages

    async def _resolve_content(self, content: str | list[ContentPart]) -> object:
        """Replace remote image URLs with base64 data URIs the endpoint accepts."""
        if isinstance(content, str):
            return content

        resolved: list[dict[str, object]] = []
        for part in content:
            if part["type"] == "text":
                resolved.append({"type": "text", "text": part["text"]})
                continue

            url = part["image_url"]["url"]
            if url.startswith("data:"):
                resolved.append({"type": "image_url", "image_url": {"url": url}})
                continue

            data_uri = await self._images.fetch(url)
            if data_uri is not None:
                resolved.append({"type": "image_url", "image_url": {"url": data_uri}})
            else:
                logger.debug("Dropping unfetchable image %s from context", url)
        return resolved

    async def _complete(self, messages: list[dict[str, object]]) -> str | None:
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=messages,  # pyright: ignore[reportArgumentType]
            temperature=self._temperature,
            max_tokens=self._config.max_tokens,
        )
        first_choice = response.choices[0]
        raw_content = first_choice.message.content
        if not raw_content:
            logger.warning(
                "Chatbot endpoint returned no content (finish_reason=%s, model=%s); "
                "the token budget may have been consumed by reasoning",
                first_choice.finish_reason,
                self._model,
            )
            return None

        cleaned = raw_content.strip()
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

        try:
            messages = await self._build_messages(history, bot_name)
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
                retry_messages = await self._build_messages(history, bot_name, extra_user=_SIMILARITY_RETRY_NUDGE)
                retry = await self._complete(retry_messages)
                if retry is None or self._is_repeat(retry, previous, self._config.repeat_similarity_threshold):
                    logger.debug("Chatbot repeat persisted, suppressing reply")
                    return None
                return retry

            return reply

        except Exception:
            logger.error("Failed to generate chatbot response from endpoint", exc_info=True)
            return None
