from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, Self, override

import discord
from discord.ui import Button, Modal, TextInput

if TYPE_CHECKING:
    from collections.abc import Iterable

    from discord.ext import commands

__all__ = ["JumpToPageModal", "NamelessPaginatedView", "NavigationButton"]


class JumpToPageModal(Modal):
    """Modal to ask for specific page."""

    page: TextInput[Self] = TextInput(
        label="Page number",
        default="1",
        placeholder="Enter page number...",
    )

    def __init__(
        self,
        view: NamelessPaginatedView,
        title: str = "Go to Page",
        timeout: int = 30,
    ) -> None:
        super().__init__(title=title, timeout=timeout)
        self.paginated_view: NamelessPaginatedView = view
        self.page.placeholder = f"Enter a page number (1-{view.max_page})..."

    @override
    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not self.paginated_view.pages:
            await interaction.response.defer()
            self.stop()
            return

        try:
            parsed_page = int(self.page.value)
        except ValueError:
            await interaction.response.send_message("Invalid page number entered.", ephemeral=True)
            self.stop()
            return

        # clamp 1-indexed user input to valid page bounds
        clamped_page = max(1, min(parsed_page, self.paginated_view.max_page))
        self.paginated_view.current_page = clamped_page - 1
        target_embed = self.paginated_view.get_page(self.paginated_view.current_page)
        await interaction.response.edit_message(embed=target_embed, view=self.paginated_view)
        self.stop()

    def get_value(self) -> int:
        """Get parsed page value. Will failsafe to 0."""
        try:
            return int(self.page.value)
        except ValueError:
            return 0


