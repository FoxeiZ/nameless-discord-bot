from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

import pytest

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))


class _HasCallback(Protocol):
    """Anything Discord dispatches with a ``callback``: command, hybrid, or group."""

    @property
    def callback(self) -> object: ...


async def invoke_command(
    command: _HasCallback,
    cog: object,
    *args: object,
    **kwargs: object,
) -> None:
    """Call a command's callback directly, as Discord would, binding it to ``cog``.

    ``Command.callback`` is typed as ``CommandCallback[GroupT, P, T]``, a generic
    ``Callable`` alias whose parameters resolve to ``Unknown``, so a direct invocation
    reads as an unknown-signature call; a ``HybridCommand`` resolves to a union of two
    such callables, and a group to another type again. Rather than enumerate every
    Discord command class, this accepts anything that exposes ``callback`` and casts
    that to one plain coroutine callable. The narrowing lives here instead of as an
    ignore at each call site.

    The callback is the unbound function defined in the cog class, so ``cog`` is passed
    as its first argument explicitly, matching what Discord's dispatcher does. It is a
    separate parameter rather than the first of ``*args`` so a call site cannot silently
    forget it and fail only at runtime.
    """
    callback = cast("Callable[..., Awaitable[None]]", command.callback)
    await callback(cog, *args, **kwargs)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--skip-ffmpeg",
        action="store_true",
        default=False,
        help="skip tests that require ffmpeg",
    )
    parser.addoption(
        "--run-lyrics-api",
        action="store_true",
        default=False,
        help="run real lyrics API tests",
    )
    parser.addoption(
        "--only-run-lyrics-api",
        action="store_true",
        default=False,
        help="only run real lyrics API tests",
    )
    parser.addoption(
        "--run-ytdlp",
        action="store_true",
        default=False,
        help="run real yt-dlp download tests",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--only-run-lyrics-api"):
        selected: list[pytest.Item] = []
        deselected: list[pytest.Item] = []
        for item in items:
            if item.name == "test_real_lyrics_api":
                selected.append(item)
            else:
                deselected.append(item)
        items[:] = selected
        if deselected:
            config.hook.pytest_deselected(items=deselected)


@pytest.fixture
def requires_ffmpeg(request: pytest.FixtureRequest) -> None:
    if request.config.getoption("--skip-ffmpeg") or not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available or skipped via command line option")


@pytest.fixture
def run_lyrics_api(request: pytest.FixtureRequest) -> None:
    if not (request.config.getoption("--run-lyrics-api") or request.config.getoption("--only-run-lyrics-api")):
        pytest.skip("skipping real lyrics API tests (use --run-lyrics-api or --only-run-lyrics-api to run)")
        # pytest.param


@pytest.fixture
def run_ytdlp(request: pytest.FixtureRequest) -> None:
    if not request.config.getoption("--run-ytdlp"):
        pytest.skip("skipping real yt-dlp tests (use --run-ytdlp to run)")
