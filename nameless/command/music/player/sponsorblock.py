from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = [
    "ALL_SPONSORBLOCK_CATEGORIES",
    "DEFAULT_SPONSORBLOCK_MODE",
    "SPONSORBLOCK_CATEGORY_LABELS",
    "SPONSORBLOCK_MODE_DESCRIPTIONS",
    "SPONSORBLOCK_PRESETS",
    "VALID_SPONSORBLOCK_MODES",
    "SponsorBlockMode",
    "format_sponsorblock_categories",
    "normalize_sponsorblock_categories",
    "parse_sponsorblock_categories",
    "resolve_sponsorblock_categories",
    "serialize_sponsorblock_categories",
]

SponsorBlockMode = Literal["off", "music", "strict", "custom"]

DEFAULT_SPONSORBLOCK_MODE: SponsorBlockMode = "music"

VALID_SPONSORBLOCK_MODES: tuple[SponsorBlockMode, ...] = ("off", "music", "strict", "custom")

ALL_SPONSORBLOCK_CATEGORIES: tuple[str, ...] = (
    "sponsor",
    "selfpromo",
    "interaction",
    "intro",
    "outro",
    "preview",
    "music_offtopic",
    "filler",
)

SPONSORBLOCK_CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "sponsor": ("Sponsor", "Paid promotions and sponsor reads"),
    "selfpromo": ("Self-Promotion", "Unpaid merch, channel, or website plugs"),
    "interaction": ("Interaction Reminder", "Subscribe, like, and comment reminders"),
    "intro": ("Intermission / Intro", "Opening animations and pauses without content"),
    "outro": ("Endcards / Credits", "Closing credits and endcards"),
    "preview": ("Preview / Recap", "Quick recaps or previews of other segments"),
    "music_offtopic": ("Non-Music Section", "Non-music parts in music videos"),
    "filler": ("Filler Tangent", "Tangential jokes or off-topic filler"),
}

SPONSORBLOCK_PRESETS: dict[str, tuple[str, ...]] = {
    "off": (),
    "music": ("sponsor", "selfpromo", "music_offtopic"),
    "strict": ALL_SPONSORBLOCK_CATEGORIES,
}

SPONSORBLOCK_MODE_DESCRIPTIONS: dict[str, str] = {
    "off": "Disable SponsorBlock skipping",
    "music": "Skip sponsors, self-promo, and non-music sections",
    "strict": "Skip all 8 SponsorBlock categories",
    "custom": "Use your guild's custom category selection",
}


def normalize_sponsorblock_categories(categories: Iterable[str]) -> tuple[str, ...]:
    """Validate and deduplicate SponsorBlock categories in canonical order."""
    valid_set = set(ALL_SPONSORBLOCK_CATEGORIES)
    selected: set[str] = set()
    invalid: list[str] = []

    for raw in categories:
        cleaned = raw.strip().lower()
        if not cleaned:
            continue
        if cleaned not in valid_set:
            invalid.append(raw)
            continue
        selected.add(cleaned)

    if invalid:
        valid_display = ", ".join(ALL_SPONSORBLOCK_CATEGORIES)
        bad_display = ", ".join(invalid)
        raise ValueError(f"Unknown SponsorBlock category: {bad_display}. Valid categories: {valid_display}")

    return tuple(cat for cat in ALL_SPONSORBLOCK_CATEGORIES if cat in selected)


def parse_sponsorblock_categories(raw: str | None) -> tuple[str, ...]:
    """Parse a persisted comma-separated category string, ignoring invalid entries."""
    if not raw:
        return ()

    valid_set = set(ALL_SPONSORBLOCK_CATEGORIES)
    selected = {part.strip().lower() for part in raw.split(",") if part.strip().lower() in valid_set}
    return tuple(cat for cat in ALL_SPONSORBLOCK_CATEGORIES if cat in selected)


def serialize_sponsorblock_categories(categories: Iterable[str]) -> str:
    """Serialize validated SponsorBlock categories as a canonical CSV string."""
    normalized = normalize_sponsorblock_categories(categories)
    return ",".join(normalized)


def resolve_sponsorblock_categories(
    mode: str,
    custom_categories: str | Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Resolve the active Lavalink SponsorBlock categories for a mode."""
    normalized_mode = mode.strip().lower()
    if normalized_mode in SPONSORBLOCK_PRESETS:
        return SPONSORBLOCK_PRESETS[normalized_mode]

    if normalized_mode == "custom":
        if custom_categories is None:
            return ()
        if isinstance(custom_categories, str):
            return parse_sponsorblock_categories(custom_categories)
        return normalize_sponsorblock_categories(custom_categories)

    valid_modes = ", ".join(VALID_SPONSORBLOCK_MODES)
    raise ValueError(f"Unknown SponsorBlock mode {mode!r}. Expected one of: {valid_modes}")


def format_sponsorblock_categories(categories: Sequence[str]) -> str:
    """Format active SponsorBlock categories for Discord embed display."""
    if not categories:
        return "None"
    return ", ".join(f"`{cat}`" for cat in categories)
