from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast, final

import httpx

if TYPE_CHECKING:
    from aiohttp import web

SESSION_COOKIE_NAME: Final[str] = "nameless_radio_session"
OAUTH_STATE_COOKIE_NAME: Final[str] = "nameless_radio_oauth_state"
OAUTH_STATE_TTL_SECONDS: Final[int] = 600

DISCORD_AUTHORIZE_URL: Final[str] = "https://discord.com/oauth2/authorize"
DISCORD_OAUTH_EXCHANGE_URL: Final[str] = "https://discord.com/api/v10/oauth2/token"
DISCORD_ME_URL: Final[str] = "https://discord.com/api/v10/users/@me"


@dataclass(frozen=True, slots=True)
class SessionUser:
    user_id: int
    username: str
    global_name: str | None
    avatar_hash: str | None
    csrf_token: str
    expires_at: int

    @property
    def display_name(self) -> str:
        return self.global_name or self.username

    @property
    def avatar_url(self) -> str | None:
        if not self.avatar_hash:
            return None
        ext = "gif" if self.avatar_hash.startswith("a_") else "png"
        return f"https://cdn.discordapp.com/avatars/{self.user_id}/{self.avatar_hash}.{ext}?size=64"

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.user_id),
            "name": self.display_name,
            "username": self.username,
            "avatar_url": self.avatar_url,
        }


@dataclass(frozen=True, slots=True)
class OAuthStatePayload:
    nonce: str
    next_path: str
    expires_at: int


@dataclass(frozen=True, slots=True)
class DiscordIdentity:
    user_id: int
    username: str
    global_name: str | None
    avatar_hash: str | None


@dataclass(frozen=True, slots=True)
class ControlPermissionResult:
    allowed: bool
    control_mode: str
    dj_role_id: int | None
    dj_role_name: str | None
    reason: str


DiscordCodeExchanger = Callable[[str, str, str, str], Awaitable[DiscordIdentity]]


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64u_decode(token: str) -> bytes:
    padding = "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(token + padding)


def _sign_token(payload: dict[str, Any], secret: str) -> str:
    if not secret:
        raise ValueError("session secret must not be empty")
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64u_encode(raw_json)
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64u_encode(sig)}"


