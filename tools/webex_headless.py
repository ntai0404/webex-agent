"""Automated headless Playwright fallback runtime for Webex Web capabilities unavailable via REST.

Provides zero-manual-intervention headless browser execution using the isolated local
profile `.local/webex_runtime_profile` (never touching user's desktop Chrome `User Data`)
for:
1. Webex Calendar events (`store.calendar.events` E2EE), Call History (`store.calls.sessions`),
   and active Webex Web meeting slices (`store.meetings.meetings`) when Chrome CDP is closed.
2. Silent OAuth2 re-consent recovery if a refresh token expires or is revoked.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, TypeVar

import requests
from dotenv import dotenv_values

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE_DIR = DEFAULT_ROOT / ".local" / "webex_runtime_profile"
DEFAULT_ENV_PATH = DEFAULT_ROOT / ".env"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:4449/callback"

_HEADLESS_LOCK = threading.Lock()
_T = TypeVar("_T")


def _run_without_event_loop(fn: Callable[[], _T]) -> _T:
    """Execute Playwright Sync API cleanly even when invoked inside an active asyncio event loop."""
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False

    if not in_loop:
        return fn()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn).result()


def get_profile_dir() -> Path:
    return Path(os.environ.get("WEBEX_HEADLESS_PROFILE_DIR", str(DEFAULT_PROFILE_DIR)))


def is_headless_profile_ready() -> bool:
    p = get_profile_dir()
    return p.exists() and ((p / "Profile 1").exists() or (p / "Default").exists())


def launch_persistent_context(
    playwright_obj: Any,
    profile_dir: Path,
    *,
    headless: bool = True,
    timeout_ms: int = 20000,
) -> Any:
    """Launch an isolated persistent Chromium/Chrome context on profile_dir without touching user Chrome."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    prof_subdir = "Profile 1" if (profile_dir / "Profile 1").exists() else "Default"
    args = [
        f"--profile-directory={prof_subdir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
    ]
    if headless:
        args.extend(["--disable-gpu", "--disable-extensions"])
    viewport: dict[str, int] | None = {"width": 1280, "height": 800} if headless else None
    ignore_defaults = ["--enable-automation"]

    for kwargs in (
        {"channel": "chrome"},
        {},
    ):
        try:
            return playwright_obj.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=headless,
                args=args,
                ignore_default_args=ignore_defaults,
                viewport=viewport,
                timeout=timeout_ms,
                **kwargs,
            )
        except Exception:
            if not kwargs:
                raise


def _launch_persistent_context(playwright_obj: Any, profile_dir: Path) -> Any:
    return launch_persistent_context(playwright_obj, profile_dir, headless=True)


