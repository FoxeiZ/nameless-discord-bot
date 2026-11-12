"""Guards on the cog registration contract.

A cog module declares two module-level attributes that the loader reads:

``COG_CONFIG_KEY``
    which config section governs whether the cog loads.
``REQUIRES_FULL_RESTART``
    whether ``reload_extension`` is unsafe for it, so ``/reload_commands`` must
    leave it for a process restart.

Both are module-level because the loader inspects the module, not an instance.
These tests fail loudly if either drifts from the cogs that actually exist.
"""

from __future__ import annotations

import importlib
import pkgutil

import nameless.command as command_package
import pytest
from nameless.config import NamelessCogConfig, NamelessConfig


def _cog_modules() -> list[str]:
    """Every importable cog module in nameless.command, excluding private ones."""
    return [
        name
        for _, name, _ in pkgutil.iter_modules(command_package.__path__, command_package.__name__ + ".")
        if not name.rsplit(".", maxsplit=1)[-1].startswith("_")
    ]


def _declared_modules() -> list[tuple[str, object]]:
    importable: list[tuple[str, object]] = []
    for name in _cog_modules():
        module = importlib.import_module(name)
        if callable(getattr(module, "setup", None)):
            importable.append((name, module))
    return importable


def test_every_cog_declares_a_config_key() -> None:
    missing = [name for name, module in _declared_modules() if not getattr(module, "COG_CONFIG_KEY", None)]
    assert not missing, f"cog modules without COG_CONFIG_KEY: {missing}"


def test_every_config_key_resolves_to_a_cog_section() -> None:
    """A typo or a renamed file must not silently detach a cog from its config."""
    cfg = NamelessConfig()
    problems: list[str] = []

    for name, module in _declared_modules():
        key = module.COG_CONFIG_KEY
        section = getattr(cfg, key, None)
        if not isinstance(section, NamelessCogConfig):
            problems.append(f"{name} declares COG_CONFIG_KEY={key!r} but no NamelessCogConfig section exists")

    assert not problems, "\n".join(problems)


def test_config_key_governs_a_renamed_module() -> None:
    """The point of the key: renaming a file must not re-enable a disabled cog."""
    cfg = NamelessConfig()
    cfg.honeypot.enabled = False

    # the old name-based lookup would load this, because no section matches it
    assert cfg.is_cog_enabled("honeypot_moderation") is True
    # the declared key keeps it governed by the section the cog actually owns
    assert cfg.is_cog_enabled("honeypot_moderation", "honeypot") is False


def test_every_cog_declares_the_restart_requirement() -> None:
    missing = [
        name
        for name, module in _declared_modules()
        if not isinstance(getattr(module, "REQUIRES_FULL_RESTART", None), bool)
    ]
    assert not missing, f"cog modules without a boolean REQUIRES_FULL_RESTART: {missing}"


def test_stateful_cogs_require_a_full_restart() -> None:
    """Voice and connection-holding cogs must not be reloaded in place."""
    expected_true = {"nameless.command.music", "nameless.command.music_downloader", "nameless.command.chatbot"}

    declared = {name: module.REQUIRES_FULL_RESTART for name, module in _declared_modules()}

    wrongly_reloadable = [name for name in expected_true if declared.get(name) is not True]
    assert not wrongly_reloadable, (
        f"these hold live state and must set REQUIRE_FULL_RESTART = True: {wrongly_reloadable}"
    )


@pytest.mark.parametrize("name", ["nameless.command.general", "nameless.command.owner", "nameless.command.test"])
def test_stateless_cogs_allow_in_place_reload(name: str) -> None:
    module = importlib.import_module(name)
    assert module.REQUIRES_FULL_RESTART is False
