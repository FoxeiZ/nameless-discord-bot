from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from typing import Self, override

import discord
from discord import ui

__all__ = ["NamelessDropdown", "NamelessDropdownView"]


_DropdownCallback = Callable[[discord.Interaction], str | None]
"""
A callback for a dropdown.

Parameters:
-----------
interaction: `discord.Interaction`
    The interaction object.

Returns:
--------
`str` | `None`
    Return with a string to mark it as an error message, otherwise None.
"""


class NamelessDropdown(ui.Select[ui.View]):
    """nameless* custom dropdown."""

    def __init__(
        self,
        custom_id: str | None = None,
        placeholder: str | None = "Select an option",
        min_values: int = 1,
        max_values: int = 1,
        disabled: bool = False,
    ):
        assert min_values >= 1
        assert max_values >= 1
        assert min_values <= max_values

        self._callback: list[_DropdownCallback] = []

        if custom_id is None:
            custom_id = "nameless-dropdown-" + os.urandom(16).hex()

        super().__init__(
            custom_id=custom_id,
            placeholder=placeholder,
            min_values=min_values,
            max_values=max_values,
            disabled=disabled,
            options=[],
        )

    def push_callback(self, callback: _DropdownCallback) -> Self:
        self._callback.append(callback)
        return self

    @override
    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        for callback in self._callback:
            error = callback(interaction)
            if error:
                if interaction.response.is_done():
                    await interaction.followup.send(error, ephemeral=True)
                else:
                    await interaction.response.send_message(error, ephemeral=True)
                return

        if self.view is not None:
            self.view.stop()

    def push_option(
        self,
        *,
        label: str,
        value: str = "",
        description: str | None = None,
        emoji: str | discord.Emoji | discord.PartialEmoji | None = None,
        default: bool = False,
    ) -> Self:
        self.add_option(
            label=label,
            value=value,
            description=description,
            emoji=emoji,
            default=default,
        )
        return self


class NamelessDropdownView(discord.ui.View):
    """nameless* custom dropdown container view with author check and timeout handling."""

    def __init__(
        self,
        dropdown: NamelessDropdown | None = None,
        timeout: int = 60,
        author_id: int | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id: int | None = author_id
        self._message: discord.Message | None = None
        if dropdown is not None:
            self.add_item(dropdown)

    @property
    def message(self) -> discord.Message | None:
        return self._message

    @message.setter
    def message(self, value: discord.Message) -> None:
        self._message = value

    @override
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.author_id is not None and interaction.user.id != self.author_id:
            msg = "You cannot interact with this menu."
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return False
        return True

    @override
    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, (discord.ui.Button, discord.ui.Select)):
                item.disabled = True
        if self._message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self._message.edit(view=self)
