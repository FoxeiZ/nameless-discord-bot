from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands
from nameless.custom.ui.dropdown import NamelessDropdown, NamelessDropdownView
from nameless.custom.ui.paginated_view import JumpToPageModal, NamelessPaginatedView, NavigationButton
from nameless.custom.ui.yes_no import NamelessYesNoPrompt


def _create_mock_context(author_id: int = 12345) -> MagicMock:
    """A context stand-in that answers `spec=commands.Context` and records calls.

    Annotated `MagicMock` rather than the real type so mock-only attributes stay
    visible; `MagicMock(spec=...)` is still accepted where the real type is expected.
    """
    ctx = MagicMock(spec=commands.Context)
    author = MagicMock(spec=discord.Member)
    author.id = author_id
    ctx.author = author
    ctx.send = AsyncMock()
    ctx.message = MagicMock(spec=discord.Message)
    ctx.message.edit = AsyncMock()
    return ctx


def _create_mock_interaction(user_id: int = 12345, is_done: bool = False) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    user = MagicMock(spec=discord.User)
    user.id = user_id
    interaction.user = user

    response = MagicMock(spec=discord.InteractionResponse)
    response.is_done.return_value = is_done
    response.defer = AsyncMock()
    response.send_message = AsyncMock()
    response.edit_message = AsyncMock()
    response.send_modal = AsyncMock()
    interaction.response = response

    followup = MagicMock(spec=discord.Webhook)
    followup.send = AsyncMock()
    interaction.followup = followup

    return interaction


@pytest.mark.asyncio
async def test_paginated_view_navigation() -> None:
    ctx = _create_mock_context()
    view = NamelessPaginatedView(ctx=ctx, timeout=60)
    embeds = [
        discord.Embed(title="Page 1"),
        discord.Embed(title="Page 2"),
        discord.Embed(title="Page 3"),
    ]
    view.add_pages(embeds)
    mock_msg = MagicMock(spec=discord.Message)
    mock_msg.edit = AsyncMock()
    view.message = mock_msg

    assert view.max_page == 3
    assert view.current_page == 0

    # next page
    await view.next_page()
    assert view.current_page == 1
    mock_msg.edit.assert_awaited_with(embed=embeds[1], view=view)

    # next page again
    await view.next_page()
    assert view.current_page == 2

    # wrap around to page 0
    await view.next_page()
    assert view.current_page == 0

    # previous page wraps around to last page
    await view.previous_page()
    assert view.current_page == 2

    # go to first page
    await view.go_to_first_page()
    assert view.current_page == 0

    # go to last page
    await view.go_to_last_page()
    assert view.current_page == 2

    # direct jump
    await view.go_to_page(1)
    assert view.current_page == 1


@pytest.mark.asyncio
async def test_paginated_view_author_guard() -> None:
    ctx = _create_mock_context(author_id=100)
    view = NamelessPaginatedView(ctx=ctx, timeout=60, author_id=100)

    # authorized user
    authorized_interaction = _create_mock_interaction(user_id=100)
    assert await view.interaction_check(authorized_interaction) is True

    # unauthorized user
    unauthorized_interaction = _create_mock_interaction(user_id=999)
    assert await view.interaction_check(unauthorized_interaction) is False
    unauthorized_interaction.response.send_message.assert_awaited_once_with(
        "You cannot interact with this menu.",
        ephemeral=True,
    )


@pytest.mark.asyncio
async def test_paginated_view_timeout_disables_items() -> None:
    ctx = _create_mock_context()
    view = NamelessPaginatedView(ctx=ctx, timeout=60)
    view.add_predefined_buttons()
    mock_msg = MagicMock(spec=discord.Message)
    mock_msg.edit = AsyncMock()
    view.message = mock_msg

    await view.on_timeout()

    for item in view.children:
        assert isinstance(item, NavigationButton)
        assert item.disabled is True

    mock_msg.edit.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_navigation_button_modal_avoids_premature_defer() -> None:
    ctx = _create_mock_context()
    view = NamelessPaginatedView(ctx=ctx, timeout=60)
    embeds = [discord.Embed(title="P1"), discord.Embed(title="P2")]
    view.add_pages(embeds)
    btn = NavigationButton.go_to_page()
    btn._view = view

    interaction = _create_mock_interaction()
    await btn.callback(interaction)

    # modal was sent without deferring first
    interaction.response.send_modal.assert_awaited_once()
    interaction.response.defer.assert_not_awaited()


