from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import discord
import pomice
import pytest
from discord.ext import commands
from nameless.command.music import MusicCommands
from nameless.command.music.player.custom_player import CustomPlayer, CustomQueue
from nameless.command.music.player.presets import PRESETS, apply_preset_to_player
from nameless.command.music.ui.options import EQSettingsView, PlayerOptionsMenuView, PresetSelectView
from nameless.command.music.ui.options.eq import EQBandInputModal, EQBandSelect
from nameless.command.music.ui.options.general import GeneralSettingsModal
from nameless.command.music.ui.views import MusicControlView


def _create_mock_player() -> tuple[CustomPlayer, AsyncMock, AsyncMock, AsyncMock, AsyncMock]:
    player = CustomPlayer.__new__(CustomPlayer)
    player.speed = 1.0
    player.pitch = 1.0
    player._rate = 1.0
    player.eq_bands = {}
    player.queue = CustomQueue()
    player._is_connected = True
    player._paused = False
    player._current = None
    player._filters = pomice.Filters()

    mock_add = AsyncMock()
    mock_edit = AsyncMock()
    mock_remove = AsyncMock()
    mock_reset = AsyncMock()

    player.add_filter = mock_add
    player.edit_filter = mock_edit
    player.remove_filter = mock_remove
    player.reset_filters = mock_reset
    player.seek = AsyncMock()

    return player, mock_add, mock_edit, mock_remove, mock_reset


@pytest.mark.asyncio
async def test_fast_apply_on_timescale_and_eq() -> None:
    player, mock_add, _mock_edit, mock_remove, _mock_reset = _create_mock_player()

    # set speed
    await player.set_speed(1.5)
    assert player.speed == 1.5
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True

    # set eq band
    await player.set_eq_band(3, 0.25)
    assert player.eq_bands[3] == 0.25
    assert mock_add.call_args.kwargs.get("fast_apply") is True

    # reset eq
    player._filters.add_filter(filter=pomice.Equalizer(tag="equalizer", levels=[(3, 0.25)]))
    await player.reset_eq()
    assert player.eq_bands == {}
    mock_remove.assert_awaited_once_with(filter_tag="equalizer", fast_apply=True)

    # reset timescale
    player._filters.add_filter(filter=pomice.Timescale(tag="timescale", speed=1.5))
    await player.reset_timescale()
    assert player.speed == 1.0
    assert player.pitch == 1.0
    assert player._rate == 1.0
    mock_remove.assert_awaited_with(filter_tag="timescale", fast_apply=True)


