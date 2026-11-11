from __future__ import annotations

import logging

from openai import AsyncOpenAI

from nameless.config import NamelessChatbotConfig

logger = logging.getLogger(__name__)

__all__ = ["ChatbotService"]


class ChatbotService:
    def __init__(self, config: NamelessChatbotConfig | None = None) -> None:
        cfg = config if config is not None else NamelessChatbotConfig()

        self._client = AsyncOpenAI(
            base_url=cfg.base_url,
            api_key=cfg.api_key or "none",
        )
        self._model = cfg.model
        self._temperature = cfg.temperature
        self._system_prompt = cfg.system_prompt

    @property
    def client(self) -> AsyncOpenAI:
        return self._client

    async def close(self) -> None:
        await self._client.close()

    async def generate_response(self, chat_history: str, bot_name: str) -> str | None:
        if not chat_history.strip():
            return None

        formatted_system = self._system_prompt.format(bot_name=bot_name)

        messages: list[dict[str, str]] = [
            {"role": "system", "content": formatted_system},
            {
                "role": "user",
                "content": (
                    f"Recent channel chat history:\n\n"
                    f"{chat_history}\n\n"
                    f"Respond as {bot_name} (remember the [SILENT] rule if you shouldn't chime in):"
                ),
            },
        ]

        try:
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

        except Exception:
            logger.error("Failed to generate chatbot response from endpoint", exc_info=True)
            return None