@pytest.mark.asyncio
async def test_jump_to_page_modal_submission() -> None:
    ctx = _create_mock_context()
    view = NamelessPaginatedView(ctx=ctx, timeout=60)
    embeds = [
        discord.Embed(title="Page 1"),
        discord.Embed(title="Page 2"),
        discord.Embed(title="Page 3"),
    ]
    view.add_pages(embeds)

    modal = JumpToPageModal(view=view)
    modal.page._value = "2"

    interaction = _create_mock_interaction()
    await modal.on_submit(interaction)

    # 1-indexed "2" becomes 0-indexed page 1
    assert view.current_page == 1
    interaction.response.edit_message.assert_awaited_once_with(embed=embeds[1], view=view)


@pytest.mark.asyncio
async def test_jump_to_page_modal_clamps_bounds() -> None:
    ctx = _create_mock_context()
    view = NamelessPaginatedView(ctx=ctx, timeout=60)
    embeds = [discord.Embed(title="P1"), discord.Embed(title="P2")]
    view.add_pages(embeds)

    modal = JumpToPageModal(view=view)
    modal.page._value = "999"

    interaction = _create_mock_interaction()
    await modal.on_submit(interaction)

    # clamped to max_page (2) -> 0-indexed page 1
    assert view.current_page == 1
    interaction.response.edit_message.assert_awaited_once_with(embed=embeds[1], view=view)


@pytest.mark.asyncio
async def test_jump_to_page_modal_invalid_input() -> None:
    ctx = _create_mock_context()
    view = NamelessPaginatedView(ctx=ctx, timeout=60)
    embeds = [discord.Embed(title="P1")]
    view.add_pages(embeds)

    modal = JumpToPageModal(view=view)
    modal.page._value = "not_a_number"

    interaction = _create_mock_interaction()
    await modal.on_submit(interaction)

    interaction.response.send_message.assert_awaited_once_with("Invalid page number entered.", ephemeral=True)


@pytest.mark.asyncio
async def test_dropdown_callback_and_followup_on_defer() -> None:
    dropdown = NamelessDropdown(placeholder="Pick one")
    dropdown.push_option(label="Option 1", value="1")

    def failing_callback(_interaction: discord.Interaction) -> str:
        return "Option selection failed"

    dropdown.push_callback(failing_callback)

    interaction = _create_mock_interaction(is_done=True)
    await dropdown.callback(interaction)

    # since interaction.response.is_done() is True, followup.send must be used
    interaction.followup.send.assert_awaited_once_with("Option selection failed", ephemeral=True)


@pytest.mark.asyncio
async def test_dropdown_view_guard_and_timeout() -> None:
    dropdown = NamelessDropdown()
    view = NamelessDropdownView(dropdown=dropdown, timeout=30, author_id=500)
    mock_msg = MagicMock(spec=discord.Message)
    mock_msg.edit = AsyncMock()
    view.message = mock_msg

    # check author authorization
    unauth = _create_mock_interaction(user_id=600)
    assert await view.interaction_check(unauth) is False
    unauth.response.send_message.assert_awaited_once_with("You cannot interact with this menu.", ephemeral=True)

    auth = _create_mock_interaction(user_id=500)
    assert await view.interaction_check(auth) is True

    # timeout
    await view.on_timeout()
    assert dropdown.disabled is True
    mock_msg.edit.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_yes_no_prompt_workflow() -> None:
    prompt = NamelessYesNoPrompt(timeout=15, author_id=777)
    mock_msg = MagicMock(spec=discord.Message)
    mock_msg.edit = AsyncMock()
    prompt.message = mock_msg

    # author guard
    unauth = _create_mock_interaction(user_id=888)
    assert await prompt.interaction_check(unauth) is False

    auth = _create_mock_interaction(user_id=777)
    assert await prompt.interaction_check(auth) is True

    # confirm button
    confirm_btn = cast("discord.ui.Button[NamelessYesNoPrompt]", prompt.children[0])
    await confirm_btn.callback(cast("discord.Interaction", auth))
    assert prompt.is_a_yes is True
    auth.followup.send.assert_awaited_once_with("Response received!")

    # timeout disables buttons
    await prompt.on_timeout()
    for child in prompt.children:
        assert isinstance(child, discord.ui.Button)
        assert child.disabled is True
    mock_msg.edit.assert_awaited_once_with(view=prompt)