@pytest.mark.asyncio
async def test_dsp_filters_fast_apply() -> None:
    player, mock_add, _mock_edit, mock_remove, _mock_reset = _create_mock_player()

    # rotation
    await player.set_rotation(0.2)
    mock_add.assert_awaited_with(pomice.Rotation(tag="rotation", rotation_hertz=0.2), fast_apply=True)
    player._filters.add_filter(filter=pomice.Rotation(tag="rotation", rotation_hertz=0.2))
    await player.set_rotation(0.0)
    mock_remove.assert_awaited_with(filter_tag="rotation", fast_apply=True)

    # karaoke
    mock_add.reset_mock()
    mock_remove.reset_mock()
    await player.set_karaoke(level=0.8, mono_level=0.5)
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True
    player._filters.add_filter(filter=pomice.Karaoke(tag="karaoke", level=0.8))
    await player.set_karaoke(level=0.0)
    mock_remove.assert_awaited_with(filter_tag="karaoke", fast_apply=True)

    # lowpass
    mock_add.reset_mock()
    mock_remove.reset_mock()
    await player.set_lowpass(30.0)
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True
    player._filters.add_filter(filter=pomice.LowPass(tag="lowpass", smoothing=30.0))
    await player.set_lowpass(0.0)
    mock_remove.assert_awaited_with(filter_tag="lowpass", fast_apply=True)

    # tremolo
    mock_add.reset_mock()
    mock_remove.reset_mock()
    await player.set_tremolo(frequency=3.0, depth=0.7)
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True
    player._filters.add_filter(filter=pomice.Tremolo(tag="tremolo", frequency=3.0, depth=0.7))
    await player.set_tremolo(frequency=3.0, depth=0.0)
    mock_remove.assert_awaited_with(filter_tag="tremolo", fast_apply=True)

    # vibrato
    mock_add.reset_mock()
    mock_remove.reset_mock()
    await player.set_vibrato(frequency=4.0, depth=0.6)
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True
    player._filters.add_filter(filter=pomice.Vibrato(tag="vibrato", frequency=4.0, depth=0.6))
    await player.set_vibrato(frequency=4.0, depth=0.0)
    mock_remove.assert_awaited_with(filter_tag="vibrato", fast_apply=True)

    # distortion
    mock_add.reset_mock()
    mock_remove.reset_mock()
    await player.set_distortion(scale=1.5)
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True
    player._filters.add_filter(filter=pomice.Distortion(tag="distortion", scale=1.5))
    await player.set_distortion(scale=0.0)
    mock_remove.assert_awaited_with(filter_tag="distortion", fast_apply=True)

    # channelmix
    mock_add.reset_mock()
    mock_remove.reset_mock()
    await player.set_channel_mix(left_to_left=0.5, right_to_right=0.5, left_to_right=0.5, right_to_left=0.5)
    mock_add.assert_awaited_once()
    assert mock_add.call_args.kwargs.get("fast_apply") is True
    player._filters.add_filter(filter=pomice.ChannelMix(tag="channelmix", left_to_left=0.5, right_to_right=0.5))
    await player.set_channel_mix(left_to_left=1.0, right_to_right=1.0, left_to_right=0.0, right_to_left=0.0)
    mock_remove.assert_awaited_with(filter_tag="channelmix", fast_apply=True)


@pytest.mark.asyncio
async def test_reset_all_filters() -> None:
    player, _mock_add, _mock_edit, _mock_remove, mock_reset = _create_mock_player()
    player.speed = 1.25
    player.pitch = 1.25
    player._rate = 0.95
    player.eq_bands = {0: 0.2, 1: 0.15}
    player._filters.add_filter(filter=pomice.Timescale(tag="timescale", speed=1.25))

    await player.reset_all_filters()
    assert player.speed == 1.0
    assert player.pitch == 1.0
    assert player._rate == 1.0
    assert player.eq_bands == {}
    mock_reset.assert_awaited_once_with(fast_apply=True)


@pytest.mark.asyncio
async def test_presets_application() -> None:
    player, _mock_add, _mock_edit, _mock_remove, _mock_reset = _create_mock_player()

    for preset_name in PRESETS:
        applied = await apply_preset_to_player(player, preset_name)
        assert applied.name == preset_name

    with pytest.raises(ValueError, match="Unknown preset"):
        await apply_preset_to_player(player, "nonexistent_preset")


def test_command_routing_structure() -> None:
    cog = MusicCommands.__new__(MusicCommands)

    # top-level stop command
    stop_cmd = getattr(cog, "stop", None)
    assert stop_cmd is not None

    # filter group subcommands
    filter_group = getattr(cog, "filter", None)
    assert filter_group is not None
    subcommand_names = {cmd.name for cmd in filter_group.commands}
    expected_subcommands = {
        "equalizer",
        "speed",
        "reset",
        "preset",
        "rotation",
        "karaoke",
        "lowpass",
        "tremolo",
        "vibrato",
        "distortion",
        "channelmix",
    }
    assert expected_subcommands.issubset(subcommand_names)


