from __future__ import annotations

import asyncio
import hmac
import time
import urllib.parse
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from nameless.command.webradio.auth import (
    OAUTH_STATE_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    ActionCooldownLimiter,
    ControlPermissionResult,
    DiscordIdentity,
    SessionUser,
    decode_oauth_state_cookie,
    decode_session_cookie,
    encode_oauth_state_cookie,
    encode_session_cookie,
    sanitize_next_path,
)
from nameless.command.webradio.hub import WebRadioHubRegistry
from nameless.command.webradio.server import ControlActionError, OAuthRuntimeSettings, WebRadioHttpServer


def test_session_cookie_roundtrip_tamper_and_expiry() -> None:
    identity = DiscordIdentity(user_id=4242, username="tester", global_name="Test User", avatar_hash="abc123")
    cookie_val, user = encode_session_cookie(identity, secret="top-secret-key", ttl_seconds=120, now=1_000)

    assert user.user_id == 4242
    assert user.display_name == "Test User"
    assert user.avatar_url == "https://cdn.discordapp.com/avatars/4242/abc123.png?size=64"

    decoded = decode_session_cookie(cookie_val, secret="top-secret-key", now=1_050)
    assert decoded is not None
    assert decoded.user_id == 4242
    assert decoded.csrf_token == user.csrf_token

    # tampered body or signature must be rejected
    tampered = cookie_val[:-4] + ("AAAA" if not cookie_val.endswith("AAAA") else "BBBB")
    assert decode_session_cookie(tampered, secret="top-secret-key", now=1_050) is None
    assert decode_session_cookie(cookie_val, secret="wrong-key", now=1_050) is None
    assert decode_session_cookie("not-a-valid-cookie", secret="top-secret-key", now=1_050) is None

    # expired cookie must be rejected
    assert decode_session_cookie(cookie_val, secret="top-secret-key", now=1_120) is None


def test_oauth_state_cookie_and_sanitize_next_path() -> None:
    assert sanitize_next_path("/r/123?token=abc") == "/r/123?token=abc"
    assert sanitize_next_path("/live") == "/live"
    assert sanitize_next_path("/public/555") == "/public/555"
    assert sanitize_next_path("https://evil.example/steal") == "/"
    assert sanitize_next_path("//evil.example/steal") == "/"
    assert sanitize_next_path("/\\evil.example") == "/"
    assert sanitize_next_path("/live\r\nSet-Cookie: bad=1") == "/"
    assert sanitize_next_path("") == "/"
    assert sanitize_next_path(None) == "/"

    raw_cookie, payload = encode_oauth_state_cookie(next_path="https://evil.example", secret="state-key", now=500)
    assert payload.next_path == "/"
    decoded = decode_oauth_state_cookie(raw_cookie, secret="state-key", now=510)
    assert decoded is not None
    assert decoded.nonce == payload.nonce
    assert decode_oauth_state_cookie(raw_cookie, secret="state-key", now=1_200) is None


def test_action_cooldown_limiter() -> None:
    limiter = ActionCooldownLimiter()
    assert limiter.check_and_consume(100, 1, 0.5) is None
    retry = limiter.check_and_consume(100, 1, 0.5)
    assert retry is not None and retry > 0.0
    # separate guild or user is not throttled
    assert limiter.check_and_consume(101, 1, 0.5) is None
    assert limiter.check_and_consume(100, 2, 0.5) is None
    time.sleep(0.55)
    assert limiter.check_and_consume(100, 1, 0.5) is None


