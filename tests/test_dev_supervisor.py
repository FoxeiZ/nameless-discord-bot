"""Tests for the development supervisor's change filter.

The restart loop itself is exercised manually because it spawns processes. What
is worth pinning down is which paths count as a source change, since a filter
that is too broad restarts the bot on every log write and one that is too narrow
never restarts it at all.
"""

from __future__ import annotations

import signal
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dev
from nameless.nameless import _forward_sigbreak_to_sigint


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


def test_spawn_uses_isolated_process_group() -> None:
    fake_proc = MagicMock(spec=subprocess.Popen)
    with patch.object(dev.subprocess, "Popen", return_value=fake_proc) as mock_popen:
        result = dev.spawn()

    assert result is fake_proc
    kwargs = mock_popen.call_args.kwargs
    if sys.platform == "win32":
        assert kwargs["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert kwargs["start_new_session"] is True


def test_terminate_sends_graceful_signal_instead_of_terminate() -> None:
    child = MagicMock(spec=subprocess.Popen)
    child.poll.return_value = None
    child.wait.return_value = 0

    dev.terminate(child)

    expected_signal = signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT
    child.send_signal.assert_called_once_with(expected_signal)
    child.terminate.assert_not_called()
    child.kill.assert_not_called()


def test_terminate_escalates_to_process_tree_kill_on_timeout() -> None:
    child = MagicMock(spec=subprocess.Popen)
    child.pid = 42424
    child.poll.side_effect = [None, None]
    child.wait.side_effect = [subprocess.TimeoutExpired(cmd="bot", timeout=10), 1]

    if sys.platform == "win32":
        with patch.object(dev.subprocess, "run") as mock_run:
            dev.terminate(child)
        mock_run.assert_called_once_with(
            ["taskkill", "/F", "/T", "/PID", "42424"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        child.kill.assert_called_once()
    else:
        with patch.object(dev.os, "killpg", create=True) as mock_killpg:
            dev.terminate(child)
        mock_killpg.assert_called_once_with(42424, signal.SIGKILL)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows CTRL_BREAK_EVENT teardown test")
def test_windows_ctrl_break_runs_asyncio_cleanup_handler(tmp_path: Path) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows CTRL_BREAK_EVENT teardown test")
    marker = tmp_path / "closed.txt"
    child_script = (
        "import asyncio, signal\n"
        "from pathlib import Path\n"
        "from nameless.nameless import _forward_sigbreak_to_sigint\n"
        "signal.signal(signal.SIGBREAK, _forward_sigbreak_to_sigint)\n"
        "class FakeBot:\n"
        "    async def __aenter__(self): return self\n"
        "    async def __aexit__(self, *a):\n"
        f"        Path({str(marker)!r}).write_text('closed', encoding='utf-8')\n"
        "async def runner():\n"
        "    async with FakeBot():\n"
        "        print('READY', flush=True)\n"
        "        await asyncio.sleep(30)\n"
        "try:\n"
        "    asyncio.run(runner())\n"
        "except KeyboardInterrupt:\n"
        "    pass\n"
    )
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", child_script],
        cwd=str(dev.PROJECT_ROOT),
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().decode("utf-8").strip() == "READY"

    dev.terminate(proc)

    assert proc.returncode == 0
    assert marker.read_text(encoding="utf-8") == "closed"


def test_forward_sigbreak_raises_sigint() -> None:
    with patch("nameless.nameless.signal.raise_signal") as mock_raise:
        _forward_sigbreak_to_sigint(0, None)
    mock_raise.assert_called_once_with(signal.SIGINT)