@pytest.mark.asyncio
async def test_ui_options_and_modal() -> None:
    player, _mock_add, _mock_edit, _mock_remove, _mock_reset = _create_mock_player()
    player._autoplay_enabled = True

    # eq settings view and options refresh
    view = EQSettingsView(player)
    assert len(view.band_select.options) == 16
    assert "Current: +0.00" in (view.band_select.options[0].description or "")

    player.eq_bands[0] = 0.20
    view.band_select.refresh_options()
    assert "Current: +0.20" in (view.band_select.options[0].description or "")

    # modal interaction does not raise and updates parent view
    mock_msg = AsyncMock(spec=discord.Message)
    view.message = mock_msg
    modal = EQBandInputModal(player, 0, view)
    modal.gain_input._value = "0.20"

    mock_interaction = AsyncMock(spec=discord.Interaction)
    mock_interaction.response.defer = AsyncMock()
    mock_interaction.response.send_message = AsyncMock()
    mock_interaction.followup.send = AsyncMock()
    mock_interaction.response.is_done.return_value = False
    await modal.on_submit(mock_interaction)
    mock_interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    mock_interaction.followup.send.assert_awaited_once()
    mock_msg.edit.assert_awaited_once()

    # options view includes preset option
    options_view = PlayerOptionsMenuView(player)
    option_values = [opt.value for opt in options_view.children[0].options]  # type: ignore
    assert "presets" in option_values

    # preset select view
    preset_view = PresetSelectView(player)
    assert len(preset_view.children[0].options) == len(PRESETS)  # type: ignore

    # music control view has options button
    player._current = None
    control_view = MusicControlView(player)
    options_btn = discord.utils.get(control_view.children, custom_id="options")
    assert isinstance(options_btn, discord.ui.Button)
    assert options_btn.disabled is False


@pytest.mark.asyncio
async def test_edit_filter_paths_and_bounds_validation() -> None:
    player, _mock_add, mock_edit, mock_remove, _mock_reset = _create_mock_player()

    # pre-populate all 9 filters so edit_filter is exercised
    player._filters.add_filter(filter=pomice.Timescale(tag="timescale", speed=1.0))
    player._filters.add_filter(filter=pomice.Equalizer(tag="equalizer", levels=[(0, 0.0)]))
    player._filters.add_filter(filter=pomice.Rotation(tag="rotation", rotation_hertz=0.2))
    player._filters.add_filter(filter=pomice.Karaoke(tag="karaoke", level=1.0))
    player._filters.add_filter(filter=pomice.LowPass(tag="lowpass", smoothing=20.0))
    player._filters.add_filter(filter=pomice.Tremolo(tag="tremolo", frequency=2.0, depth=0.5))
    player._filters.add_filter(filter=pomice.Vibrato(tag="vibrato", frequency=2.0, depth=0.5))
    player._filters.add_filter(filter=pomice.Distortion(tag="distortion", scale=1.0))
    player._filters.add_filter(filter=pomice.ChannelMix(tag="channelmix", left_to_left=0.5))

    await player.set_speed(1.4)
    assert mock_edit.call_args.kwargs["filter_tag"] == "timescale"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_eq_band(1, 0.15)
    assert mock_edit.call_args.kwargs["filter_tag"] == "equalizer"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_rotation(0.4)
    assert mock_edit.call_args.kwargs["filter_tag"] == "rotation"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_karaoke(level=0.7)
    assert mock_edit.call_args.kwargs["filter_tag"] == "karaoke"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_lowpass(smoothing=30.0)
    assert mock_edit.call_args.kwargs["filter_tag"] == "lowpass"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_tremolo(frequency=3.0, depth=0.8)
    assert mock_edit.call_args.kwargs["filter_tag"] == "tremolo"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_vibrato(frequency=5.0, depth=0.8)
    assert mock_edit.call_args.kwargs["filter_tag"] == "vibrato"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_distortion(scale=1.5)
    assert mock_edit.call_args.kwargs["filter_tag"] == "distortion"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    await player.set_channel_mix(left_to_left=0.8, right_to_right=0.8, left_to_right=0.2, right_to_left=0.2)
    assert mock_edit.call_args.kwargs["filter_tag"] == "channelmix"
    assert mock_edit.call_args.kwargs["fast_apply"] is True

    assert mock_edit.await_count == 9
    mock_remove.assert_not_awaited()

    # bounds validation raises explicit ValueError before pomice
    with pytest.raises(ValueError, match="Tremolo frequency"):
        await player.set_tremolo(frequency=0.0, depth=0.5)
    with pytest.raises(ValueError, match="Tremolo depth"):
        await player.set_tremolo(frequency=2.0, depth=1.5)
    with pytest.raises(ValueError, match="Vibrato frequency"):
        await player.set_vibrato(frequency=15.0, depth=0.5)
    with pytest.raises(ValueError, match="Vibrato depth"):
        await player.set_vibrato(frequency=2.0, depth=1.2)
    with pytest.raises(ValueError, match="left_to_right"):
        await player.set_channel_mix(left_to_right=1.5)