@pytest.mark.asyncio
async def test_http_oauth2_flow_csrf_origin_permissions_and_rate_limit() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=2)
    oauth_configured = True
    allowed_guilds: set[int] = {1001}
    recorded_actions: list[tuple[int, int, dict[str, Any]]] = []

    def oauth_provider() -> OAuthRuntimeSettings:
        return OAuthRuntimeSettings(
            client_id="app-123" if oauth_configured else "",
            client_secret="app-secret" if oauth_configured else "",
            session_secret="cookie-secret-value",
            redirect_uri="https://radio.example.com/auth/discord/callback",
            default_origin="https://radio.example.com",
            public_base_url="https://radio.example.com",
            session_ttl_seconds=3600,
            action_cooldown_seconds=0.4,
        )

    async def validate_token(guild_id: int, token: str) -> bool:
        return guild_id == 1001 and hmac.compare_digest(token, "tok-1001")

    async def check_perm(guild_id: int, user: SessionUser | None) -> ControlPermissionResult:
        if user is None:
            return ControlPermissionResult(False, "dj", 99, "DJ", "Sign in with Discord.")
        if guild_id in allowed_guilds:
            return ControlPermissionResult(True, "dj", 99, "DJ", "")
        return ControlPermissionResult(False, "dj", 99, "DJ", "@DJ required.")

    async def handle_control(guild_id: int, user: SessionUser, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("action") == "fail_409":
            raise ControlActionError(409, "Player disconnected")
        recorded_actions.append((guild_id, user.user_id, body))
        return {"ok": True, "action": body.get("action"), "state": registry.get_hub(guild_id).state.to_payload()}

    async def fake_exchange(client_id: str, client_secret: str, redirect_uri: str, code: str) -> DiscordIdentity:
        assert client_id == "app-123"
        assert client_secret == "app-secret"
        assert redirect_uri == "https://radio.example.com/auth/discord/callback"
        assert code == "oauth-code-1"
        return DiscordIdentity(user_id=777, username="djuser", global_name="DJ User", avatar_hash="hash1")

    server = WebRadioHttpServer(
        registry,
        token_validator=validate_token,
        public_validator=lambda gid: gid == 1001,
        station_guild_resolver=lambda: 1001,
        oauth_settings_provider=oauth_provider,
        permission_checker=check_perm,
        control_handler=handle_control,
        code_exchanger=fake_exchange,
    )
    try:
        async with TestClient(TestServer(server.app)) as client:
            # 1. token gate must still block unauthenticated /r/{id}/auth and /r/{id}/control
            no_tok_auth = await client.get("/r/1001/auth")
            assert no_tok_auth.status == 401
            no_tok_ctrl = await client.post("/r/1001/control", json={"action": "pause"})
            assert no_tok_ctrl.status == 401

            # 2. rendered page includes auth/control paths
            page = await client.get("/r/1001?token=tok-1001")
            assert page.status == 200
            html_body = await page.text()
            assert 'data-auth-path="/r/1001/auth"' in html_body
            assert 'data-control-path="/r/1001/control"' in html_body
            assert 'id="server-controls-bar"' in html_body

            # 3. unconfigured OAuth reports false and rejects login/control cleanly
            oauth_configured = False
            unconf_auth = await client.get("/r/1001/auth?token=tok-1001")
            assert unconf_auth.status == 200
            assert (await unconf_auth.json())["oauth_configured"] is False
            assert (await client.get("/auth/login", allow_redirects=False)).status == 503
            oauth_configured = True

            # 4. login redirects to Discord with identify scope and state cookie (Secure under X-Forwarded-Proto)
            login_resp = await client.get(
                "/auth/login?next=%2Fr%2F1001%3Ftoken%3Dtok-1001",
                headers={"X-Forwarded-Proto": "https"},
                allow_redirects=False,
            )
            assert login_resp.status == 302
            location = login_resp.headers["Location"]
            parsed_loc = urllib.parse.urlsplit(location)
            qs = urllib.parse.parse_qs(parsed_loc.query)
            assert parsed_loc.netloc == "discord.com"
            assert qs["scope"] == ["identify"]
            assert qs["redirect_uri"] == ["https://radio.example.com/auth/discord/callback"]
            state_cookie = login_resp.cookies[OAUTH_STATE_COOKIE_NAME]
            assert state_cookie["httponly"] is True
            assert state_cookie["secure"] is True

            state_payload = decode_oauth_state_cookie(state_cookie.value, secret="cookie-secret-value")
            assert state_payload is not None

            # 5. bad state on callback fails with 400
            bad_cb = await client.get(
                "/auth/discord/callback?code=oauth-code-1&state=wrong-nonce",
                allow_redirects=False,
            )
            assert bad_cb.status == 400

            # re-issue state cookie over plain http TestClient so aiohttp CookieJar sends it on loopback
            login_http = await client.get(
                "/auth/login?next=%2Fr%2F1001%3Ftoken%3Dtok-1001",
                allow_redirects=False,
            )
            state_nonce = urllib.parse.parse_qs(urllib.parse.urlsplit(login_http.headers["Location"]).query)["state"][0]

            # 6. access_denied returns safely to next path
            denied_cb = await client.get("/auth/discord/callback?error=access_denied", allow_redirects=False)
            assert denied_cb.status == 302
            assert denied_cb.headers["Location"] == "/r/1001?token=tok-1001"

            # re-issue state cookie and finish callback
            login_http2 = await client.get(
                "/auth/login?next=%2Fr%2F1001%3Ftoken%3Dtok-1001",
                allow_redirects=False,
            )
            state_nonce2 = urllib.parse.parse_qs(urllib.parse.urlsplit(login_http2.headers["Location"]).query)["state"][
                0
            ]
            cb_resp = await client.get(
                f"/auth/discord/callback?code=oauth-code-1&state={state_nonce2}",
                allow_redirects=False,
            )
            assert cb_resp.status == 302
            assert cb_resp.headers["Location"] == "/r/1001?token=tok-1001"
            assert SESSION_COOKIE_NAME in cb_resp.cookies

            # 7. authenticated /auth returns user + csrf_token across /r, /public, /live
            auth_status = await client.get("/r/1001/auth?token=tok-1001")
            assert auth_status.status == 200
            auth_json = await auth_status.json()
            assert auth_json["authenticated"] is True
            assert auth_json["can_control"] is True
            assert auth_json["user"]["id"] == "777"
            csrf_token = str(auth_json["csrf_token"])
            assert len(csrf_token) >= 16

            live_auth = await client.get("/live/auth")
            assert live_auth.status == 200
            assert (await live_auth.json())["authenticated"] is True

            # 8. origin + CSRF enforcement on POST /control
            same_origin = str(client.make_url("/"))[:-1]
            bad_origin = await client.post(
                "/r/1001/control?token=tok-1001",
                headers={"Origin": "https://attacker.example", "X-CSRF-Token": csrf_token},
                json={"action": "pause"},
            )
            assert bad_origin.status == 403

            bad_csrf = await client.post(
                "/r/1001/control?token=tok-1001",
                headers={"Origin": same_origin, "X-CSRF-Token": "wrong-token"},
                json={"action": "pause"},
            )
            assert bad_csrf.status == 403

            # 9. valid control action succeeds
            ok_ctrl = await client.post(
                "/r/1001/control?token=tok-1001",
                headers={"Origin": same_origin, "X-CSRF-Token": csrf_token},
                json={"action": "pause"},
            )
            assert ok_ctrl.status == 200
            assert recorded_actions == [(1001, 777, {"action": "pause"})]

            # 10. immediate burst triggers 429 rate limit
            burst_ctrl = await client.post(
                "/r/1001/control?token=tok-1001",
                headers={"Origin": same_origin, "X-CSRF-Token": csrf_token},
                json={"action": "skip"},
            )
            assert burst_ctrl.status == 429
            assert "Retry-After" in burst_ctrl.headers

            # wait out cooldown, then verify ControlActionError 409 propagation
            await asyncio.sleep(0.45)
            err_ctrl = await client.post(
                "/live/control",
                headers={"Origin": same_origin, "X-CSRF-Token": csrf_token},
                json={"action": "fail_409"},
            )
            assert err_ctrl.status == 409
            assert (await err_ctrl.json())["error"] == "Player disconnected"

            # 11. live permission revocation blocks next action with 403
            await asyncio.sleep(0.45)
            allowed_guilds.clear()
            revoked_ctrl = await client.post(
                "/public/1001/control",
                headers={"Origin": same_origin, "X-CSRF-Token": csrf_token},
                json={"action": "skip"},
            )
            assert revoked_ctrl.status == 403

            # 12. logout rejects bad CSRF, succeeds with valid CSRF and clears session
            bad_logout = await client.post(
                "/auth/logout",
                headers={"Origin": same_origin, "X-CSRF-Token": "bad"},
            )
            assert bad_logout.status == 403
            ok_logout = await client.post(
                "/auth/logout",
                headers={"Origin": same_origin, "X-CSRF-Token": csrf_token},
            )
            assert ok_logout.status == 200
            after_logout = await client.get("/live/auth")
            assert (await after_logout.json())["authenticated"] is False

            # verify state nonce var usage
            assert state_nonce != ""
    finally:
        await registry.close_all()
