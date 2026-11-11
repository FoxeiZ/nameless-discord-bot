from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Self, override

import discord

if TYPE_CHECKING:
    from nameless import Nameless

__all__ = ["NamelessYesNoPrompt"]


class NamelessYesNoPrompt(discord.ui.View):
    """A simple Yes/No prompt."""

    def __init__(self, timeout: int = 15, author_id: int | None = None) -> None:
        super().__init__(timeout=timeout)
        self.author_id: int | None = author_id
        self.is_a_yes: bool = False
        self._message: discord.Message | None = None

    @property
    def message(self) -> discord.Message | None:
        return self._message

    @message.setter
    def message(self, value: discord.Message) -> None:
        self._message = value

    @discord.ui.button(label="Yep!", style=discord.ButtonStyle.green)
    async def confirm(self, interaction: discord.Interaction[Nameless], _btn: discord.ui.Button[Self]) -> None:
        self.is_a_yes = True
        await interaction.followup.send("Response received!")
        self.stop()

    @discord.ui.button(label="Nope!", style=discord.ButtonStyle.red)
    async def cancel(self, interaction: discord.Interaction[Nameless], _btn: discord.ui.Button[Self]) -> None:
        await interaction.followup.send("Response received!")
        self.stop()

    @override
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.author_id is not None and interaction.user.id != self.author_id:
            msg = "You cannot interact with this menu."
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return False
        await interaction.response.defer()
        return await super().interaction_check(interaction)

    @override
    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, (discord.ui.Button, discord.ui.Select)):
                item.disabled = True
        if self._message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self._message.edit(view=self)
