import asyncio
import logging
from pathlib import Path

__all__ = ["NamelessKeyCache", "nameless_cache"]


class NamelessKeyCache:
    """A simple key-only cache, with internal logging and persistence support."""

    def __init__(self, cache_path: Path | None = None) -> None:
        self.cache: dict[str, bool] = {}
        self.cache_path: Path = cache_path or (Path(__file__).parent.parent.parent / "nameless.cache")

    def _read_disk_cache(self) -> list[str]:
        # create cold cache if needed
        if not self.cache_path.exists():
            logging.warning("Cache does not exist, creating cold cache file.")
            self.cache_path.touch(exist_ok=False)
            return []

        with self.cache_path.open(encoding="utf-8") as f:
            return f.read().splitlines()

    def _write_disk_cache(self) -> None:
        with self.cache_path.open(mode="w", encoding="utf-8") as f:
            f.writelines(f"{key}\n" for key in self.cache)

    def populate_from_persistence(self) -> None:
        """Read from cache persistence synchronously."""
        logging.info("Reading cache file.")
        lines = self._read_disk_cache()
        for line in lines:
            self.cache[line] = True

    async def async_populate_from_persistence(self) -> None:
        """Read from cache persistence asynchronously."""
        logging.info("Reading cache file asynchronously.")
        lines = await asyncio.to_thread(self._read_disk_cache)
        for line in lines:
            self.cache[line] = True

    def yank_to_persistence(self) -> None:
        """Write to cache persistence synchronously."""
        logging.info("Writing to cache file.")
        self._write_disk_cache()

    async def async_yank_to_persistence(self) -> None:
        """Write to cache persistence asynchronously."""
        logging.info("Writing to cache file asynchronously.")
        await asyncio.to_thread(self._write_disk_cache)

    def set_key(self, key: str) -> None:
        """Flag a key to exist."""
        logging.debug("Cache key [%s] has been validated.", key)
        self.cache[key] = True

    def get_key(self, key: str) -> bool:
        """Check if `key` exists in cache."""
        logging.debug("Cache key [%s] has been looked up.", key)
        return key in self.cache

    def invalidate_key(self, key: str) -> None:
        """Invalidate a key."""
        logging.debug("Cache key [%s] has been invalidated.", key)
        self.cache.pop(key, None)


nameless_cache = NamelessKeyCache()
