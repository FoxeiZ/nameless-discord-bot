from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import subprocess
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

import aiohttp

from nameless.config import ensure_webradio_ws_secret

if TYPE_CHECKING:
    from nameless.config import LavalinkHostSettings
    from nameless.nameless import Nameless

logger = logging.getLogger(__name__)

__all__ = ["LavalinkService"]

CWD = Path(__file__).parent / "bin"
LAVALINK_URL = "https://github.com/lavalink-devs/Lavalink/releases/latest/download/Lavalink.jar"
LAVARADIO_RELEASES_URL = "https://api.github.com/repos/FoxeiZ/nameless-discord-bot/releases?per_page=10"
LAVALINK_BIN = CWD / "Lavalink.jar"
LAVALINK_CONFIG = CWD / "application.yml"
DEFAULT_LAVALINK_CONFIG = CWD / "application.example.yml"

OAUTH_PATTERN = re.compile(r"YoutubeOauth2Handler\s+[-:]\s+(?P<message>.*)", re.IGNORECASE)
OAUTH_CODE_PATTERN = re.compile(r"\b(?:[A-Z0-9]{3}-[A-Z0-9]{3}-[A-Z0-9]{4}|[A-Z0-9]{4}-[A-Z0-9]{4})\b", re.IGNORECASE)