@pytest.mark.asyncio
async def test_preset_values_and_state() -> None:
    player, mock_add, _mock_edit, _mock_remove, _mock_reset = _create_mock_player()

    await player.apply_preset("nightcore")
    assert player.speed == 1.25
    assert player.pitch == 1.25

    mock_add.reset_mock()
    await player.apply_preset("lofi")
    assert player._rate == 0.95
    assert mock_add.await_count == 2  # timescale + lowpass

    await player.apply_preset("flat")
    assert player.speed == 1.0
    assert player.pitch == 1.0
    assert player._rate == 1.0
    assert player.eq_bands == {}


@pytest.mark.asyncio
async def test_ui_callbacks_do_not_clobber_ephemeral_menus_and_defer_modals() -> None:
    player, _mock_add, _mock_edit, _mock_remove, _mock_reset = _create_mock_player()
    player._autoplay_enabled = False
    player._volume = 100
    player.toggle_autoplay = lambda: setattr(player, "_autoplay_enabled", not player._autoplay_enabled)  # type: ignore[method-assign]
    player.set_volume = AsyncMock()
    player.update_now_playing_embed = AsyncMock()

    # eq modal defers before async work and refreshes parent view message
    view = EQSettingsView(player)
    mock_msg = AsyncMock(spec=discord.Message)
    view.message = mock_msg
    modal = EQBandInputModal(player, 2, view)
    modal.gain_input._value = "0.50"

    modal_interaction = AsyncMock(spec=discord.Interaction)
    modal_interaction.response.defer = AsyncMock()
    modal_interaction.followup.send = AsyncMock()
    await modal.on_submit(modal_interaction)

    modal_interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    modal_interaction.followup.send.assert_awaited_once()
    assert "Current: +0.50" in (view.band_select.options[2].description or "")
    mock_msg.edit.assert_awaited_once()

    # invalid gain returns immediate validation error without setting band
    bad_modal = EQBandInputModal(player, 2, view)
    bad_modal.gain_input._value = "2.5"
    bad_interaction = AsyncMock(spec=discord.Interaction)
    bad_interaction.response.send_message = AsyncMock()
    await bad_modal.on_submit(bad_interaction)
    bad_interaction.response.send_message.assert_awaited_once()
    assert player.eq_bands[2] == 0.50

    # eq reset select updates embed and clears eq
    band_select: EQBandSelect = view.band_select
    band_select._values = ["reset"]
    reset_interaction = AsyncMock(spec=discord.Interaction)
    reset_interaction.response.defer = AsyncMock()
    reset_interaction.followup.send = AsyncMock()
    await band_select.callback(reset_interaction)
    assert player.eq_bands == {}
    assert mock_msg.edit.await_count == 2

    # player options autoplay toggle updates NP embed without passing ephemeral interaction.message
    options_view = PlayerOptionsMenuView(player)
    options_select = options_view.children[0]
    options_select._values = ["autoplay"]  # type: ignore[attr-defined]
    ephemeral_menu_msg = AsyncMock(spec=discord.Message)
    opt_interaction = AsyncMock(spec=discord.Interaction)
    opt_interaction.message = ephemeral_menu_msg
    opt_interaction.user = MagicMock(spec=discord.Member)
    opt_interaction.response.defer = AsyncMock()
    opt_interaction.followup.send = AsyncMock()

    await options_select.callback(opt_interaction)
    ephemeral_menu_msg.edit.assert_awaited_once_with(view=options_view)
    player.update_now_playing_embed.assert_awaited_once_with(user=opt_interaction.user)

    # preset select updates NP embed without passing ephemeral interaction.message
    player.update_now_playing_embed.reset_mock()
    preset_view = PresetSelectView(player)
    preset_select = preset_view.children[0]
    preset_select._values = ["8d"]  # type: ignore[attr-defined]
    preset_msg = AsyncMock(spec=discord.Message)
    preset_interaction = AsyncMock(spec=discord.Interaction)
    preset_interaction.message = preset_msg
    preset_interaction.user = MagicMock(spec=discord.Member)
    preset_interaction.response.defer = AsyncMock()
    preset_interaction.followup.send = AsyncMock()

    await preset_select.callback(preset_interaction)
    player.update_now_playing_embed.assert_awaited_once_with(user=preset_interaction.user)

    # general settings modal defers and does not pass interaction.message to update_now_playing_embed
    player.update_now_playing_embed.reset_mock()
    general_modal = GeneralSettingsModal(player)
    general_modal.volume_input._value = "120"
    general_modal.speed_input._value = "1.0"
    gen_interaction = AsyncMock(spec=discord.Interaction)
    gen_interaction.message = ephemeral_menu_msg
    gen_interaction.user = MagicMock(spec=discord.Member)
    gen_interaction.response.defer = AsyncMock()
    gen_interaction.followup.send = AsyncMock()

    await general_modal.on_submit(gen_interaction)
    gen_interaction.response.defer.assert_awaited_once_with(ephemeral=True)
    player.set_volume.assert_awaited_once_with(120)
    player.update_now_playing_embed.assert_awaited_once_with(user=gen_interaction.user)

    # control view show_options sends ephemeral menu
    ctrl_view = MusicControlView(player)
    btn_interaction = AsyncMock(spec=discord.Interaction)
    btn_interaction.response.send_message = AsyncMock()
    await ctrl_view.show_options.callback(btn_interaction)
    btn_interaction.response.send_message.assert_awaited_once()
    assert btn_interaction.response.send_message.call_args.kwargs.get("ephemeral") is True