def check_meetings_headless(
    include_calls: bool = True,
    include_calendar: bool = True,
    timeout_seconds: float = 18.0,
) -> dict[str, Any]:
    """Load https://web.webex.com/meetings headlessly and extract meetings, calendar, and calls."""
    profile_dir = get_profile_dir()
    if not is_headless_profile_ready():
        raise RuntimeError(
            f"Headless runtime profile not initialized at {profile_dir}."
        )

    from playwright.sync_api import sync_playwright

    js_extract = f"""(() => {{
        const st = window.store?.getState?.() || {{}};
        const convos = st.conversations?.conversations || {{}};
        const includeCalls = {str(bool(include_calls)).lower()};
        const includeCalendar = {str(bool(include_calendar)).lower()};
        const mState = st.meetings || {{}};

        const meetings = Object.values(mState.meetings || {{}}).map(m => ({{
            id: m.id,
            convo_id: m.convoId || null,
            room_name: convos[m.convoId]?.displayName || m.meetingInfo?.meetingName || null,
            type: m.type || null,
            state: m.state || null,
            meeting_state: m.meetingState || null,
            is_joined: Boolean(m.isJoined),
            moderator: Boolean(m.moderator),
            owner_id: m.owner || null,
            host_name: m.host?.name || null,
            host_id: m.host?.id || null,
            meeting_number: m.meetingNumber || null,
            scheduled_start_utc: m.scheduledMeeting?.start || null,
            duration_minutes: m.scheduledMeeting?.durationMinutes || null,
            webex_link: m.webExMeetingLink || null
        }}));

        const calendar_events = includeCalendar
            ? Object.values(st.calendar?.events || {{}}).map(ev => {{
                const parts = ev.encryptedParticipants || [];
                const org = parts.find(p => p.id === ev.organizer) || {{}};
                return {{
                    id: ev.id,
                    subject: ev.encryptedSubject || null,
                    location: ev.encryptedLocation || null,
                    start_utc: ev.start || null,
                    duration_minutes: ev.durationMinutes || null,
                    is_recurring: Boolean(ev.isRecurring),
                    organizer_id: ev.organizer || null,
                    organizer_name: org.encryptedName || null,
                    organizer_email: org.encryptedEmailAddress || null,
                    participant_count: parts.length
                }};
            }})
            : [];

        const recent_calls = includeCalls
            ? Object.values(st.calls?.sessions || {{}}).map(s => ({{
                id: s.id,
                direction: s.direction || null,
                disposition: s.disposition || null,
                date: s.formattedStartDate?.date || null,
                time: s.formattedStartDate?.time || null,
                duration: s.formattedDuration || null,
                name: s.other?.name || null,
                owner_id: s.other?.ownerId || null,
                sip_address: s.sipAddress || null
            }}))
            : [];

        const toasts = [...document.querySelectorAll('mdc-toast, [data-test="meeting-reminder-toast"]')].map(el => ({{
            dt: el.getAttribute('data-test'),
            text: (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 200)
        }}));

        return {{
            url: location.href.split('?')[0],
            has_store: Boolean(window.store?.getState),
            active_meeting_id: mState.activeMeetingId || null,
            is_initializing_meeting: Boolean(mState.isInitializingMeeting),
            active_calls: st.calling?.calls || [],
            alert_ids: st.alerts?.alertIds || [],
            meeting_alert_ids: st.alerts?.meetingAlertIds || [],
            toasts,
            meetings,
            calendar_events,
            recent_calls,
        }};
    }})()"""

    def _worker() -> dict[str, Any]:
        with _HEADLESS_LOCK:
            with sync_playwright() as p:
                ctx = _launch_persistent_context(p, profile_dir)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto("https://web.webex.com/meetings", wait_until="domcontentloaded", timeout=30000)

                    deadline = time.monotonic() + max(5.0, float(timeout_seconds))
                    snapshot: dict[str, Any] = {}
                    settled_after_cal = False
                    while time.monotonic() < deadline:
                        page.wait_for_timeout(1200)
                        snapshot = page.evaluate(js_extract)
                        cur_url = snapshot.get("url") or ""
                        if "idbroker" in cur_url or "/sign-in" in cur_url:
                            raise RuntimeError(
                                f"Headless Webex session requires sign-in ({cur_url})."
                            )
                        has_cal = len(snapshot.get("calendar_events") or []) > 0
                        has_calls = len(snapshot.get("recent_calls") or []) > 0
                        if (not include_calendar or has_cal) and (not include_calls or has_calls):
                            break
                        if has_cal and not settled_after_cal:
                            settled_after_cal = True
                            # Allow one extra beat for recent_calls slice to settle after calendar arrives
                            page.wait_for_timeout(1800)
                            snapshot = page.evaluate(js_extract)
                            break

                    return snapshot
                finally:
                    ctx.close()

    return _run_without_event_loop(_worker)