class LavalinkService:
    def __init__(
        self,
        bot: Nameless,
        settings: LavalinkHostSettings | None = None,
    ) -> None:
        self.bot = bot
        self.settings = settings or bot.config.music.host_settings
        self._process: asyncio.subprocess.Process | None = None
        self._start_task: asyncio.Task[None] | None = None
        self._monitor_tasks: list[asyncio.Task[None]] = []
        self._stop_event = asyncio.Event()
        self._is_running = False

    @property
    def is_running(self) -> bool:
        return self._is_running

    def start_background(self) -> asyncio.Task[None] | None:
        if not self.settings.auto_start:
            logger.debug("Lavalink auto-start is disabled in configuration.")
            return None

        if self._start_task is not None and not self._start_task.done():
            logger.warning("Lavalink background service is already starting or running.")
            return self._start_task

        self._stop_event.clear()
        self._start_task = self.bot.loop.create_task(self._run_lavalink())
        return self._start_task

    async def _run_lavalink(self) -> None:
        logger.info("Starting Lavalink server in background...")
        try:
            await self._ensure_config()
            await self._ensure_jar()
            await self._check_plugin_version(self.settings.auto_update)
            await self._ensure_lavaradio_plugin()
            self._is_running = True
            logger.info("Lavalink server process initiated.")
            await self._start_process()
        except asyncio.CancelledError:
            logger.info("Lavalink start task cancelled.")
            raise
        except Exception:
            logger.exception("Failed to start Lavalink server")
        finally:
            self._is_running = False

    @staticmethod
    def _close_process_transport(proc: asyncio.subprocess.Process) -> None:
        """Close the subprocess transport explicitly so Windows ProactorEventLoop does not leak pipes on exit."""
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()

    def _build_process_env(self) -> dict[str, str]:
        env = os.environ.copy()
        webradio_cfg = self.bot.config.webradio
        if webradio_cfg.enabled:
            env["WEBRADIO_WS_HOST"] = webradio_cfg.ws_host
            env["WEBRADIO_WS_PORT"] = str(webradio_cfg.ws_port)
            env["WEBRADIO_WS_SECRET"] = ensure_webradio_ws_secret(webradio_cfg)

        oauth_enabled = self.settings.youtube_oauth_enabled
        refresh_token = (
            self.settings.youtube_oauth_refresh_token or os.getenv("YOUTUBE_OAUTH_REFRESH_TOKEN") or ""
        ).strip()
        if oauth_enabled is False:
            env["PLUGINS_YOUTUBE_OAUTH_ENABLED"] = "false"
            env["YOUTUBE_OAUTH_REFRESH_TOKEN"] = ""
            env.pop("PLUGINS_YOUTUBE_OAUTH_REFRESH_TOKEN", None)
        else:
            env["YOUTUBE_OAUTH_REFRESH_TOKEN"] = refresh_token
            if oauth_enabled is True or refresh_token:
                env["PLUGINS_YOUTUBE_OAUTH_ENABLED"] = "true"
            if refresh_token:
                env["PLUGINS_YOUTUBE_OAUTH_REFRESH_TOKEN"] = refresh_token
        return env

    async def _start_process(self) -> None:
        while not self._stop_event.is_set():
            env = self._build_process_env()

            spawn_kwargs: dict[str, object] = {
                "cwd": CWD,
                "env": env,
                "stdout": asyncio.subprocess.PIPE,
                "stdin": asyncio.subprocess.DEVNULL,
                "stderr": asyncio.subprocess.STDOUT,
            }
            if os.name == "nt":
                # isolate java in its own process group so CTRL_BREAK_EVENT sent by dev.py to the bot
                # does not kill Oracle's javapath\java.exe shim prematurely and orphan the child JDK JVM
                spawn_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                spawn_kwargs["start_new_session"] = True

            self._process = await asyncio.create_subprocess_exec(
                "java",
                "-jar",
                LAVALINK_BIN.name,
                **spawn_kwargs,  # type: ignore[arg-type]
            )

            for task in self._monitor_tasks:
                if not task.done():
                    task.cancel()
            self._monitor_tasks.clear()

            if self._process.stdout is not None:
                self._monitor_tasks.append(
                    self.bot.loop.create_task(self._monitor_lavalink_output(self._process.stdout))
                )

            await self._process.wait()
            self._close_process_transport(self._process)
            if self._stop_event.is_set():
                break

            logger.warning("Lavalink server stopped. Restarting in 5 seconds...")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=5)

    async def _terminate_process(self, proc: asyncio.subprocess.Process) -> None:
        try:
            if proc.returncode is not None:
                return

            if os.name == "nt":
                # on Windows, PATH 'java' is often Oracle's javapath shim which spawns the real JDK
                # java.exe as a child process; proc.terminate() only kills the shim and orphans the JVM,
                # while CTRL_C_EVENT is ignored inside dev.py's CREATE_NEW_PROCESS_GROUP
                with contextlib.suppress(OSError):
                    killer = await asyncio.create_subprocess_exec(
                        "taskkill",
                        "/F",
                        "/T",
                        "/PID",
                        str(proc.pid),
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    try:
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(killer.wait(), timeout=5)
                    finally:
                        self._close_process_transport(killer)

                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        proc.kill()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=5)
                return

            killpg = getattr(os, "killpg", None)
            sigint = getattr(signal, "SIGINT", None)
            sigterm = getattr(signal, "SIGTERM", None)
            sigkill = getattr(signal, "SIGKILL", None)
            steps: list[tuple[int | None, float]] = [(sigint, 5.0), (sigterm, 5.0), (sigkill, 1.0)]
            for sig, timeout in steps:
                if callable(killpg) and isinstance(sig, int):
                    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                        killpg(proc.pid, sig)
                elif sig == sigkill:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        proc.kill()
                else:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        proc.terminate()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=timeout)
                if proc.returncode is not None:
                    break
        finally:
            self._close_process_transport(proc)

    async def stop(self) -> None:
        was_active = (
            self._is_running
            or self._process is not None
            or (self._start_task is not None and not self._start_task.done())
            or bool(self._monitor_tasks)
        )
        self._stop_event.set()

        with contextlib.suppress(ProcessLookupError, ConnectionResetError, ConnectionRefusedError):
            if self._process is not None:
                await self._terminate_process(self._process)
            self._process = None

        monitor_tasks = list(self._monitor_tasks)
        self._monitor_tasks.clear()
        for monitor_task in monitor_tasks:
            if not monitor_task.done():
                monitor_task.cancel()
        if monitor_tasks:
            await asyncio.gather(*monitor_tasks, return_exceptions=True)

        if self._start_task is not None and not self._start_task.done():
            self._start_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._start_task
            self._start_task = None

        # yield once so Windows ProactorEventLoop runs transport connection_lost callbacks before loop close
        if was_active:
            await asyncio.sleep(0)

        self._is_running = False
        if was_active:
            logger.info("Lavalink server stopped.")

    async def _monitor_lavalink_output(self, stream: asyncio.StreamReader) -> None:
        oauth_error_logged = False
        while True:
            line = await stream.readline()
            if not line:
                break

            try:
                decoded = line.decode("utf-8").strip()
                match = OAUTH_PATTERN.search(decoded)
                if match:
                    raw_message = match.group("message")
                    lower_message = raw_message.lower()
                    if "code" in lower_message and re.search(OAUTH_CODE_PATTERN, raw_message):
                        logger.warning("Lavalink YouTube OAuth2: %s", raw_message)
                    elif "token retrieved successfully" in lower_message:
                        logger.info("Lavalink YouTube OAuth2: %s", raw_message)
                        logger.info(
                            "Lavalink YouTube OAuth2 setup complete. You may now close the browser window.",
                        )
                        logger.info(
                            "Save the retrieved refresh token to YOUTUBE_OAUTH_REFRESH_TOKEN in .env "
                            "(or youtube_oauth_refresh_token under [music.host_settings] in nameless.toml) "
                            "to skip reauthorization on restart; no need to edit application.yml."
                        )
                    else:
                        logger.info("Lavalink YouTube OAuth2: %s", raw_message)
                elif "status code for oauth2 token fetch" in decoded:
                    if not oauth_error_logged:
                        oauth_error_logged = True
                        logger.error("Lavalink YouTube OAuth2: %s", decoded)
                        if ": 400" in decoded:
                            logger.error(
                                "Lavalink will not restart until YouTube OAuth2 is fixed. HTTP 400 usually "
                                "means invalid_grant (revoked/expired token, stray quotes or whitespace, or a "
                                "token minted by a different Google OAuth client instead of youtube-plugin's "
                                "device flow). Update or clear YOUTUBE_OAUTH_REFRESH_TOKEN in .env (or "
                                "[music.host_settings].youtube_oauth_refresh_token in nameless.toml), or set "
                                "youtube_oauth_enabled = false."
                            )
                        else:
                            logger.error(
                                "Lavalink will not restart until this is resolved. "
                                "Please check your network connection and ensure your credentials are correct.",
                            )
                    self._stop_event.set()
                elif "PortInUseException" in decoded or "was already in use" in decoded:
                    logger.error(
                        "Lavalink failed to start because its configured port is already in use: %s",
                        decoded,
                    )
                    logger.error("Stopping Lavalink auto-restart. Stop the conflicting process or update server.port.")
                    self._stop_event.set()
            except Exception as e:
                logger.debug("Failed to parse Lavalink output: %s", e)

    @staticmethod
    def _test_jar_sync(file: Path) -> bool:
        try:
            with zipfile.ZipFile(file, "r") as zip_ref:
                return zip_ref.testzip() is None
        except (zipfile.BadZipFile, OSError):
            return False

    async def _test_jar(self, file: Path) -> bool:
        return await asyncio.to_thread(self._test_jar_sync, file)

    async def _ensure_config(self) -> None:
        if not LAVALINK_CONFIG.exists() and DEFAULT_LAVALINK_CONFIG.exists():
            await asyncio.to_thread(shutil.copyfile, DEFAULT_LAVALINK_CONFIG, LAVALINK_CONFIG)

    async def _check_plugin_version(self, auto_update: bool = False) -> bool:
        target = "dev.lavalink.youtube:youtube-plugin:"
        if not LAVALINK_CONFIG.exists():
            return True
        config = await asyncio.to_thread(LAVALINK_CONFIG.read_text, "utf-8")
        target_idx = config.find(target)
        if target_idx == -1:
            return True
        start_index = target_idx + len(target)
        end_index = config.find('"', start_index)
        if end_index == -1:
            return True
        version = config[start_index:end_index]

        if not version:
            logger.error("Failed to check Lavalink plugin version. Version not found.")
            return True

        plugin_jar = CWD / "plugins" / f"youtube-plugin-{version}.jar"
        if not plugin_jar.exists() or not await self._test_jar(plugin_jar):
            logger.warning("Lavalink youtube-source plugin not found or invalid. It will be redownloaded on startup.")
            plugin_jar.unlink(missing_ok=True)

        try:
            async with (
                aiohttp.ClientSession() as session,
                session.get("https://api.github.com/repos/lavalink-devs/youtube-source/releases/latest") as git_req,
            ):
                if git_req.status != 200:
                    logger.error(
                        "Failed to check Lavalink plugin version. Request failed with status %d.",
                        git_req.status,
                    )
                    return True
                payload: object = await git_req.json()
                latest_version = "0.0.0"
                if isinstance(payload, dict):
                    tag_name = cast("dict[str, object]", payload).get("tag_name")
                    if isinstance(tag_name, str):
                        latest_version = tag_name
        except aiohttp.ClientError as e:
            logger.warning("Skipping youtube-source plugin version check due to network error: %s", e)
            return True

        if version == latest_version:
            return True

        logger.warning(
            "youtube-source plugin version is outdated. Current: %s, Latest: %s",
            version,
            latest_version,
        )

        if auto_update:
            new_config = config.replace(target + version, target + latest_version)
            await asyncio.to_thread(LAVALINK_CONFIG.write_text, new_config, "utf-8")
            logger.info("Updated youtube-source plugin to version %s", latest_version)
            return True

        return False

    async def _check_lavalink_version(self) -> bool:
        try:
            version_kwargs: dict[str, object] = {
                "cwd": CWD,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
            }
            if os.name == "nt":
                version_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                version_kwargs["start_new_session"] = True

            proc = await asyncio.create_subprocess_exec(
                "java",
                "-jar",
                LAVALINK_BIN.name,
                "-v",
                **version_kwargs,  # type: ignore[arg-type]
            )
            try:
                raw, _ = await proc.communicate()
                status_code = proc.returncode
            finally:
                self._close_process_transport(proc)

            if status_code != 0:
                logger.error("Failed to check Lavalink version.")
                return False

            version = ""
            decoded = raw.decode("utf-8")
            for line in decoded.splitlines():
                if "Version: " in line:
                    version = line.split("Version: ")[1].strip()

            if not version:
                logger.error("Failed to check Lavalink version. Version not found.")
                return False

            try:
                async with (
                    aiohttp.ClientSession() as session,
                    session.get("https://api.github.com/repos/lavalink-devs/Lavalink/releases/latest") as git_req,
                ):
                    if git_req.status != 200:
                        logger.error(
                            "Failed to check Lavalink releases. Request failed with status %d.",
                            git_req.status,
                        )
                        return True
                    payload: object = await git_req.json()
                    latest_version = "0.0.0"
                    if isinstance(payload, dict):
                        tag_name = cast("dict[str, object]", payload).get("tag_name")
                        if isinstance(tag_name, str):
                            latest_version = tag_name
            except aiohttp.ClientError as e:
                logger.warning("Skipping Lavalink version check due to network error: %s", e)
                return True

            if version == latest_version:
                return True

            logger.warning(
                "Lavalink version is outdated. Current: %s, Latest: %s",
                version,
                latest_version,
            )
            return False

        except FileNotFoundError:
            return False
        except Exception as e:
            logger.error(
                "An error occurred while checking Lavalink version [%s]: %s",
                e.__class__.__name__,
                e,
            )
            return False

    async def _ensure_lavaradio_plugin(self) -> None:
        if not self.bot.config.webradio.enabled:
            return

        plugins_dir = CWD / "plugins"
        plugins_dir.mkdir(parents=True, exist_ok=True)
        existing_jars = sorted(plugins_dir.glob("lavaradio-*.jar"))
        valid_jars = [jar for jar in existing_jars if await self._test_jar(jar)]
        for corrupt in existing_jars:
            if corrupt not in valid_jars:
                logger.warning("Removing corrupt LavaRadio plugin jar: %s", corrupt.name)
                corrupt.unlink(missing_ok=True)

        if valid_jars and not self.settings.auto_update:
            return

        try:
            async with (
                aiohttp.ClientSession() as session,
                session.get(LAVARADIO_RELEASES_URL) as resp,
            ):
                if resp.status != 200:
                    logger.warning("Skipping LavaRadio plugin check; GitHub API returned HTTP %d", resp.status)
                    return
                releases_raw: object = await resp.json()
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Skipping LavaRadio plugin check due to network error: %s", exc)
            return

        if not isinstance(releases_raw, list):
            return

        download_info = self._pick_latest_lavaradio_asset(cast("list[object]", releases_raw))
        if download_info is None:
            if not valid_jars:
                logger.warning("No published LavaRadio plugin release asset found and no local jar is present")
            return

        asset_name, asset_url = download_info
        target_jar = plugins_dir / asset_name
        if target_jar in valid_jars:
            return

        try:
            async with (
                aiohttp.ClientSession() as session,
                session.get(asset_url, allow_redirects=True) as asset_resp,
            ):
                asset_resp.raise_for_status()
                payload = await asset_resp.read()
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("Failed to download LavaRadio plugin %s: %s", asset_name, exc)
            return

        await asyncio.to_thread(target_jar.write_bytes, payload)
        if not await self._test_jar(target_jar):
            logger.warning("Downloaded LavaRadio plugin %s failed archive verification; removing", asset_name)
            target_jar.unlink(missing_ok=True)
            return

        for stale in valid_jars:
            if stale != target_jar:
                stale.unlink(missing_ok=True)
        logger.info("Installed LavaRadio plugin %s", asset_name)

    @staticmethod
    def _pick_latest_lavaradio_asset(releases: list[object]) -> tuple[str, str] | None:
        for release in releases:
            if not isinstance(release, dict):
                continue
            release_dict = cast("dict[str, object]", release)
            tag_name = release_dict.get("tag_name")
            if not isinstance(tag_name, str) or not tag_name.startswith("lavaradio-v"):
                continue
            assets = release_dict.get("assets")
            if not isinstance(assets, list):
                continue
            for asset in cast("list[object]", assets):
                if not isinstance(asset, dict):
                    continue
                asset_dict = cast("dict[str, object]", asset)
                name = asset_dict.get("name")
                url = asset_dict.get("browser_download_url")
                if (
                    isinstance(name, str)
                    and name.startswith("lavaradio-")
                    and name.endswith(".jar")
                    and isinstance(url, str)
                ):
                    return name, url
        return None

    async def _download_lavalink(self) -> None:
        LAVALINK_BIN.parent.mkdir(parents=True, exist_ok=True)
        async with (
            aiohttp.ClientSession() as session,
            session.get(LAVALINK_URL, allow_redirects=True) as resp,
        ):
            resp.raise_for_status()
            data = await resp.read()
            await asyncio.to_thread(LAVALINK_BIN.write_bytes, data)

    async def _ensure_jar(self) -> None:
        if not LAVALINK_BIN.exists() or not await self._test_jar(LAVALINK_BIN):
            logger.warning("Lavalink.jar not found or invalid. Downloading...")
            await self._download_lavalink()
        elif not await self._check_lavalink_version():
            if self.settings.auto_update:
                logger.info("Updating Lavalink...")
                await self._download_lavalink()
                logger.info("Lavalink updated.")
            else:
                logger.warning("Please update Lavalink to the latest version.")