@pytest.mark.asyncio
async def test_filter_and_stop_command_handlers() -> None:
    cog = MusicCommands.__new__(MusicCommands)
    player, _mock_add, _mock_edit, _mock_remove, _mock_reset = _create_mock_player()
    player.stop = AsyncMock()

    mock_manager = MagicMock()
    mock_manager.get_or_create_player = AsyncMock(return_value=player)
    mock_manager.get_player = AsyncMock(return_value=player)
    cog.player_manager = mock_manager

    ctx = MagicMock(spec=commands.Context)
    sent_msg = AsyncMock(spec=discord.Message)
    ctx.send = AsyncMock(return_value=sent_msg)

    # stop clears queue and stops playback
    player.queue.put(MagicMock(spec=pomice.Track))
    await cog.stop.callback(cog, ctx)
    player.stop.assert_awaited_once()
    assert len(player.queue) == 0

    # filter equalizer assigns message on view
    await cog.equalizer.callback(cog, ctx)
    sent_view = ctx.send.call_args.kwargs["view"]
    assert isinstance(sent_view, EQSettingsView)
    assert sent_view.message is sent_msg

    # filter reset clears filters
    await cog.reset.callback(cog, ctx)
    assert player.speed == 1.0

    # filter vibrato rejects out-of-range frequency cleanly without calling player
    mock_manager.get_or_create_player.reset_mock()
    await cog.vibrato.callback(cog, ctx, frequency=20.0, depth=0.5)
    mock_manager.get_or_create_player.assert_not_awaited()

    # filter channelmix rejects out-of-range value cleanly without calling player
    await cog.channelmix.callback(cog, ctx, left_to_left=2.0, right_to_right=1.0, left_to_right=0.0, right_to_left=0.0)
    mock_manager.get_or_create_player.assert_not_awaited()
