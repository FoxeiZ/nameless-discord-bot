from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Awaitable, Callable

    import anyio


class BaseUploader(ABC):
    @abstractmethod
    async def upload_file(
        self,
        filepath: str | anyio.Path | pathlib.Path,
        *,
        on_ready: Callable[[str], Awaitable[None]],
        on_progress: Callable[[int, int], Awaitable[None]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str | None: ...

    async def upload_url(self, url: str) -> str:
        raise NotImplementedError("url uploads are not supported by this uploader")

    async def delete_files(self, files: set[str]) -> None:
        raise NotImplementedError("file deletion is not supported by this uploader")

    def get_max_file_size(self) -> int | None:
        return None

    def get_service_name(self) -> str:
        return self.__class__.__name__

    def validate_file_name(self, name: str) -> bool:
        return name.strip() != ""

    def get_supported_extensions(self) -> set[str] | None:
        return None

    def is_supported_file_extension(self, extension: str) -> bool:
        normalized = extension.lstrip(".").lower()
        supported = self.get_supported_extensions()
        return supported is None or normalized in supported
