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


def test_watch_scope_is_the_package_plus_config() -> None:
    # watching the whole repository recursively would restart on Downloads/ and logs
    assert dev.WATCH_DIR.name == "nameless"
    assert dev.ENTRYPOINT.name == "bootstrapper.py"
    assert frozenset({"nameless.toml", "nameless.example.toml"}) == dev.CONFIG_FILES


@pytest.mark.parametrize("name", ["nameless.toml", "nameless.example.toml"])
def test_config_edits_trigger_a_restart(name: str) -> None:
    # config is read once at import, so only a restart makes an edit take effect
    assert dev.should_restart(dev.PROJECT_ROOT / name) is True


def test_config_file_elsewhere_does_not_trigger_a_restart() -> None:
    # a nameless.toml nested in some subdirectory is not the file that is read
    assert dev.should_restart(dev.WATCH_DIR / "nameless.toml") is False


@pytest.mark.parametrize("name", ["nameless.db", "nameless.cache", "uv.lock", "README.md"])
def test_other_root_files_are_ignored(name: str) -> None:
    # the root watch exists only for the config files; databases and logs must not
    # restart the bot, or it would restart on every write it makes itself
    assert dev.should_restart(dev.PROJECT_ROOT / name) is False
