"""Official Webex OAuth2 credential & token refresh manager (Chrome-independent).

Reads and refreshes OAuth2 credentials from `.local/webex_oauth.json` using the
official Webex `https://webexapis.com/v1/access_token` endpoint (`grant_type=refresh_token`),
and keeps `.env` `WEBEX_ACCESS_TOKEN` synchronized without modifying any other `.env` keys.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests
from dotenv import dotenv_values

VN_TZ = timezone(timedelta(hours=7))
DEFAULT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OAUTH_PATH = DEFAULT_ROOT / ".local" / "webex_oauth.json"
DEFAULT_ENV_PATH = DEFAULT_ROOT / ".env"
DEFAULT_TOKEN_URL = "https://webexapis.com/v1/access_token"
REFRESH_MARGIN_SECONDS = 300
DEFAULT_NATIVE_SCOPES = (
    "webexsquare:get_conversation",
    "spark:people_read",
    "spark:people_write",
    "spark:rooms_read",
    "spark:rooms_write",
    "spark:memberships_read",
    "spark:calendar_read",
    "spark:calls_read",
    "meeting:schedules_read",
)


def _epoch_to_vn(epoch: int | float | None) -> str | None:
    if not epoch:
        return None
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def _epoch_to_utc_iso(epoch: int | float | None) -> str | None:
    if not epoch:
        return None
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat().replace("+00:00", "Z")


def update_env_access_token(new_token: str, env_path: Path | None = None) -> None:
    """Update ONLY `WEBEX_ACCESS_TOKEN` inside `.env`, leaving all other keys untouched."""
    target = env_path or Path(os.environ.get("WEBEX_ENV_PATH", str(DEFAULT_ENV_PATH)))
    if not new_token or not target.exists():
        return
    raw_lines = target.read_text(encoding="utf-8").splitlines()
    out_lines: list[str] = []
    replaced = False
    for line in raw_lines:
        if line.startswith("WEBEX_ACCESS_TOKEN="):
            out_lines.append(f"WEBEX_ACCESS_TOKEN={new_token}")
            replaced = True
        else:
            out_lines.append(line)
    if not replaced:
        out_lines.insert(0, f"WEBEX_ACCESS_TOKEN={new_token}")
    target.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


class WebexOAuthManager:
    """Thread-safe OAuth2 access/refresh token manager with atomic persistence."""

    def __init__(
        self,
        oauth_path: Path | None = None,
        env_path: Path | None = None,
        reauth_callback: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._oauth_path = oauth_path
        self._env_path = env_path
        self._reauth_callback = reauth_callback

    @property
    def oauth_path(self) -> Path:
        if self._oauth_path is not None:
            return self._oauth_path
        return Path(os.environ.get("WEBEX_OAUTH_PATH", str(DEFAULT_OAUTH_PATH)))

    @property
    def env_path(self) -> Path:
        if self._env_path is not None:
            return self._env_path
        return Path(os.environ.get("WEBEX_ENV_PATH", str(DEFAULT_ENV_PATH)))

    def _load_oauth_file(self) -> dict[str, Any] | None:
        p = self.oauth_path
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _save_oauth_file(self, payload: dict[str, Any]) -> None:
        p = self.oauth_path
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def _read_fallback_env_token(self) -> str | None:
        ep = self.env_path
        if ep.exists():
            vals = dotenv_values(ep)
            tok = (vals.get("WEBEX_ACCESS_TOKEN") or "").strip()
            if tok:
                return tok
        env_tok = (os.environ.get("WEBEX_ACCESS_TOKEN") or "").strip()
        return env_tok or None

    def is_webex_native(self) -> bool:
        data = self._load_oauth_file()
        return bool(data and data.get("provider") == "webex_web_native")

    def get_services(self) -> dict[str, str]:
        data = self._load_oauth_file() or {}
        svcs = data.get("services")
        return dict(svcs) if isinstance(svcs, dict) else {}

    def get_me_uuid(self) -> str:
        data = self._load_oauth_file() or {}
        return str(data.get("me_uuid") or "").strip()

    def is_configured(self) -> bool:
        data = self._load_oauth_file()
        if data and (data.get("access_token") or (data.get("refresh_token") and data.get("client_id") and data.get("client_secret"))):
            return True
        return bool(self._read_fallback_env_token())

    def get_health(self) -> dict[str, Any]:
        """Return strictly non-secret OAuth status metadata."""
        with self._lock:
            data = self._load_oauth_file()
            now = int(time.time())
            if not data:
                has_env = bool(self._read_fallback_env_token())
                return {
                    "configured": has_env,
                    "provider": "env_token_only" if has_env else "unconfigured",
                    "has_access_token": has_env,
                    "has_refresh_token": False,
                    "expires_at_utc": None,
                    "expires_at_vn": None,
                    "refresh_expires_at_vn": None,
                    "token_valid_remaining_seconds": None,
                    "scopes": [],
                }
            exp = int(data.get("expires_at") or 0) or None
            rexp = int(data.get("refresh_token_expires_at") or 0) or None
            scopes_raw = str(data.get("scope") or "").strip()
            return {
                "configured": True,
                "provider": data.get("provider") or "webex_official_integration",
                "has_access_token": bool(data.get("access_token")),
                "has_refresh_token": bool(data.get("refresh_token")),
                "expires_at_utc": _epoch_to_utc_iso(exp),
                "expires_at_vn": _epoch_to_vn(exp),
                "refresh_expires_at_vn": _epoch_to_vn(rexp),
                "token_valid_remaining_seconds": max(0, exp - now) if exp else None,
                "scopes": scopes_raw.split() if scopes_raw else [],
            }

    def refresh_access_token(self) -> str:
        """Exchange `refresh_token` for a fresh access_token (and rolling refresh_token)."""
        with self._lock:
            data = self._load_oauth_file()
            if not data:
                raise RuntimeError("OAuth store (.local/webex_oauth.json) is not initialized.")
            refresh_tok = (data.get("refresh_token") or "").strip()
            client_id = (data.get("client_id") or "").strip()
            client_secret = (data.get("client_secret") or "").strip()
            token_url = (data.get("token_url") or DEFAULT_TOKEN_URL).strip()
            provider = (data.get("provider") or "").strip()
            if not (refresh_tok and client_id and client_secret):
                raise RuntimeError("OAuth store is missing client_id, client_secret, or refresh_token.")

            if provider == "webex_web_native":
                resp = requests.post(
                    token_url,
                    auth=(client_id, client_secret),
                    data={
                        "grant_type": "refresh_token",
                        "redirect_uri": (data.get("redirect_uri") or "https://web.webex.com").strip(),
                        "refresh_token": refresh_tok,
                    },
                    timeout=20,
                )
            else:
                resp = requests.post(
                    token_url,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_tok,
                    },
                    timeout=20,
                )
            if not resp.ok:
                # Try optional automated headless re-auth callback if refresh token expired/revoked
                if self._reauth_callback is not None and resp.status_code in (400, 401):
                    reauthed = self._reauth_callback(dict(data))
                    if reauthed and reauthed.get("access_token"):
                        self._save_oauth_file(reauthed)
                        update_env_access_token(reauthed["access_token"], self.env_path)
                        return str(reauthed["access_token"])
                raise RuntimeError(f"Webex OAuth refresh failed: HTTP {resp.status_code}")

            body = resp.json()
            access_tok = (body.get("access_token") or "").strip()
            if not access_tok:
                raise RuntimeError("Webex OAuth refresh response did not contain access_token.")

            now = int(time.time())
            updated = dict(data)
            updated["access_token"] = access_tok
            updated["scoped_tokens"] = {}
            if body.get("refresh_token"):
                updated["refresh_token"] = str(body["refresh_token"]).strip()
            expires_in = int(body.get("expires_in") or 1209600)
            updated["expires_in"] = expires_in
            updated["expires_at"] = now + expires_in
            if body.get("refresh_token_expires_in"):
                r_in = int(body["refresh_token_expires_in"])
                updated["refresh_token_expires_in"] = r_in
                updated["refresh_token_expires_at"] = now + r_in
            updated["updated_at_epoch"] = now

            self._save_oauth_file(updated)
            update_env_access_token(access_tok, self.env_path)
            return access_tok

    def get_scoped_token(self, scopes: tuple[str, ...] | list[str] | str | None = None, *, force_refresh: bool = False) -> str:
        """Return a downscoped self-contained token for native Webex APIs (or main access token otherwise)."""
        with self._lock:
            supertoken = self.get_access_token(force_refresh=force_refresh)
            data = self._load_oauth_file() or {}
            if data.get("provider") != "webex_web_native":
                return supertoken

            available = str(data.get("scope") or "").split()
            avail_set = set(available)
            requested = (
                list(DEFAULT_NATIVE_SCOPES)
                if scopes is None
                else (scopes.split() if isinstance(scopes, str) else list(scopes))
            )
            effective = [s for s in requested if not avail_set or s in avail_set]
            if not effective and available:
                effective = [s for s in available if s != "spark:kms"]
            scope_str = " ".join(effective)
            if not scope_str:
                return supertoken

            scoped_map = dict(data.get("scoped_tokens") or {})
            cached = scoped_map.get(scope_str)
            now = int(time.time())
            if (
                not force_refresh
                and isinstance(cached, dict)
                and cached.get("access_token")
                and int(cached.get("expires_at") or 0) > now + REFRESH_MARGIN_SECONDS
            ):
                return str(cached["access_token"])

            token_url = (data.get("token_url") or DEFAULT_TOKEN_URL).strip()
            client_id = (data.get("client_id") or "").strip()
            resp = requests.post(
                token_url,
                data={
                    "grant_type": "urn:cisco:oauth:grant-type:scope-reduction",
                    "token": supertoken,
                    "scope": scope_str,
                    "client_id": client_id,
                    "self_contained_token": "true",
                },
                timeout=20,
            )
            if resp.status_code in (400, 401) and not force_refresh:
                supertoken = self.get_access_token(force_refresh=True)
                data = self._load_oauth_file() or {}
                client_id = (data.get("client_id") or "").strip()
                resp = requests.post(
                    token_url,
                    data={
                        "grant_type": "urn:cisco:oauth:grant-type:scope-reduction",
                        "token": supertoken,
                        "scope": scope_str,
                        "client_id": client_id,
                        "self_contained_token": "true",
                    },
                    timeout=20,
                )
            if not resp.ok:
                raise RuntimeError(f"Webex scope-reduction failed: HTTP {resp.status_code}")

            body = resp.json()
            scoped_tok = (body.get("access_token") or "").strip()
            if not scoped_tok:
                raise RuntimeError("Webex scope-reduction response did not contain access_token.")
            expires_in = int(body.get("expires_in") or 64800)
            scoped_map[scope_str] = {
                "access_token": scoped_tok,
                "expires_in": expires_in,
                "expires_at": now + expires_in,
                "scope": scope_str,
            }
            data["scoped_tokens"] = scoped_map
            self._save_oauth_file(data)
            return scoped_tok

    def get_access_token(self, force_refresh: bool = False) -> str:
        """Return a valid Bearer access token, auto-refreshing proactively when near expiry."""
        with self._lock:
            data = self._load_oauth_file()
            if data:
                tok = (data.get("access_token") or "").strip()
                exp = int(data.get("expires_at") or 0)
                can_refresh = bool(data.get("refresh_token") and data.get("client_id") and data.get("client_secret"))
                if tok and not force_refresh and (not exp or time.time() < exp - REFRESH_MARGIN_SECONDS):
                    return tok
                if can_refresh:
                    return self.refresh_access_token()
                if tok and not force_refresh:
                    return tok

            env_tok = self._read_fallback_env_token()
            if env_tok and not force_refresh:
                return env_tok
            raise RuntimeError("No valid Webex OAuth token available in .local/webex_oauth.json or .env.")