def reauthorize_oauth(oauth_data: dict[str, Any]) -> dict[str, Any] | None:
    """Silently re-run OAuth2 flow via headless Chrome using saved session + .env."""
    profile_dir = get_profile_dir()
    if oauth_data.get("provider") == "webex_web_native":
        if not is_headless_profile_ready():
            return None
        from playwright.sync_api import sync_playwright
        from tools.webex_kms import WebexKmsKeyStore

        def _native_reauth() -> dict[str, Any] | None:
            with _HEADLESS_LOCK:
                with sync_playwright() as p:
                    ctx = _launch_persistent_context(p, profile_dir)
                    try:
                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                        page.goto("https://web.webex.com/spaces", wait_until="domcontentloaded", timeout=30000)
                        for _ in range(20):
                            if page.evaluate("() => Boolean(window.webex?.canAuthorize && window.webex?.credentials?.supertoken?.refresh_token)"):
                                payload, kms_keys, _ = extract_webex_native_from_page(page, warm_rooms=4)
                                if kms_keys:
                                    WebexKmsKeyStore().merge_keys(kms_keys)
                                return payload
                            page.wait_for_timeout(1200)
                        return None
                    finally:
                        ctx.close()

        return _run_without_event_loop(_native_reauth)

    client_id = (oauth_data.get("client_id") or "").strip()
    client_secret = (oauth_data.get("client_secret") or "").strip()
    redirect_uri = (oauth_data.get("redirect_uri") or DEFAULT_REDIRECT_URI).strip()
    scope = (oauth_data.get("scope") or "").strip()
    token_url = (oauth_data.get("token_url") or "https://webexapis.com/v1/access_token").strip()
    if not (client_id and client_secret and scope and is_headless_profile_ready()):
        return None

    env_path = Path(os.environ.get("WEBEX_ENV_PATH", str(DEFAULT_ENV_PATH)))
    env = dotenv_values(env_path) if env_path.exists() else {}
    email = (env.get("name") or env.get("WEBEX_EMAIL") or "").strip()
    password = (env.get("pass") or env.get("WEBEX_PASSWORD") or "").strip()

    import http.server
    from playwright.sync_api import sync_playwright

    parsed_redir = urllib.parse.urlparse(redirect_uri)
    host = parsed_redir.hostname or "127.0.0.1"
    port = parsed_redir.port or 4449
    cb_path = parsed_redir.path or "/callback"

    result: dict[str, Any] = {"code": None, "state": None, "error": None}
    event = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            p = urllib.parse.urlparse(self.path)
            if p.path != cb_path:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(p.query)
            result["code"] = (qs.get("code") or [None])[0]
            result["state"] = (qs.get("state") or [None])[0]
            result["error"] = (qs.get("error") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"OK")
            event.set()

        def log_message(self, *args: Any) -> None:
            return

    srv = http.server.HTTPServer((host, port), CallbackHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        state = secrets.token_urlsafe(16)
        auth_qs = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": scope,
                "state": state,
            }
        )
        def _auth_worker() -> None:
            with _HEADLESS_LOCK:
                with sync_playwright() as p:
                    ctx = _launch_persistent_context(p, profile_dir)
                    try:
                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                        page.goto(f"https://webexapis.com/v1/authorize?{auth_qs}", wait_until="domcontentloaded", timeout=30000)
                        for _ in range(10):
                            page.wait_for_timeout(2000)
                            if event.is_set():
                                break
                            body_head = (page.locator("body").inner_text() or "").lower()
                            for sel in ("button:has-text('Accept')", "input[value='Accept']", "button:has-text('Allow')"):
                                loc = page.locator(sel).first
                                if loc.count() > 0 and loc.is_visible() and (
                                    "authorize" in page.url.lower()
                                    or "requesting" in body_head
                                    or "permission" in body_head
                                ):
                                    loc.click()
                                    break
                            email_in = page.locator("input[type='email'], input[name='IDToken1'], input[id='IDToken1']").first
                            if email_in.count() > 0 and email_in.is_visible() and email:
                                if not email_in.input_value():
                                    email_in.fill(email)
                                btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Sign In'), button:has-text('Next')").first
                                if btn.count() > 0 and btn.is_visible():
                                    btn.click()
                                continue
                            pw_in = page.locator("input[type='password'], input[name='Passwd'], input[name='IDToken2']").first
                            if pw_in.count() > 0 and pw_in.is_visible() and password:
                                pw_in.fill(password)
                                btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Sign In'), button:has-text('Next')").first
                                if btn.count() > 0 and btn.is_visible():
                                    btn.click()
                                continue
                        event.wait(timeout=8)
                    finally:
                        ctx.close()

        _run_without_event_loop(_auth_worker)
    finally:
        srv.shutdown()
        srv.server_close()

    if result.get("error") or not result.get("code") or result.get("state") != state:
        return None

    tr = requests.post(
        token_url,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": result["code"],
            "redirect_uri": redirect_uri,
        },
        timeout=20,
    )
    if not tr.ok:
        return None
    tj = tr.json()
    if not tj.get("access_token"):
        return None

    now = int(time.time())
    updated = dict(oauth_data)
    updated["access_token"] = tj["access_token"]
    if tj.get("refresh_token"):
        updated["refresh_token"] = tj["refresh_token"]
    updated["expires_in"] = int(tj.get("expires_in") or 1209600)
    updated["expires_at"] = now + updated["expires_in"]
    if tj.get("refresh_token_expires_in"):
        updated["refresh_token_expires_in"] = int(tj["refresh_token_expires_in"])
        updated["refresh_token_expires_at"] = now + updated["refresh_token_expires_in"]
    updated["updated_at_epoch"] = now
    return updated


