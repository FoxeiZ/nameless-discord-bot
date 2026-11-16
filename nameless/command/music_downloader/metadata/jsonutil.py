from __future__ import annotations

from typing import cast

__all__ = ["as_mapping", "as_sequence", "dig"]


def as_mapping(value: object) -> dict[str, object] | None:
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def as_sequence(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def dig(value: object, *keys: str) -> dict[str, object] | None:
    """Follow a chain of object keys, or None if any step is absent or not an object.

    Untrusted JSON nests arbitrarily deep, and a plain ``.get(...).get(...)`` chain loses
    its type after the first step because each intermediate is a bare ``dict``. Walking
    through ``as_mapping`` keeps every step checked and stops at the first non-object.
    """
    current = as_mapping(value)
    for key in keys:
        if current is None:
            return None
        current = as_mapping(current.get(key))
    return current
