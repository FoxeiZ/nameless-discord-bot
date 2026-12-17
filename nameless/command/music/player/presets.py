from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from nameless.command.music.player.custom_player import CustomPlayer

type PresetName = Literal[
    "flat",
    "bassboost",
    "nightcore",
    "vaporwave",
    "lofi",
    "8d",
    "metal",
    "piano",
]


@dataclass(frozen=True, slots=True)
class FilterPreset:
    name: str
    description: str
    eq_bands: dict[int, float] | None = None
    speed: float = 1.0
    pitch: float = 1.0
    rate: float = 1.0
    rotation_hertz: float | None = None
    lowpass_smoothing: float | None = None


PRESETS: dict[str, FilterPreset] = {
    "flat": FilterPreset(
        name="flat",
        description="Flat and natural sound profile with all filters cleared",
    ),
    "bassboost": FilterPreset(
        name="bassboost",
        description="Enhanced lower frequencies for punchy bass",
        eq_bands={0: 0.20, 1: 0.15, 2: 0.10, 3: 0.05},
    ),
    "nightcore": FilterPreset(
        name="nightcore",
        description="Higher pitch and faster playback tempo",
        speed=1.25,
        pitch=1.25,
    ),
    "vaporwave": FilterPreset(
        name="vaporwave",
        description="Slowed down playback with lowered pitch",
        speed=0.85,
        pitch=0.80,
    ),
    "lofi": FilterPreset(
        name="lofi",
        description="Warm low-pass muffled acoustic feel",
        rate=0.95,
        lowpass_smoothing=25.0,
    ),
    "8d": FilterPreset(
        name="8d",
        description="Rotating 3D spatial audio",
        rotation_hertz=0.2,
    ),
    "metal": FilterPreset(
        name="metal",
        description="Scooped mids with punchy lows and crisp highs",
        eq_bands={
            0: 0.15,
            1: 0.12,
            2: 0.08,
            3: 0.0,
            4: -0.05,
            5: -0.10,
            6: -0.08,
            7: -0.04,
            8: 0.0,
            9: 0.05,
            10: 0.08,
            11: 0.12,
            12: 0.15,
            13: 0.10,
            14: 0.05,
        },
    ),
    "piano": FilterPreset(
        name="piano",
        description="Optimized for acoustic piano and melodic harmonics",
        eq_bands={
            0: -0.10,
            1: -0.05,
            2: 0.0,
            3: 0.05,
            4: 0.10,
            5: 0.15,
            6: 0.15,
            7: 0.10,
            8: 0.05,
        },
    ),
}


async def apply_preset_to_player(player: CustomPlayer, preset_name: str) -> FilterPreset:
    preset_key = preset_name.strip().lower()
    if preset_key not in PRESETS:
        available = ", ".join(PRESETS.keys())
        raise ValueError(f"Unknown preset '{preset_name}'. Available presets: {available}")

    preset = PRESETS[preset_key]
    await player.reset_all_filters()

    if preset.eq_bands:
        for band, gain in preset.eq_bands.items():
            player.eq_bands[band] = gain
        await player._update_equalizer()

    if preset.speed != 1.0 or preset.pitch != 1.0 or preset.rate != 1.0:
        player.speed = preset.speed
        player.pitch = preset.pitch
        player._rate = preset.rate
        await player._update_timescale_filter()

    if preset.rotation_hertz is not None:
        await player.set_rotation(preset.rotation_hertz)

    if preset.lowpass_smoothing is not None:
        await player.set_lowpass(preset.lowpass_smoothing)

    return preset