def extract_webex_native_from_page(
    page: Any,
    *,
    warm_rooms: int = 8,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, str]]:
    """Extract Webex Web native OAuth2 + refresh_token, service URLs, and cached KMS JWKs from a signed-in page."""
    from tools.webex_kms import normalize_jwk

    raw = page.evaluate(
        """async (warmRooms) => {
            const w = window.webex;
            if (!w?.canAuthorize || !w?.credentials?.supertoken?.refresh_token) {
                throw new Error("Webex Web session lacks supertoken refresh_token.");
            }
            const cfg = w.config?.credentials || {};
            const st = w.credentials.supertoken;
            const idbBase = (cfg.idbroker?.url || "https://idbroker.webex.com").replace(/\\/$/, "");
            const tokenUrl = cfg.tokenUrl || st.config?.tokenUrl || (idbBase + "/idb/oauth2/v1/access_token");

            const services = {};
            for (const svc of ["conversation", "calendar", "wdm", "locus", "encryption"]) {
                try {
                    const u = await Promise.resolve(w.internal?.services?.get?.(svc));
                    if (typeof u === "string" && u.startsWith("http")) services[svc] = u.replace(/\\/$/, "");
                } catch {}
            }

            let userInfo = {displayName: "", email: "", id: w.internal?.device?.userId || ""};
            try {
                const me = await w.people?.get?.("me");
                if (me) {
                    userInfo = {
                        displayName: me.displayName || "",
                        email: (me.emails && me.emails[0]) || "",
                        id: me.id || userInfo.id || "",
                    };
                }
            } catch {}

            // Harvest KMS keys already unwrapped in localStorage and warm recent rooms/calendar if requested
            const rawUnb = JSON.parse(localStorage.getItem("webex-web-client-unbounded") || "{}");
            const encMap = Object.assign({}, rawUnb.Encryption || {});
            const keyUrlsToWarm = new Set();
            if (warmRooms > 0 && w.internal?.encryption?.getKey) {
                const state = window.store?.getState?.() || {};
                const convos = Object.values(state.conversations?.conversations || {})
                    .sort((a, b) => Number(b.lastReadableActivityDate || 0) - Number(a.lastReadableActivityDate || 0))
                    .slice(0, warmRooms);
                for (const c of convos) {
                    const ku = c.encryptionKeyUrl || c.defaultActivityEncryptionKeyUrl;
                    if (ku && !encMap[ku]) keyUrlsToWarm.add(ku);
                }
                for (const ev of Object.values(state.calendar?.events || {})) {
                    if (ev.encryptionKeyUrl && !encMap[ev.encryptionKeyUrl]) keyUrlsToWarm.add(ev.encryptionKeyUrl);
                }
                for (const ku of [...keyUrlsToWarm].slice(0, 12)) {
                    try {
                        const kobj = await Promise.race([
                            w.internal.encryption.getKey(ku),
                            new Promise(res => setTimeout(() => res(null), 2500))
                        ]);
                        if (kobj?.jwk) encMap[ku] = kobj;
                    } catch {}
                }
            }

            return {
                token_url: tokenUrl,
                redirect_uri: cfg.redirect_uri || "https://web.webex.com",
                client_id: cfg.client_id || "",
                client_secret: cfg.client_secret || "",
                scope: st.scope || cfg.scope || "",
                access_token: st.access_token || "",
                refresh_token: st.refresh_token || "",
                expires_in: Number(st.expires_in || 1209599),
                refresh_token_expires_in: Number(st.refresh_token_expires_in || 7714668),
                me_uuid: w.internal?.device?.userId || "",
                services,
                userInfo,
                encMap,
            };
        }""",
        int(warm_rooms),
    )

    if not (raw.get("client_id") and raw.get("client_secret") and raw.get("access_token") and raw.get("refresh_token")):
        raise RuntimeError("Webex Web native session did not expose confidential OAuth2 credentials.")

    now = int(time.time())
    expires_in = int(raw.get("expires_in") or 1209599)
    r_expires_in = int(raw.get("refresh_token_expires_in") or 7714668)
    payload: dict[str, Any] = {
        "provider": "webex_web_native",
        "token_url": raw["token_url"],
        "redirect_uri": raw["redirect_uri"],
        "client_id": raw["client_id"],
        "client_secret": raw["client_secret"],
        "scope": raw["scope"],
        "access_token": raw["access_token"],
        "refresh_token": raw["refresh_token"],
        "expires_in": expires_in,
        "expires_at": now + expires_in,
        "refresh_token_expires_in": r_expires_in,
        "refresh_token_expires_at": now + r_expires_in,
        "updated_at_epoch": now,
        "me_uuid": raw.get("me_uuid") or "",
        "services": raw.get("services") or {},
        "scoped_tokens": {},
    }
    kms_keys: dict[str, dict[str, Any]] = {}
    for k_uri, entry in (raw.get("encMap") or {}).items():
        norm = normalize_jwk(entry)
        if isinstance(k_uri, str) and norm:
            kms_keys[k_uri] = norm
    uinfo = {
        "displayName": str((raw.get("userInfo") or {}).get("displayName") or ""),
        "email": str((raw.get("userInfo") or {}).get("email") or ""),
        "id": str((raw.get("userInfo") or {}).get("id") or ""),
    }
    return payload, kms_keys, uinfo


