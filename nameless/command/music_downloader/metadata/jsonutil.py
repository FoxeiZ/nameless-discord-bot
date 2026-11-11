from __future__ import annotations

from typing import cast

__all__ = ["as_mapping", "as_sequence"]


def as_mapping(value: object) -> dict[str, object] | None:
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def as_sequence(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []
