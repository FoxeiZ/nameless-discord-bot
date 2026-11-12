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

import os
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

# editors write several events per save; collapse a burst into one restart
DEBOUNCE_SECONDS = 1.0
# grace period before a restarted bot is allowed to bind the same session
RESTART_DELAY_SECONDS = 1.5

IGNORED_PARTS = {"__pycache__", ".git", ".venv", "venv"}
IGNORED_SUFFIXES = (".pyc", ".pyo", ".swp", ".tmp")


def should_restart(path: Path) -> bool:
    """Whether a changed path is source we want to reload."""
    if any(part in IGNORED_PARTS for part in path.parts):
        return False
    return not path.name.endswith(IGNORED_SUFFIXES)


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
    """Start the bot as a child process, inheriting this terminal."""
    # args are module constants, never user input
    return subprocess.Popen([sys.executable, str(ENTRYPOINT)], cwd=str(PROJECT_ROOT))  # noqa: S603


def terminate(child: subprocess.Popen[bytes]) -> None:
    """Stop the child, escalating if it ignores the polite request."""
    if child.poll() is not None:
        return

    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)


def main() -> int:
    handler = SourceChangeHandler()
    observer = Observer()
    observer.schedule(handler, str(WATCH_DIR), recursive=True)
    observer.start()

    print(f"[dev] supervising {WATCH_DIR.name}/", flush=True)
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