def _verify_token(token: str, secret: str) -> dict[str, Any] | None:
    if not token or not secret or "." not in token:
        return None
    body, sig = token.split(".", 1)
    if not body or not sig:
        return None
    expected_sig = _b64u_encode(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        decoded: object = json.loads(_b64u_decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(decoded, dict):
        return None
    return cast("dict[str, Any]", decoded)


def encode_session_cookie(
    identity: DiscordIdentity,
    *,
    secret: str,
    ttl_seconds: int,
    now: int | None = None,
    csrf_token: str | None = None,
) -> tuple[str, SessionUser]:
    issued_at = int(time.time()) if now is None else now
    expires_at = issued_at + max(60, int(ttl_seconds))
    csrf = csrf_token or secrets.token_urlsafe(24)
    payload: dict[str, Any] = {
        "uid": identity.user_id,
        "name": identity.username,
        "gname": identity.global_name,
        "av": identity.avatar_hash,
        "csrf": csrf,
        "exp": expires_at,
    }
    cookie_value = _sign_token(payload, secret)
    user = SessionUser(
        user_id=identity.user_id,
        username=identity.username,
        global_name=identity.global_name,
        avatar_hash=identity.avatar_hash,
        csrf_token=csrf,
        expires_at=expires_at,
    )
    return cookie_value, user


def decode_session_cookie(cookie_value: str | None, *, secret: str, now: int | None = None) -> SessionUser | None:
    if not cookie_value:
        return None
    payload = _verify_token(cookie_value, secret)
    if payload is None:
        return None

    uid = payload.get("uid")
    username = payload.get("name")
    global_name = payload.get("gname")
    avatar_hash = payload.get("av")
    csrf = payload.get("csrf")
    exp = payload.get("exp")

    if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
        return None
    if not isinstance(username, str) or not username:
        return None
    if global_name is not None and not isinstance(global_name, str):
        return None
    if avatar_hash is not None and not isinstance(avatar_hash, str):
        return None
    if not isinstance(csrf, str) or len(csrf) < 16:
        return None
    if not isinstance(exp, int) or isinstance(exp, bool):
        return None

    current_ts = int(time.time()) if now is None else now
    if exp <= current_ts:
        return None

    return SessionUser(
        user_id=uid,
        username=username,
        global_name=global_name,
        avatar_hash=avatar_hash,
        csrf_token=csrf,
        expires_at=exp,
    )


def encode_oauth_state_cookie(
    *,
    next_path: str,
    secret: str,
    ttl_seconds: int = OAUTH_STATE_TTL_SECONDS,
    now: int | None = None,
) -> tuple[str, OAuthStatePayload]:
    issued_at = int(time.time()) if now is None else now
    expires_at = issued_at + max(60, int(ttl_seconds))
    safe_next = sanitize_next_path(next_path)
    nonce = secrets.token_urlsafe(24)
    payload: dict[str, Any] = {
        "nonce": nonce,
        "next": safe_next,
        "exp": expires_at,
    }
    return _sign_token(payload, secret), OAuthStatePayload(nonce=nonce, next_path=safe_next, expires_at=expires_at)


def decode_oauth_state_cookie(
    cookie_value: str | None, *, secret: str, now: int | None = None
) -> OAuthStatePayload | None:
    if not cookie_value:
        return None
    payload = _verify_token(cookie_value, secret)
    if payload is None:
        return None

    nonce = payload.get("nonce")
    next_path = payload.get("next")
    exp = payload.get("exp")
    if not isinstance(nonce, str) or len(nonce) < 16:
        return None
    if not isinstance(next_path, str):
        return None
    if not isinstance(exp, int) or isinstance(exp, bool):
        return None

    current_ts = int(time.time()) if now is None else now
    if exp <= current_ts:
        return None

    return OAuthStatePayload(nonce=nonce, next_path=sanitize_next_path(next_path), expires_at=exp)


def sanitize_next_path(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return "/"
    stripped = raw.strip()
    if not stripped or any(ch in stripped for ch in ("\r", "\n", "\x00", "\\")):
        return "/"
    parsed = urllib.parse.urlsplit(stripped)
    if parsed.scheme or parsed.netloc:
        return "/"
    if not parsed.path.startswith("/") or parsed.path.startswith("//"):
        return "/"
    return urllib.parse.urlunsplit(("", "", parsed.path, parsed.query, ""))


def build_discord_authorize_url(*, client_id: str, redirect_uri: str, state: str) -> str:
    params = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": "identify",
            "state": state,
        }
    )
    return f"{DISCORD_AUTHORIZE_URL}?{params}"


async def exchange_discord_code(
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
) -> DiscordIdentity:
    timeout = httpx.Timeout(10.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        token_resp = await client.post(
            DISCORD_OAUTH_EXCHANGE_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        token_resp.raise_for_status()
        raw_token_data: object = token_resp.json()
        if not isinstance(raw_token_data, dict):
            raise ValueError("Discord OAuth2 response was not an object")
        token_data = cast("dict[str, Any]", raw_token_data)
        access_token = token_data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise ValueError("Discord OAuth2 response missing access_token")

        user_resp = await client.get(
            DISCORD_ME_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        user_resp.raise_for_status()
        raw_user_data: object = user_resp.json()
        if not isinstance(raw_user_data, dict):
            raise ValueError("Discord user response was not an object")
        user_data = cast("dict[str, Any]", raw_user_data)

        raw_id = str(user_data.get("id", "")).strip()
        if not raw_id.isdigit():
            raise ValueError("Discord user response missing numeric id")
        user_id = int(raw_id)
        if user_id <= 0:
            raise ValueError("Discord user id must be positive")

        username = str(user_data.get("username") or user_data.get("global_name") or f"User {user_id}")
        raw_global = user_data.get("global_name")
        global_name = raw_global if isinstance(raw_global, str) and raw_global else None
        raw_avatar = user_data.get("avatar")
        avatar_hash = raw_avatar if isinstance(raw_avatar, str) and raw_avatar else None
        return DiscordIdentity(
            user_id=user_id,
            username=username,
            global_name=global_name,
            avatar_hash=avatar_hash,
        )


def _normalize_origin(raw: str) -> str | None:
    parsed = urllib.parse.urlsplit(raw.strip())
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _is_loopback_host(host: str) -> bool:
    hostname = host.split(":", 1)[0].strip("[]").lower()
    return hostname in {"127.0.0.1", "::1", "localhost"}


def is_secure_request(request: web.Request, *, public_base_url: str = "") -> bool:
    forwarded_proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    if request.secure or forwarded_proto == "https":
        return True
    host_header = request.headers.get("Host", "").strip()
    if host_header and _is_loopback_host(host_header):
        return False
    return public_base_url.strip().lower().startswith("https://")


def verify_same_origin(request: web.Request, *, public_base_url: str = "") -> bool:
    allowed_origins: set[str] = set()
    if public_base_url:
        configured_origin = _normalize_origin(public_base_url)
        if configured_origin:
            allowed_origins.add(configured_origin)

    host = request.headers.get("X-Forwarded-Host", "").split(",")[0].strip() or request.host
    if host:
        proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower() or request.scheme
        if proto:
            request_origin = _normalize_origin(f"{proto}://{host}")
            if request_origin:
                allowed_origins.add(request_origin)

    origin_header = request.headers.get("Origin", "").strip()
    if origin_header:
        normalized = _normalize_origin(origin_header)
        return normalized is not None and normalized in allowed_origins

    referer_header = request.headers.get("Referer", "").strip()
    if referer_header:
        normalized = _normalize_origin(referer_header)
        return normalized is not None and normalized in allowed_origins

    return False


@final
class ActionCooldownLimiter:
    def __init__(self, max_entries: int = 1024) -> None:
        self._max_entries = max(32, max_entries)
        self._last_action: dict[tuple[int, int], float] = {}

    def check_and_consume(self, guild_id: int, user_id: int, cooldown_seconds: float) -> float | None:
        if cooldown_seconds <= 0.0:
            return None
        now = time.monotonic()
        key = (guild_id, user_id)
        last = self._last_action.get(key)
        if last is not None:
            elapsed = now - last
            if elapsed < cooldown_seconds:
                return round(cooldown_seconds - elapsed, 3)

        if len(self._last_action) >= self._max_entries:
            cutoff = now - max(cooldown_seconds * 4.0, 60.0)
            stale = [entry for entry, ts in self._last_action.items() if ts < cutoff]
            for entry in stale:
                self._last_action.pop(entry, None)
            if len(self._last_action) >= self._max_entries:
                self._last_action.clear()

        self._last_action[key] = now
        return None
