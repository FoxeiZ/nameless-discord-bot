"""Tests for the development supervisor's change filter.

The restart loop itself is exercised manually because it spawns processes. What
is worth pinning down is which paths count as a source change, since a filter
that is too broad restarts the bot on every log write and one that is too narrow
never restarts it at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dev


@pytest.mark.parametrize(
    "path",
    [
        "nameless/command/music/__init__.py",
        "nameless/config.py",
        "nameless/db/models/guild.py",
    ],
)
def test_source_files_trigger_a_restart(path: str) -> None:
    assert dev.should_restart(Path(path)) is True


@pytest.mark.parametrize(
    "path",
    [
        "nameless/__pycache__/config.cpython-312.pyc",
        "nameless/command/__pycache__/owner.cpython-312.pyc",
        "nameless/.git/index",
        "nameless/command/owner.py.swp",
    ],
)
def test_generated_and_temporary_files_are_ignored(path: str) -> None:
    assert dev.should_restart(Path(path)) is False


def test_bytecode_suffix_is_ignored_outside_pycache() -> None:
    # a stale .pyc left beside a module must not cause a restart loop
    assert dev.should_restart(Path("nameless/orphan.pyc")) is False


def test_watch_scope_is_the_package_only() -> None:
    # watching the repository root would restart on Downloads/ and nameless.db
    assert dev.WATCH_DIR.name == "nameless"
    assert dev.ENTRYPOINT.name == "bootstrapper.py"
