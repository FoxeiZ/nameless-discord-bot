"""Development supervisor that restarts the bot when source files change.

The watcher must live outside the bot process. A watcher inside the event loop
cannot replace the process image without taking itself down, and it dies with the
bot exactly when a restart is most wanted, so this runs as the parent and the bot
runs as a child.

Run with ``uv run python dev.py``. A file change under ``nameless/`` terminates
the child and starts a fresh one; nothing is reloaded in place, so a restart
always begins from a clean import with no stale classes or half-closed clients.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

PROJECT_ROOT = Path(__file__).resolve().parent
WATCH_DIR = PROJECT_ROOT / "nameless"
ENTRYPOINT = PROJECT_ROOT / "bootstrapper.py"

# config is read once at import, so a restart is what makes an edit take effect.
# these are watched at the project root rather than as individual files, because
# editors commonly save by writing a temporary file and renaming it, which breaks
# a watch bound to the original file's identity.
CONFIG_FILES = frozenset({"nameless.toml", "nameless.example.toml"})

# editors write several events per save; collapse a burst into one restart
DEBOUNCE_SECONDS = 1.0
# grace period before a restarted bot is allowed to bind the same session
RESTART_DELAY_SECONDS = 1.5

IGNORED_PARTS = {"__pycache__", ".git", ".venv", "venv"}


def should_restart(path: Path) -> bool:
    """Whether a changed path is something a restart would pick up.

    Accepts absolute or relative paths: watchdog reports absolute ones, but
    resolving here keeps the decision identical when the path is relative.
    """
    try:
        relative = path.resolve().relative_to(PROJECT_ROOT)
    except ValueError:
        return False

    if len(relative.parts) == 1 and relative.name in CONFIG_FILES:
        return True

    if not relative.parts or relative.parts[0] != WATCH_DIR.name:
        return False

    if any(part in IGNORED_PARTS for part in relative.parts):
        return False
    # only Python source under the package is loadable; databases, logs and stray
    # data files there must not restart the bot
    return relative.suffix == ".py"


class SourceChangeHandler(FileSystemEventHandler):
    """Signals the supervisor when a source file changes."""

    def __init__(self) -> None:
        self._changed = threading.Event()

    def request_restart(self) -> None:
        self._changed.set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._changed.wait(timeout)

    def clear(self) -> None:
        self._changed.clear()

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        if should_restart(Path(str(event.src_path))):
            self._changed.set()


def spawn() -> subprocess.Popen[bytes]:
    """Start the bot as a child process in its own process group."""
    # args are module constants, never user input
    if sys.platform == "win32":
        return subprocess.Popen(  # noqa: S603
            [sys.executable, str(ENTRYPOINT)],
            cwd=str(PROJECT_ROOT),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    return subprocess.Popen(  # noqa: S603
        [sys.executable, str(ENTRYPOINT)],
        cwd=str(PROJECT_ROOT),
        start_new_session=True,
    )


def _kill_process_tree(child: subprocess.Popen[bytes]) -> None:
    """Force-terminate the child and any descendant processes such as Lavalink."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError):
            subprocess.run(  # noqa: S603
                ["taskkill", "/F", "/T", "/PID", str(child.pid)],  # noqa: S607
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    else:
        killpg = getattr(os, "killpg", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if callable(killpg) and isinstance(sigkill, int):
            with contextlib.suppress(OSError):
                killpg(child.pid, sigkill)

    if child.poll() is None:
        with contextlib.suppress(OSError):
            child.kill()


def terminate(child: subprocess.Popen[bytes]) -> None:
    """Stop the child gracefully so Nameless.close() runs, escalating to a tree kill."""
    if child.poll() is not None:
        return

    # on Windows, Popen.terminate() calls TerminateProcess and skips Python cleanup;
    # sending CTRL_BREAK_EVENT to the child's process group lets Nameless.close()
    # stop embedded child services like Lavalink cleanly
    graceful_signal = signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT
    try:
        child.send_signal(graceful_signal)
    except OSError:
        child.terminate()

    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        _kill_process_tree(child)
        child.wait(timeout=5)


def main() -> int:
    handler = SourceChangeHandler()
    observer = Observer()
    # source tree recursively, plus the project root for the two config files;
    # the root is not recursive so Downloads/, .venv/ and logs stay out of scope
    observer.schedule(handler, str(WATCH_DIR), recursive=True)
    observer.schedule(handler, str(PROJECT_ROOT), recursive=False)
    observer.start()

    print(f"[dev] supervising {WATCH_DIR.name}/ and {', '.join(sorted(CONFIG_FILES))}", flush=True)
    child = spawn()

    try:
        while True:
            # a crash is not a reason to exit: keep the supervisor alive so the
            # next fix re-triggers a start instead of requiring a manual run
            if child.poll() is not None:
                print(f"[dev] bot exited with code {child.returncode}, waiting for a change", flush=True)
                handler.wait(timeout=None)
                handler.clear()

            elif handler.wait(timeout=0.5):
                handler.clear()
                # coalesce the burst of events a single save produces
                time.sleep(DEBOUNCE_SECONDS)
                handler.clear()
                print("[dev] change detected, restarting", flush=True)
                terminate(child)
                time.sleep(RESTART_DELAY_SECONDS)

            else:
                continue

            child = spawn()

    except KeyboardInterrupt:
        print("\n[dev] stopping", flush=True)
    finally:
        observer.stop()
        observer.join()
        terminate(child)

    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    raise SystemExit(main())
