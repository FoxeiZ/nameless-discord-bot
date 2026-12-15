"""Guards on the cog registration contract.

A cog module declares one module-level attribute that the loader reads:
``REQUIRES_FULL_RESTART``, which states whether ``reload_extension`` is unsafe
for it, so ``/reload_commands`` can leave it for a process restart.

The mapping from module to config section is the module's own last path
component, so ``nameless/command/honeypot.py`` is gated by ``[honeypot]``. That
coupling is what makes a rename dangerous: renaming the file would leave the
section unreferenced and the cog enabled. The tests here are what turn that
silent failure into a failing build.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING

import nameless.command as command_package
import pytest
from nameless.config import NamelessCogConfig, NamelessConfig

if TYPE_CHECKING:
    from types import ModuleType


def _cog_modules() -> list[str]:
    """Every importable cog module in nameless.command, excluding private ones."""
    return [
        name
        for _, name, _ in pkgutil.iter_modules(command_package.__path__, command_package.__name__ + ".")
        if not name.rsplit(".", maxsplit=1)[-1].startswith("_")
    ]


def _declared_modules() -> list[tuple[str, ModuleType]]:
    importable: list[tuple[str, ModuleType]] = []
    for name in _cog_modules():
        module = importlib.import_module(name)
        if callable(getattr(module, "setup", None)):
            importable.append((name, module))
    return importable


def _section_for(cfg: NamelessConfig, module_name: str) -> object:
    return getattr(cfg, module_name.rsplit(".", maxsplit=1)[-1], None)


def test_every_cog_module_resolves_to_a_config_section() -> None:
    """A renamed or newly added cog must fail here rather than load silently."""
    cfg = NamelessConfig()
    problems = [
        f"{name} has no NamelessCogConfig section; expected [{'/'.join(name.split('.')[-1:])}]"
        for name, _ in _declared_modules()
        if not isinstance(_section_for(cfg, name), NamelessCogConfig)
    ]
    assert not problems, "\n".join(problems)


def test_every_cog_declares_the_restart_requirement() -> None:
    missing = [
        name
        for name, module in _declared_modules()
        if not isinstance(getattr(module, "REQUIRES_FULL_RESTART", None), bool)
    ]
    assert not missing, f"cog modules without a boolean REQUIRES_FULL_RESTART: {missing}"


def test_stateful_cogs_require_a_full_restart() -> None:
    """Voice and connection-holding cogs must not be reloaded in place."""
    expected_true = {
        "nameless.command.music",
        "nameless.command.music_downloader",
        "nameless.command.chatbot",
        "nameless.command.webradio",
    }

    declared = {name: module.REQUIRES_FULL_RESTART for name, module in _declared_modules()}

    wrongly_reloadable = [name for name in expected_true if declared.get(name) is not True]
    assert not wrongly_reloadable, (
        f"these hold live state and must set REQUIRES_FULL_RESTART = True: {wrongly_reloadable}"
    )


@pytest.mark.parametrize("name", ["nameless.command.general", "nameless.command.owner", "nameless.command.test"])
def test_stateless_cogs_allow_in_place_reload(name: str) -> None:
    module = importlib.import_module(name)
    assert module.REQUIRES_FULL_RESTART is False


def test_is_cog_enabled_reads_the_section_named_after_the_module() -> None:
    cfg = NamelessConfig()
    cfg.honeypot.enabled = False

    assert cfg.is_cog_enabled("honeypot") is False
    assert cfg.is_cog_enabled("nameless.command.honeypot") is False
    assert cfg.is_cog_enabled("general") is True


def test_is_cog_enabled_defaults_to_enabled_for_unknown_modules() -> None:
    # a module with no section must still register, or a new cog would vanish
    cfg = NamelessConfig()
    assert cfg.is_cog_enabled("some_future_cog") is True