def fetch_kms_keys_headless(
    key_uris: list[str],
    profile_dir: Path | None = None,
    timeout_seconds: float = 20.0,
) -> dict[str, dict[str, Any]]:
    """Resolve missing Webex KMS key URIs headlessly via `.local/webex_runtime_profile`."""
    from playwright.sync_api import sync_playwright
    from tools.webex_kms import normalize_jwk

    target_profile = profile_dir or get_profile_dir()
    uris = [u for u in dict.fromkeys(key_uris or []) if isinstance(u, str) and u.startswith("kms://")]
    if not target_profile.exists() or not ((target_profile / "Profile 1").exists() or (target_profile / "Default").exists()):
        return {}

    def _worker() -> dict[str, dict[str, Any]]:
        with _HEADLESS_LOCK:
            with sync_playwright() as p:
                ctx = _launch_persistent_context(p, target_profile)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto("https://web.webex.com/spaces", wait_until="domcontentloaded", timeout=30000)
                    deadline = time.monotonic() + max(5.0, float(timeout_seconds))
                    ready = False
                    last_state: dict[str, Any] = {}
                    while time.monotonic() < deadline:
                        state = page.evaluate(
                            """() => ({
                                url: String(location.href || ""),
                                canAuth: Boolean(window.webex?.canAuthorize),
                                mercConn: Boolean(window.webex?.internal?.mercury?.connected),
                                hasGetKey: Boolean(window.webex?.internal?.encryption?.getKey),
                            })"""
                        ) or {}
                        last_state = state
                        cur_url = str(state.get("url") or "")
                        if "idbroker" in cur_url or "/sign-in" in cur_url:
                            raise RuntimeError(
                                f"Headless Webex session requires sign-in ({cur_url})."
                            )
                        if state.get("canAuth") and state.get("mercConn") and state.get("hasGetKey"):
                            ready = True
                            break
                        page.wait_for_timeout(1000)
                    if not ready:
                        raise RuntimeError(
                            f"Headless Webex encryption SDK not ready before timeout (url={last_state.get('url')}, "
                            f"canAuth={last_state.get('canAuth')}, mercConn={last_state.get('mercConn')}, "
                            f"hasGetKey={last_state.get('hasGetKey')})."
                        )
                    raw_map = page.evaluate(
                        """async (reqUris) => {
                            const w = window.webex;
                            const rawUnb = JSON.parse(localStorage.getItem("webex-web-client-unbounded") || "{}");
                            const encMap = Object.assign({}, rawUnb.Encryption || {});
                            for (const ku of reqUris) {
                                if (encMap[ku]) continue;
                                try {
                                    const k = await Promise.race([
                                        w.internal.encryption.getKey(ku),
                                        new Promise(res => setTimeout(() => res(null), 10000))
                                    ]);
                                    if (k?.jwk) encMap[ku] = {jwk: k.jwk, uri: ku};
                                } catch {}
                            }
                            return encMap;
                        }""",
                        uris,
                    )
                    out: dict[str, dict[str, Any]] = {}
                    for k_uri, entry in (raw_map or {}).items():
                        norm = normalize_jwk(entry)
                        if isinstance(k_uri, str) and norm:
                            out[k_uri] = norm
                    return out
                finally:
                    ctx.close()

    return _run_without_event_loop(_worker)
