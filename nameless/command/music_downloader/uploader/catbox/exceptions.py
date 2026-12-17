from __future__ import annotations


class NoSuchCatboxFileError(FileNotFoundError):
    pass


class NoSuchCatboxAlbumError(Exception):
    def __init__(self, album_short: str, cause: Exception | None = None) -> None:
        super().__init__(f"album with short '{album_short}' not found or cannot be modified")
        if cause is not None:
            self.__cause__ = cause