class NamelessPaginatedView(discord.ui.View):
    """nameless* custom paginated view."""

    def __init__(
        self,
        ctx: commands.Context[Any],
        timeout: int = 60,
        author_id: int | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.ctx: commands.Context[Any] = ctx
        self.author_id: int | None = author_id if author_id is not None else (ctx.author.id if ctx.author else None)
        self.pages: list[discord.Embed] = []
        self.current_page: int = 0
        self._current_message: discord.Message | None = None

    @property
    def max_page(self) -> int:
        return len(self.pages)

    def get_page(self, page_index: int) -> discord.Embed:
        if not self.pages:
            return discord.Embed()
        clamped_index = max(0, min(page_index, len(self.pages) - 1))
        return self.pages[clamped_index]

    @property
    def message(self) -> discord.Message:
        if not self._current_message:
            return self.ctx.message

        return self._current_message

    @message.setter
    def message(self, value: discord.Message) -> None:
        self._current_message = value

    def add_pages(self, pages: Iterable[discord.Embed]) -> None:
        self.pages.extend(pages)

    def add_predefined_buttons(self) -> None:
        self.add_item(NavigationButton.go_to_first_page())
        self.add_item(NavigationButton.back())
        self.add_item(NavigationButton.go_to_page())
        self.add_item(NavigationButton.next())
        self.add_item(NavigationButton.go_to_last_page())
        self.add_item(NavigationButton.end())

    def add_button(self, button: Button[Self]) -> None:
        self.add_item(button)

    async def next_page(self) -> None:
        if not self.pages:
            return
        if self.current_page + 1 >= len(self.pages):
            self.current_page = 0
        else:
            self.current_page += 1
        await self.message.edit(embed=self.get_page(self.current_page), view=self)

    async def previous_page(self) -> None:
        if not self.pages:
            return
        if self.current_page - 1 < 0:
            self.current_page = len(self.pages) - 1
        else:
            self.current_page -= 1
        await self.message.edit(embed=self.get_page(self.current_page), view=self)

    async def go_to_first_page(self) -> None:
        if not self.pages:
            return
        self.current_page = 0
        await self.message.edit(embed=self.get_page(0), view=self)

    async def go_to_last_page(self) -> None:
        if not self.pages:
            return
        self.current_page = len(self.pages) - 1
        await self.message.edit(embed=self.get_page(-1), view=self)

    async def go_to_page(self, page: int) -> None:
        if not self.pages:
            return
        clamped_page = max(0, min(page, len(self.pages) - 1))
        self.current_page = clamped_page
        await self.message.edit(embed=self.get_page(self.current_page), view=self)

    async def start(self) -> bool:
        first_page = self.get_page(0)
        self.message = await self.ctx.send(embed=first_page, view=self)
        return await self.wait()

    async def end(self) -> None:
        self.stop()
        await self.message.edit(view=None)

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
        if self._current_message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self._current_message.edit(view=self)


class NavigationButton(Button[NamelessPaginatedView]):
    NEXT_PAGE_ID: str = "0"
    PREVIOUS_PAGE_ID: str = "1"
    GO_TO_FIRST_PAGE_ID: str = "2"
    GO_TO_LAST_PAGE_ID: str = "3"
    GO_TO_PAGE_ID: str = "4"
    END_ID: str = "5"

    def __init__(self, *args: object, **kwargs: object):
        super().__init__(*args, **kwargs)
        self._view: NamelessPaginatedView | None = None

    @override
    async def callback(self, interaction: discord.Interaction) -> None:
        if not self.view:
            raise ValueError("View not set for button")

        if self.custom_id == self.GO_TO_PAGE_ID:
            modal = JumpToPageModal(view=self.view, title="Go to Page", timeout=30)
            await interaction.response.send_modal(modal)
            return

        await interaction.response.defer()

        match self.custom_id:
            case self.NEXT_PAGE_ID:
                await self.view.next_page()
            case self.PREVIOUS_PAGE_ID:
                await self.view.previous_page()
            case self.GO_TO_FIRST_PAGE_ID:
                await self.view.go_to_first_page()
            case self.GO_TO_LAST_PAGE_ID:
                await self.view.go_to_last_page()
            case self.END_ID:
                await self.view.end()
            case _:
                raise ValueError("Invalid button")

    @classmethod
    def create_button(
        cls,
        label: str | None,
        custom_id: str | None,
        emoji: discord.Emoji | discord.PartialEmoji | str | None = None,
        *,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls(
            style=discord.ButtonStyle.gray,
            label=label if with_label else None,
            custom_id=custom_id,
            emoji=emoji if with_emote else None,
            disabled=with_disabled,
            **kwargs,
        )

    @classmethod
    def back(
        cls,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls.create_button(
            "Back",
            cls.PREVIOUS_PAGE_ID,
            "⬅️",
            with_label=with_label,
            with_emote=with_emote,
            with_disabled=with_disabled,
            **kwargs,
        )

    @classmethod
    def next(
        cls,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls.create_button(
            "Next",
            cls.NEXT_PAGE_ID,
            "➡️",
            with_label=with_label,
            with_emote=with_emote,
            with_disabled=with_disabled,
            **kwargs,
        )

    @classmethod
    def go_to_first_page(
        cls,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls.create_button(
            "First Page",
            cls.GO_TO_FIRST_PAGE_ID,
            "⏮️",
            with_label=with_label,
            with_emote=with_emote,
            with_disabled=with_disabled,
            **kwargs,
        )

    @classmethod
    def go_to_last_page(
        cls,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls.create_button(
            "Last Page",
            cls.GO_TO_LAST_PAGE_ID,
            "⏭️",
            with_label=with_label,
            with_emote=with_emote,
            with_disabled=with_disabled,
            **kwargs,
        )

    @classmethod
    def go_to_page(
        cls,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls.create_button(
            "Page Selection",
            cls.GO_TO_PAGE_ID,
            "🔢",
            with_label=with_label,
            with_emote=with_emote,
            with_disabled=with_disabled,
            **kwargs,
        )

    @classmethod
    def end(
        cls,
        with_label: bool = False,
        with_emote: bool = True,
        with_disabled: bool = False,
        **kwargs: object,
    ) -> Self:
        return cls.create_button(
            "End",
            cls.END_ID,
            "⏹️",
            with_label=with_label,
            with_emote=with_emote,
            with_disabled=with_disabled,
            **kwargs,
        )
