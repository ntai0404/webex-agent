"""MCP server for reading Webex spaces, messages, threads, meetings, and attachments.

Operates Chrome-independently by default via Official Webex OAuth2 + REST API
(`tools/webex_oauth.py` + `tools/webex_rest.py`), automatically uses an isolated
headless Playwright runtime (`tools/webex_headless.py`) for Webex Calendar & Call
History not exposed by Webex REST API, and retains Chrome CDP (`http://127.0.0.1:4444`)
as an optional live browser transport.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
import websocket
from mcp.server.fastmcp import FastMCP

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools.webex_headless import (  # noqa: E402
    check_meetings_headless,
    fetch_kms_keys_headless,
    is_headless_profile_ready,
    reauthorize_oauth,
)
from tools.webex_oauth import WebexOAuthManager  # noqa: E402
from tools.webex_rest import WebexRestClient  # noqa: E402

VN_TZ = timezone(timedelta(hours=7))
DEFAULT_CDP_URL = os.environ.get("WEBEX_CDP_URL", "http://127.0.0.1:4444").rstrip("/")
DEFAULT_DOWNLOAD_DIR = ROOT_DIR / "downloads" / "webex_mcp"

_OAUTH_MANAGER = WebexOAuthManager(reauth_callback=reauthorize_oauth)
_REST_CLIENT = WebexRestClient(oauth=_OAUTH_MANAGER, kms_fetcher=fetch_kms_keys_headless)

# Shared JS helpers injected into Runtime.evaluate expressions.
_JS_TIME_HELPERS = """
const _toEpochMs = (v) => {
    if (typeof v === 'number' && Number.isFinite(v)) return v;
    if (typeof v === 'string' && v.trim()) {
        const s = v.trim();
        if (/^\\d+(\\.\\d+)?$/.test(s)) return Number(s);
        const parsed = Date.parse(s);
        return Number.isFinite(parsed) ? parsed : 0;
    }
    return 0;
};
const _isCompactJwe = (s) => typeof s === 'string' && /^[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]*\\.[A-Za-z0-9_-]*\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]*$/.test(s);
"""

_JS_SHAPE_ACTIVITY = """
const _shapeActivity = (a, fallbackParentId = null, fromMetadataOnly = false) => {
    const rawText = a.object?.displayName || '';
    const rawContent = a.object?.content || '';
    const hasEncryptedFile = (a.object?.files?.items || []).some(
        f => _isCompactJwe(f.displayName) || (typeof f.scr === 'string' && _isCompactJwe(f.scr))
    );
    const isUndecrypted = Boolean(
        a.encryptionKeyUrl && (fromMetadataOnly || _isCompactJwe(rawText) || _isCompactJwe(rawContent) || hasEncryptedFile)
    );
    return {
        id: a.id,
        verb: a.verb,
        published: a.published,
        actor: a.actor?.displayName || null,
        actorEmail: a.actor?.emailAddress || null,
        parentId: a.parent?.id || fallbackParentId,
        objectType: a.object?.objectType || null,
        text: isUndecrypted ? '' : rawText,
        content: isUndecrypted ? '' : rawContent,
        ciphertextUndecrypted: isUndecrypted,
        files: (a.object?.files?.items || []).map(f => ({
            displayName: (f.displayName && !_isCompactJwe(f.displayName)) ? f.displayName : null,
            mimeType: f.mimeType || null,
            fileSize: f.fileSize || null,
            hasScr: Boolean((f.scr && f.scr.key) || (typeof f.scr === 'string' && f.scr.length > 0)),
            url: f.url || null
        }))
    };
};
"""

_JS_FETCH_METADATA_HELPER = """
const _fetchMetadataPage = async (conv, convoUrl, limit, maxDate) => {
    try {
        const qs = {limit, uuidEntryFormat: true};
        if (maxDate) qs.maxDate = maxDate;
        const raw = await conv.request({url: convoUrl + '/activities', qs, disableTransform: true});
        return {ok: true, error: null, items: raw?.body?.items || []};
    } catch (e) {
        return {ok: false, error: String(e), items: []};
    }
};
"""

_JS_MERGE_CONVERSATIONS = """
const _loadMergedConversations = async (doRefresh, refreshLimit = 150) => {
    const stConvos = window.store?.getState?.()?.conversations?.conversations || {};
    const merged = new Map();
    for (const c of Object.values(stConvos)) {
        merged.set(c.id, {
            id: c.id,
            displayName: c.displayName || '',
            isOneOnOne: Boolean(c.isOneOnOne),
            lastReadableActivityDate: _toEpochMs(c.lastReadableActivityDate),
            url: c.url,
            source: 'redux_cache'
        });
    }
    let listSource = 'redux_cache';
    let refreshError = null;
    if (doRefresh && window.webex?.internal?.conversation) {
        try {
            const res = await window.webex.internal.conversation.list({conversationsLimit: refreshLimit});
            const items = Array.isArray(res) ? res : (res?.items || []);
            listSource = 'live_sdk_merged_with_store';
            for (const c of items) {
                const prev = merged.get(c.id);
                const liveMs = _toEpochMs(c.lastReadableActivityDate || c.lastRelevantActivityDate || c.published);
                const prevMs = prev?.lastReadableActivityDate || 0;
                merged.set(c.id, {
                    id: c.id,
                    displayName: prev?.displayName || c.displayName || '',
                    isOneOnOne: prev?.isOneOnOne ?? Boolean(c.isOneOnOne),
                    lastReadableActivityDate: Math.max(liveMs, prevMs),
                    url: c.url || prev?.url,
                    source: 'live_sdk'
                });
            }
        } catch (e) {
            listSource = 'redux_cache_fallback';
            refreshError = String(e);
        }
    }
    return {listSource, refreshError, items: [...merged.values()]};
};
"""


def _compose_js(
    body: str,
    *,
    include_shape: bool = False,
    include_merge: bool = False,
    include_fetch_meta: bool = False,
) -> str:
    """Wrap an async IIFE body with deduplicated JS helper definitions."""
    parts = [_JS_TIME_HELPERS]
    if include_shape:
        parts.append(_JS_SHAPE_ACTIVITY)
    if include_merge:
        parts.append(_JS_MERGE_CONVERSATIONS)
    if include_fetch_meta:
        parts.append(_JS_FETCH_METADATA_HELPER)
    parts.append(body)
    prelude = "\n".join(parts)
    return f"(async () => {{\n{prelude}\n}})()"

mcp = FastMCP("webex_web")


def _is_cdp_available(cdp_url: str = DEFAULT_CDP_URL) -> bool:
    """Return True only if an open web.webex.com tab is currently reachable over CDP."""
    import socket
    import urllib.parse

    try:
        parsed = urllib.parse.urlparse((cdp_url or DEFAULT_CDP_URL).strip())
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=0.25):
            pass
        ws_url, _, _ = _get_webex_ws_url(cdp_url)
        return bool(ws_url)
    except Exception:
        return False


def _select_backend(cdp_url: str = DEFAULT_CDP_URL) -> str:
    """Select active MCP transport (`rest` first when configured; `cdp` if forced or fallback)."""
    forced = os.environ.get("WEBEX_MCP_BACKEND", "auto").strip().lower()
    if forced == "cdp":
        return "cdp"
    if forced == "rest":
        return "rest"
    if _REST_CLIENT.oauth.is_configured():
        return "rest"
    if _is_cdp_available(cdp_url):
        return "cdp"
    return "rest"


def _get_webex_ws_url(cdp_url: str = DEFAULT_CDP_URL) -> tuple[str, str, str]:
    """Return (webSocketDebuggerUrl, page_url, page_title) for an open web.webex.com tab."""
    base = (cdp_url or DEFAULT_CDP_URL).rstrip("/")
    resp = requests.get(f"{base}/json/list", timeout=1.5)
    resp.raise_for_status()
    for page in resp.json():
        if page.get("type") == "page" and "web.webex.com" in (page.get("url") or ""):
            ws_url = page.get("webSocketDebuggerUrl")
            if ws_url:
                return ws_url, page.get("url", ""), page.get("title", "")
    raise RuntimeError(
        f"No open https://web.webex.com tab found at {base}. "
        "Open Webex Web in the CDP-enabled Chrome instance first."
    )


def _cdp_eval(
    expression: str,
    cdp_url: str = DEFAULT_CDP_URL,
    await_promise: bool = True,
    timeout: float = 30,
) -> Any:
    """Evaluate JavaScript in the open Webex Web tab over CDP WebSocket."""
    ws_url, _, _ = _get_webex_ws_url(cdp_url)
    ws = websocket.create_connection(ws_url, timeout=timeout)
    try:
        ws.send(
            json.dumps(
                {
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": await_promise,
                    },
                }
            )
        )
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") != 1:
                continue
            if "error" in msg:
                raise RuntimeError(f"CDP protocol error: {msg['error']}")
            result = msg.get("result", {})
            if "exceptionDetails" in result:
                desc = (
                    result["exceptionDetails"]
                    .get("exception", {})
                    .get("description")
                    or result["exceptionDetails"].get("text")
                    or str(result["exceptionDetails"])
                )
                raise RuntimeError(f"Page JS error: {desc}")
            return result.get("result", {}).get("value")
    finally:
        ws.close()


def _utc_iso_to_vn(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    return dt.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def _to_epoch_ms(val: int | float | str | None) -> int | None:
    """Normalize epoch milliseconds, numeric strings, or ISO-8601 timestamps to epoch ms."""
    if val is None or val == "" or val == 0:
        return None
    if isinstance(val, (int, float)):
        return int(val) if val > 0 else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            num = float(s)
            return int(num) if num > 0 else None
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    raise TypeError(f"Unsupported timestamp value: {type(val).__name__}")


def _ms_to_vn(ms: int | float | str | None) -> str | None:
    epoch_ms = _to_epoch_ms(ms)
    if not epoch_ms:
        return None
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
        .astimezone(VN_TZ)
        .strftime("%Y-%m-%d %H:%M:%S %z")
    )


def _parse_vn_date_bound(date_str: str, end_of_day: bool = False) -> datetime | None:
    """Parse YYYY-MM-DD or ISO datetime in Asia/Saigon (+07:00) to UTC-aware datetime."""
    s = (date_str or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        dt = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=VN_TZ)
        if end_of_day:
            dt = dt + timedelta(days=1) - timedelta(microseconds=1)
        return dt.astimezone(timezone.utc)
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    return dt.astimezone(timezone.utc)


def _format_activity(act: dict[str, Any]) -> dict[str, Any]:
    files_raw = act.get("files") or []
    files = [
        {
            "index": idx,
            "displayName": f.get("displayName"),
            "mimeType": f.get("mimeType"),
            "fileSize": f.get("fileSize"),
            "hasScr": bool(f.get("hasScr")),
            "url": f.get("url"),
        }
        for idx, f in enumerate(files_raw)
    ]
    published = act.get("published")
    out = {
        "id": act.get("id"),
        "verb": act.get("verb"),
        "published_utc": published,
        "published_vn": _utc_iso_to_vn(published),
        "actor_name": act.get("actor"),
        "actor_email": act.get("actorEmail"),
        "parent_id": act.get("parentId"),
        "object_type": act.get("objectType"),
        "text": act.get("text") or "",
        "html": act.get("content") or "",
        "files": files,
    }
    if act.get("ciphertextUndecrypted"):
        out["ciphertext_undecrypted"] = True
    return out


def _resolve_conversation(
    conversation_id: str = "",
    room_name: str = "",
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Resolve a Webex conversation {id, url, displayName} by ID or room_name substring."""
    cid = (conversation_id or "").strip()
    rname = (room_name or "").strip()
    if not cid and not rname:
        raise ValueError("Provide either conversation_id or room_name.")

    js = _compose_js(
        f"""
        const cid = {json.dumps(cid)};
        const rname = {json.dumps(rname)}.toLowerCase();
        const matchFn = (c) => cid ? c.id === cid : c.displayName.toLowerCase().includes(rname);

        const cached = await _loadMergedConversations(false);
        let matches = cached.items.filter(matchFn);
        if (matches.length === 0) {{
            const live = await _loadMergedConversations(true, 150);
            matches = live.items.filter(matchFn);
        }}
        matches.sort((a, b) => (b.lastReadableActivityDate || 0) - (a.lastReadableActivityDate || 0));
        return matches;
        """,
        include_merge=True,
    )
    matches = _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=20)
    if not matches:
        raise LookupError(f"Conversation not found for id={cid!r}, room_name={rname!r}")
    if rname and not cid:
        exact = [m for m in matches if m["displayName"].strip().lower() == rname.lower()]
        if exact:
            return exact[0]
    return matches[0]


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "attachment").strip())
    return cleaned or "attachment"


@mcp.tool()
def webex_status(cdp_url: str = DEFAULT_CDP_URL) -> dict[str, Any]:
    """Check Webex OAuth/REST connectivity, headless fallback readiness, and optional Chrome CDP status."""
    if _select_backend(cdp_url) == "rest":
        status = _REST_CLIENT.status(cdp_url=cdp_url)
        status["ws_connected"] = _is_cdp_available(cdp_url)
        status["headless_profile_ready"] = is_headless_profile_ready()
        return status

    ws_url, page_url, page_title = _get_webex_ws_url(cdp_url)
    info_js = """(() => {
        const hasSdk = Boolean(window.webex?.internal?.conversation);
        const hasStore = Boolean(window.store?.getState);
        const st = hasStore ? window.store.getState() : {};
        const convoCount = Object.keys(st.conversations?.conversations || {}).length;
        const activeId = st.conversations?.activeConversationId || null;
        const merc = window.webex?.internal?.mercury;
        const innerMerc = merc?._mercury;
        const mercury = {
            connected: Boolean(merc?.connected),
            connecting: Boolean(innerMerc?.connecting),
            listening: Boolean(innerMerc?.listening),
            socketState: innerMerc?.socket?.readyState ?? null,
            lastError: innerMerc?.lastError ? String(innerMerc.lastError) : null
        };
        return {hasSdk, hasStore, convoCount, activeConversationId: activeId, mercury};
    })()"""
    info = _cdp_eval(info_js, cdp_url=cdp_url, await_promise=False, timeout=10)
    me = None
    try:
        me = _cdp_eval(
            """(async () => {
                if (!window.webex?.people?.get) return null;
                const p = await window.webex.people.get('me');
                return {
                    id: p?.id || null,
                    displayName: p?.displayName || null,
                    emails: p?.emails || []
                };
            })()""",
            cdp_url=cdp_url,
            await_promise=True,
            timeout=5,
        )
    except Exception as exc:
        me = {"error": str(exc)}
    info["me"] = me
    return {
        "cdp_url": cdp_url,
        "transport": "chrome_cdp",
        "chrome_cdp_required": True,
        "page_url": page_url,
        "page_title": page_title,
        "ws_connected": bool(ws_url),
        "headless_profile_ready": is_headless_profile_ready(),
        **info,
    }


@mcp.tool()
def webex_list_spaces(
    search: str = "",
    limit: int = 50,
    refresh: bool = False,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """List Webex spaces and 1:1 DMs sorted by latest activity (with Asia/Saigon timestamps)."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.list_spaces(search=search, limit=limit, refresh=refresh)

    lim = max(1, min(int(limit), 300))

    def _run_list(do_refresh: bool, timeout_s: float) -> dict[str, Any]:
        js = _compose_js(
            f"""
            const search = {json.dumps((search or '').strip().lower())};
            const doRefresh = {json.dumps(bool(do_refresh))};
            const lim = {lim};
            const loaded = await _loadMergedConversations(doRefresh, Math.max(lim, 150));
            let arr = loaded.items;
            if (search) {{
                arr = arr.filter(c => c.displayName.toLowerCase().includes(search) || c.id.toLowerCase().includes(search));
            }}
            arr.sort((a, b) => (b.lastReadableActivityDate || 0) - (a.lastReadableActivityDate || 0));
            return {{
                source: loaded.listSource,
                refresh_error: loaded.refreshError,
                total: arr.length,
                items: arr.slice(0, lim)
            }};
            """,
            include_merge=True,
        )
        return _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=timeout_s)

    if refresh:
        try:
            data = _run_list(True, 15)
        except (TimeoutError, websocket.WebSocketException, RuntimeError) as exc:
            data = _run_list(False, 10)
            data["source"] = "redux_cache_fallback"
            data["refresh_error"] = str(exc)
    else:
        data = _run_list(False, 10)
    list_source = data.get("source")
    is_live_convo_meta = list_source == "live_sdk_merged_with_store"
    data["verification_level"] = "conversation_metadata_only" if is_live_convo_meta else "redux_cache_only"
    data["verification_status"] = "CONVERSATION_METADATA_ONLY" if is_live_convo_meta else "REDUX_CACHE_ONLY"
    for item in data.get("items", []):
        ms = _to_epoch_ms(item.get("lastReadableActivityDate"))
        item["lastReadableActivityDate"] = ms or 0
        item["lastReadableVN"] = _ms_to_vn(ms)
        item["verification_level"] = (
            "conversation_metadata_only" if item.get("source") == "live_sdk" else "redux_cache_only"
        )
    return data


def _normalize_meetings_payload(
    data: dict[str, Any],
    *,
    extra_meetings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Attach +07:00 VN timestamps, deduplicate merged REST meetings, and sort calendar events."""
    seen_ids: set[str] = set()
    merged_meetings: list[dict[str, Any]] = []
    for m in [*(extra_meetings or []), *(data.get("meetings") or [])]:
        mid = m.get("id")
        if mid and mid in seen_ids:
            continue
        if mid:
            seen_ids.add(mid)
        item = dict(m)
        if not item.get("scheduled_start_vn"):
            item["scheduled_start_vn"] = _utc_iso_to_vn(item.get("scheduled_start_utc"))
        merged_meetings.append(item)

    cal_events = []
    for ev in data.get("calendar_events") or []:
        ev_copy = dict(ev)
        ev_copy["start_vn"] = _utc_iso_to_vn(ev_copy.get("start_utc"))
        cal_events.append(ev_copy)
    cal_events.sort(key=lambda x: x.get("start_utc") or "")

    return {
        "active_meeting_id": data.get("active_meeting_id"),
        "is_initializing_meeting": bool(data.get("is_initializing_meeting", False)),
        "active_calls": data.get("active_calls") or [],
        "alert_ids": data.get("alert_ids") or [],
        "meeting_alert_ids": data.get("meeting_alert_ids") or [],
        "toasts": data.get("toasts") or [],
        "meetings": merged_meetings,
        "calendar_events": cal_events,
        "recent_calls": data.get("recent_calls") or [],
    }


def _read_meetings_cdp(
    include_calls: bool = True,
    include_calendar: bool = True,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    js = f"""(() => {{
        const st = window.store?.getState?.() || {{}};
        const convos = st.conversations?.conversations || {{}};
        const includeCalls = {json.dumps(bool(include_calls))};
        const includeCalendar = {json.dumps(bool(include_calendar))};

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
            active_meeting_id: mState.activeMeetingId || null,
            is_initializing_meeting: Boolean(mState.isInitializingMeeting),
            active_calls: st.calling?.calls || [],
            alert_ids: st.alerts?.alertIds || [],
            meeting_alert_ids: st.alerts?.meetingAlertIds || [],
            toasts,
            meetings,
            calendar_events,
            recent_calls
        }};
    }})()"""
    return _cdp_eval(js, cdp_url=cdp_url, await_promise=False)


@mcp.tool()
def webex_check_meetings(
    include_calls: bool = True,
    include_calendar: bool = True,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Inspect Webex meetings, calendar events, and call history using REST + automated browser/CDP fallback."""
    if _select_backend(cdp_url) == "cdp":
        raw = _read_meetings_cdp(include_calls=include_calls, include_calendar=include_calendar, cdp_url=cdp_url)
        out = _normalize_meetings_payload(raw)
        out["freshness"] = {"source": "redux_cache", "note": "Reads synced store.meetings/calendar/calls slices"}
        return out

    rest_meetings = _REST_CLIENT.list_scheduled_meetings()
    if not include_calls and not include_calendar:
        out = _normalize_meetings_payload({}, extra_meetings=rest_meetings)
        out["freshness"] = {
            "source": "official_rest_api",
            "verification_level": "rest_meetings_only",
            "verification_status": "VERIFIED",
            "chrome_cdp_required": False,
            "rest_meetings_checked": True,
            "headless_fallback_used": False,
            "note": "Checked official /v1/meetings REST API cleanly (calendar & calls excluded by parameters).",
        }
        return out

    if _is_cdp_available(cdp_url):
        cdp_raw = _read_meetings_cdp(include_calls=include_calls, include_calendar=include_calendar, cdp_url=cdp_url)
        out = _normalize_meetings_payload(cdp_raw, extra_meetings=rest_meetings)
        out["freshness"] = {
            "source": "official_rest+cdp_store",
            "verification_level": "browser_store_decrypted",
            "verification_status": "VERIFIED",
            "chrome_cdp_required": False,
            "rest_meetings_checked": True,
            "headless_fallback_used": False,
            "note": "Merged official /v1/meetings with live open CDP store slices.",
        }
        return out

    native_cal_events: list[dict[str, Any]] = []
    cal_fetched_native = False
    if include_calendar and _OAUTH_MANAGER.is_webex_native():
        try:
            native_cal_events = _REST_CLIENT.list_calendar_events_native()
            cal_fetched_native = True
        except Exception:
            cal_fetched_native = False

    if cal_fetched_native and not include_calls:
        out = _normalize_meetings_payload({"calendar_events": native_cal_events}, extra_meetings=rest_meetings)
        out["freshness"] = {
            "source": "official_rest+native_calendar",
            "verification_level": "rest_kms_decrypted",
            "verification_status": "VERIFIED",
            "chrome_cdp_required": False,
            "rest_meetings_checked": True,
            "headless_fallback_used": False,
            "note": "Official /v1/meetings merged with native Webex REST Calendar (Chrome-free).",
        }
        return out

    try:
        headless_raw = check_meetings_headless(
            include_calls=include_calls,
            include_calendar=bool(include_calendar and not cal_fetched_native),
        )
        if cal_fetched_native:
            headless_raw["calendar_events"] = native_cal_events
        out = _normalize_meetings_payload(headless_raw, extra_meetings=rest_meetings)
        out["freshness"] = {
            "source": "official_rest+native_calendar+headless_calls" if cal_fetched_native else "official_rest+headless_webex_runtime",
            "verification_level": "headless_browser_decrypted",
            "verification_status": "VERIFIED",
            "chrome_cdp_required": False,
            "rest_meetings_checked": True,
            "headless_fallback_used": True,
            "note": "Official /v1/meetings merged with automated Webex calendar/calls runtime.",
        }
        return out
    except Exception as exc:
        out = _normalize_meetings_payload(
            {"calendar_events": native_cal_events} if cal_fetched_native else {},
            extra_meetings=rest_meetings,
        )
        out["freshness"] = {
            "source": "official_rest+native_calendar_calls_blocked" if cal_fetched_native else "official_rest_only_calendar_calls_blocked",
            "verification_level": "rest_kms_decrypted" if cal_fetched_native else "rest_meetings_only",
            "verification_status": "PARTIAL",
            "chrome_cdp_required": False,
            "rest_meetings_checked": True,
            "headless_fallback_used": False,
            "headless_error": str(exc),
            "note": (
                "Official /v1/meetings + native calendar succeeded, while call history headless fallback could not complete."
                if cal_fetched_native
                else "Official /v1/meetings succeeded, while Webex E2EE calendar/call history headless fallback could not complete."
            ),
        }
        return out


def _fetch_convo_metadata_pages(
    convo: dict[str, Any],
    *,
    per_page: int,
    max_pages: int,
    since_iso: str,
    until_iso: str,
    include_reactions: bool,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Fetch paginated live server activity metadata via conv.request(..., disableTransform=true)."""
    js = _compose_js(
        f"""
        const conv = window.webex.internal.conversation;
        const convoId = {json.dumps(convo['id'])};
        const convoUrl = {json.dumps(convo['url'])};
        const perPage = {per_page};
        const maxPages = {max_pages};
        const sinceIso = {json.dumps(since_iso)};
        const untilIso = {json.dumps(until_iso)};
        const includeReactions = {json.dumps(bool(include_reactions))};

        const seen = new Map();
        let maxDate = untilIso || undefined;
        let pagesFetched = 0;
        let blocked = false;
        let errMsg = null;
        let liveNewestUtc = null;

        for (let p = 0; p < maxPages; p++) {{
            const fetched = await _fetchMetadataPage(conv, convoUrl, perPage, maxDate);
            if (!fetched.ok) {{
                blocked = true;
                errMsg = fetched.error;
                break;
            }}
            const items = fetched.items;
            pagesFetched += 1;
            if (!items.length) break;

            let added = 0;
            let earliest = items[0].published;
            for (const a of items) {{
                if (a.published && (!liveNewestUtc || a.published > liveNewestUtc)) liveNewestUtc = a.published;
                if (a.published && (!earliest || a.published < earliest)) earliest = a.published;
                if (!seen.has(a.id)) {{
                    seen.set(a.id, a);
                    added += 1;
                }}
            }}
            if (!earliest) break;
            if (sinceIso && earliest <= sinceIso) break;
            if (added === 0 || items.length < perPage) break;
            if (maxDate && earliest >= maxDate) break;
            maxDate = earliest;
        }}

        let all = [...seen.values()];
        if (!includeReactions) {{
            all = all.filter(a => a.object?.objectType !== 'reaction2Summary');
        }}
        if (sinceIso) {{
            all = all.filter(a => (a.published || '') >= sinceIso);
        }}
        if (untilIso) {{
            all = all.filter(a => (a.published || '') <= untilIso);
        }}
        all.sort((a, b) => (a.published || '').localeCompare(b.published || ''));

        const shaped = all.map(a => _shapeActivity(a, null, true));
        const undecryptedCount = shaped.filter(m => m.ciphertextUndecrypted).length;
        const storeCachedCount = (window.store?.getState?.()?.activities?.displayableActivityIdsByConvoId?.[convoId] || []).length;
        return {{
            pagesFetched,
            blocked,
            error: errMsg,
            mercuryConnected: Boolean(window.webex?.internal?.mercury?.connected),
            undecryptedCount,
            storeCachedCount,
            liveNewestUtc,
            items: shaped
        }};
        """,
        include_shape=True,
        include_fetch_meta=True,
    )
    return _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=25)


def _decrypt_convo_pages_cdp(
    convo: dict[str, Any],
    *,
    per_page: int,
    max_pages: int,
    since_iso: str,
    until_iso: str,
    include_reactions: bool,
    decrypt_timeout: float,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Run conv.listActivities under a Python-enforced CDP timeout (immune to tab timer throttling)."""
    js = _compose_js(
        f"""
        const conv = window.webex.internal.conversation;
        const convoId = {json.dumps(convo['id'])};
        const convoUrl = {json.dumps(convo['url'])};
        const perPage = {per_page};
        const maxPages = {max_pages};
        const sinceIso = {json.dumps(since_iso)};
        const untilIso = {json.dumps(until_iso)};
        const includeReactions = {json.dumps(bool(include_reactions))};

        const seen = new Map();
        let maxDate = untilIso || undefined;
        let pagesFetched = 0;
        let liveNewestUtc = null;

        for (let p = 0; p < maxPages; p++) {{
            const opts = {{conversationId: convoId, conversationUrl: convoUrl, limit: perPage}};
            if (maxDate) opts.maxDate = maxDate;
            const res = await conv.listActivities(opts);
            const items = Array.isArray(res) ? res : (res?.items || []);
            pagesFetched += 1;
            if (!items.length) break;

            let added = 0;
            let earliest = items[0].published;
            for (const a of items) {{
                if (a.published && (!liveNewestUtc || a.published > liveNewestUtc)) liveNewestUtc = a.published;
                if (a.published && (!earliest || a.published < earliest)) earliest = a.published;
                if (!seen.has(a.id)) {{
                    seen.set(a.id, a);
                    added += 1;
                }}
            }}
            if (!earliest) break;
            if (sinceIso && earliest <= sinceIso) break;
            if (added === 0 || items.length < perPage) break;
            if (maxDate && earliest >= maxDate) break;
            maxDate = earliest;
        }}

        let all = [...seen.values()];
        if (!includeReactions) {{
            all = all.filter(a => a.object?.objectType !== 'reaction2Summary');
        }}
        if (sinceIso) {{
            all = all.filter(a => (a.published || '') >= sinceIso);
        }}
        if (untilIso) {{
            all = all.filter(a => (a.published || '') <= untilIso);
        }}
        all.sort((a, b) => (a.published || '').localeCompare(b.published || ''));

        const shaped = all.map(a => _shapeActivity(a));
        const undecryptedCount = shaped.filter(m => m.ciphertextUndecrypted).length;
        const storeCachedCount = (window.store?.getState?.()?.activities?.displayableActivityIdsByConvoId?.[convoId] || []).length;
        return {{
            pagesFetched,
            mercuryConnected: Boolean(window.webex?.internal?.mercury?.connected),
            undecryptedCount,
            storeCachedCount,
            liveNewestUtc,
            items: shaped
        }};
        """,
        include_shape=True,
    )
    return _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=decrypt_timeout)


def _fetch_convo_activities_resilient(
    convo: dict[str, Any],
    *,
    per_page: int,
    max_pages: int,
    since_iso: str,
    until_iso: str,
    include_reactions: bool,
    cdp_url: str = DEFAULT_CDP_URL,
    decrypt_timeout_disconnected: float = 4.0,
    decrypt_timeout_connected: float = 10.0,
) -> dict[str, Any]:
    """Fetch conversation activities using fast metadata check first, then Python-timed SDK decrypt."""
    meta = _fetch_convo_metadata_pages(
        convo,
        per_page=per_page,
        max_pages=max_pages,
        since_iso=since_iso,
        until_iso=until_iso,
        include_reactions=include_reactions,
        cdp_url=cdp_url,
    )
    mercury_connected = bool(meta.get("mercuryConnected"))
    live_newest_utc = meta.get("liveNewestUtc")
    store_cached_count = int(meta.get("storeCachedCount") or 0)
    pages_fetched = int(meta.get("pagesFetched") or 0)

    if meta.get("blocked"):
        return {
            "pagesFetched": pages_fetched,
            "items": [],
            "freshness": {
                "source": "error",
                "verification_level": "none",
                "verification_status": "BLOCKED",
                "mercury_connected": mercury_connected,
                "kms_error": meta.get("error"),
                "undecrypted_count": 0,
                "store_cached_count": store_cached_count,
                "live_newest_utc": live_newest_utc,
            },
        }

    meta_items = meta.get("items", [])
    undecrypted_meta = int(meta.get("undecryptedCount") or sum(1 for m in meta_items if m.get("ciphertextUndecrypted")))
    if not meta_items:
        return {
            "pagesFetched": pages_fetched,
            "items": [],
            "freshness": {
                "source": "live_sdk_metadata_only",
                "verification_level": "activity_metadata_only",
                "verification_status": "ACTIVITY_METADATA_ONLY",
                "has_activities_in_range": False,
                "mercury_connected": mercury_connected,
                "kms_error": None,
                "undecrypted_count": 0,
                "store_cached_count": store_cached_count,
                "live_newest_utc": live_newest_utc,
            },
        }

    per_t = decrypt_timeout_connected if mercury_connected else decrypt_timeout_disconnected
    phase_b_pages = max(1, min(pages_fetched or 1, max_pages))
    phase_b_timeout = max(per_t, min(20.0, per_t * phase_b_pages))
    try:
        dec = _decrypt_convo_pages_cdp(
            convo,
            per_page=per_page,
            max_pages=phase_b_pages,
            since_iso=since_iso,
            until_iso=until_iso,
            include_reactions=include_reactions,
            decrypt_timeout=phase_b_timeout,
            cdp_url=cdp_url,
        )
        dec_items = dec.get("items", [])
        dec_undecrypted = int(dec.get("undecryptedCount") or sum(1 for m in dec_items if m.get("ciphertextUndecrypted")))
        is_fully_decrypted = dec_undecrypted == 0
        return {
            "pagesFetched": int(dec.get("pagesFetched") or phase_b_pages),
            "items": dec_items,
            "freshness": {
                "source": "live_sdk_decrypted" if is_fully_decrypted else "live_sdk_metadata_only",
                "verification_level": "activity_decrypted" if is_fully_decrypted else "activity_metadata_only",
                "verification_status": "VERIFIED" if is_fully_decrypted else "PARTIAL",
                "has_activities_in_range": len(dec_items) > 0,
                "mercury_connected": bool(dec.get("mercuryConnected", mercury_connected)),
                "kms_error": None if is_fully_decrypted else f"{dec_undecrypted} undecrypted item(s)",
                "undecrypted_count": dec_undecrypted,
                "store_cached_count": int(dec.get("storeCachedCount") or store_cached_count),
                "live_newest_utc": dec.get("liveNewestUtc") or live_newest_utc,
            },
        }
    except (TimeoutError, websocket.WebSocketException, RuntimeError) as exc:
        return {
            "pagesFetched": pages_fetched,
            "items": meta_items,
            "freshness": {
                "source": "live_sdk_metadata_only",
                "verification_level": "activity_metadata_only",
                "verification_status": "PARTIAL",
                "has_activities_in_range": True,
                "mercury_connected": mercury_connected,
                "kms_error": f"SDK_DECRYPT_FALLBACK ({phase_b_timeout:g}s limit): {exc}",
                "undecrypted_count": max(1, undecrypted_meta),
                "store_cached_count": store_cached_count,
                "live_newest_utc": live_newest_utc,
            },
        }


@mcp.tool()
def webex_recent_updates(
    since_date_vn: str = "",
    room_filter: str = "",
    max_rooms: int = 15,
    limit_per_room: int = 20,
    include_reactions: bool = False,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Scan all rooms/DMs active since since_date_vn (official REST first, CDP fallback)."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.recent_updates(
            since_date_vn=since_date_vn,
            room_filter=room_filter,
            max_rooms=max_rooms,
            limit_per_room=limit_per_room,
            include_reactions=include_reactions,
        )

    if not (since_date_vn or "").strip():
        since_date_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    since_dt = _parse_vn_date_bound(since_date_vn, end_of_day=False)
    since_ms = int(since_dt.timestamp() * 1000) if since_dt else 0
    since_iso = since_dt.isoformat().replace("+00:00", "Z") if since_dt else ""

    rooms_cap = max(1, min(int(max_rooms), 30))
    per_room = max(1, min(int(limit_per_room), 50))
    rfilter = (room_filter or "").strip().lower()

    js = _compose_js(
        f"""
        const conv = window.webex.internal.conversation;
        const sinceMs = {since_ms};
        const sinceIso = {json.dumps(since_iso)};
        const rfilter = {json.dumps(rfilter)};
        const roomsCap = {rooms_cap};
        const perRoom = {per_room};
        const includeReactions = {json.dumps(bool(include_reactions))};

        // Always try live SDK space list first so stale Redux cache does not hide new messages.
        const loaded = await _loadMergedConversations(true, 150);
        let pool = loaded.items;
        if (rfilter) {{
            pool = pool.filter(c => (c.displayName || '').toLowerCase().includes(rfilter));
        }}
        pool.sort((a, b) => (b.lastReadableActivityDate || 0) - (a.lastReadableActivityDate || 0));

        const activeCandidates = pool.filter(c => (c.lastReadableActivityDate || 0) >= sinceMs);
        const candidates = activeCandidates.slice(0, roomsCap);
        const skippedOlderCount = pool.length - activeCandidates.length;
        const truncatedCandidates = activeCandidates.slice(roomsCap).map(c => c.displayName || c.id);

        const rawResults = await Promise.all(candidates.map(async (c) => {{
            const fetched = await _fetchMetadataPage(conv, c.url, perRoom, null);
            let items = fetched.items;
            if (!includeReactions) {{
                items = items.filter(a => a.object?.objectType !== 'reaction2Summary');
            }}
            if (sinceIso) {{
                items = items.filter(a => (a.published || '') >= sinceIso);
            }}
            items.sort((a, b) => (a.published || '').localeCompare(b.published || ''));
            const shaped = items.map(a => _shapeActivity(a, null, true));
            return {{
                id: c.id,
                url: c.url,
                displayName: c.displayName || '',
                isOneOnOne: Boolean(c.isOneOnOne),
                lastReadableActivityDate: c.lastReadableActivityDate || 0,
                ok: fetched.ok,
                error: fetched.error,
                items: shaped
            }};
        }}));

        const activityMetadataEmptyRooms = rawResults
            .filter(r => r.ok && r.items.length === 0)
            .map(r => r.displayName || r.id);
        const blockedRooms = rawResults
            .filter(r => !r.ok)
            .map(r => ({{displayName: r.displayName || r.id, error: r.error}}));
        const activeMatched = rawResults.filter(r => !r.ok || r.items.length > 0);
        return {{
            space_list_source: loaded.listSource,
            space_list_refresh_error: loaded.refreshError,
            mercury_connected: Boolean(window.webex?.internal?.mercury?.connected),
            total_known_spaces: pool.length,
            candidates_checked: candidates.length,
            skipped_older_rooms_count: skippedOlderCount,
            truncated_candidates: truncatedCandidates,
            activity_metadata_empty_rooms: activityMetadataEmptyRooms,
            blocked_rooms: blockedRooms,
            rooms: activeMatched
        }};
        """,
        include_shape=True,
        include_merge=True,
        include_fetch_meta=True,
    )
    raw = _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=25)
    mercury_connected = bool(raw.get("mercury_connected"))
    decrypt_timeout = 10.0 if mercury_connected else 4.0

    verified_rooms: list[str] = []
    activity_metadata_only_rooms = list(
        raw.get("activity_metadata_empty_rooms", raw.get("verified_empty_rooms", []))
    )
    partial_rooms: list[dict[str, Any]] = []
    blocked_rooms = list(raw.get("blocked_rooms", []))
    formatted_rooms = []

    for r in raw.get("rooms", []):
        name = r.get("displayName") or r.get("id")
        if not r.get("ok", True):
            formatted_rooms.append(
                {
                    "id": r["id"],
                    "displayName": r["displayName"],
                    "isOneOnOne": r["isOneOnOne"],
                    "lastReadableVN": _ms_to_vn(r.get("lastReadableActivityDate")),
                    "source": "error",
                    "verification_level": "none",
                    "verification_status": "BLOCKED",
                    "count": 0,
                    "messages": [],
                }
            )
            continue

        items = r.get("items", [])
        source = "live_sdk_metadata_only"
        verification_level = "activity_metadata_only"
        status = "PARTIAL"

        if r.get("url"):
            try:
                dec = _decrypt_convo_pages_cdp(
                    {"id": r["id"], "url": r["url"]},
                    per_page=per_room,
                    max_pages=1,
                    since_iso=since_iso,
                    until_iso="",
                    include_reactions=include_reactions,
                    decrypt_timeout=decrypt_timeout,
                    cdp_url=cdp_url,
                )
                items = dec.get("items", items)
                dec_undec = int(dec.get("undecryptedCount") or sum(1 for m in items if m.get("ciphertextUndecrypted")))
                if dec_undec > 0:
                    source = "live_sdk_metadata_only"
                    verification_level = "activity_metadata_only"
                    status = "PARTIAL"
                    partial_rooms.append({"displayName": name, "kmsError": f"{dec_undec} undecrypted item(s)"})
                else:
                    source = "live_sdk_decrypted"
                    verification_level = "activity_decrypted"
                    status = "VERIFIED"
                    verified_rooms.append(name)
            except (TimeoutError, websocket.WebSocketException, RuntimeError) as exc:
                status = "PARTIAL"
                partial_rooms.append({"displayName": name, "kmsError": f"SDK_DECRYPT_FALLBACK ({decrypt_timeout:g}s limit): {exc}"})
        else:
            partial_rooms.append({"displayName": name, "kmsError": "Missing conversation URL for SDK decryption"})

        formatted_rooms.append(
            {
                "id": r["id"],
                "displayName": r["displayName"],
                "isOneOnOne": r["isOneOnOne"],
                "lastReadableVN": _ms_to_vn(r.get("lastReadableActivityDate")),
                "source": source,
                "verification_level": verification_level,
                "verification_status": status,
                "count": len(items),
                "messages": [_format_activity(a) for a in items],
            }
        )

    skipped_older_count = raw.get("skipped_older_rooms_count")
    return {
        "since_date_vn": since_date_vn,
        "rooms_matched": len(formatted_rooms),
        "freshness": {
            "space_list_source": raw.get("space_list_source"),
            "space_list_refresh_error": raw.get("space_list_refresh_error"),
            "mercury_connected": mercury_connected,
            "total_known_spaces": raw.get("total_known_spaces"),
            "candidates_checked": raw.get("candidates_checked"),
            "skipped_older_rooms_count": skipped_older_count,
            "skipped_older_rooms_verification_status": "CONVERSATION_METADATA_ONLY",
            "conversation_metadata_only_rooms_count": skipped_older_count,
            "truncated_candidates": raw.get("truncated_candidates"),
            "verified_rooms": verified_rooms,
            "activity_metadata_only_rooms": activity_metadata_only_rooms,
            "partial_rooms": partial_rooms,
            "blocked_rooms": blocked_rooms,
        },
        "rooms": formatted_rooms,
    }


@mcp.tool()
def webex_search_messages(
    query: str,
    room_name: str = "",
    conversation_id: str = "",
    max_rooms: int = 8,
    limit_per_room: int = 40,
    max_pages: int = 3,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Search plaintext messages (and attachment filenames) by keyword in one room or across recent rooms."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.search_messages(
            query=query,
            room_name=room_name,
            conversation_id=conversation_id,
            max_rooms=max_rooms,
            limit_per_room=limit_per_room,
            max_pages=max_pages,
        )

    q = (query or "").strip().lower()
    if not q:
        raise ValueError("Search query must not be empty.")

    rooms_cap = max(1, min(int(max_rooms), 20))
    per_room = max(1, min(int(limit_per_room), 80))
    pages_cap = max(1, min(int(max_pages), 10))

    if (conversation_id or "").strip() or (room_name or "").strip():
        targets = [
            _resolve_conversation(
                conversation_id=conversation_id, room_name=room_name, cdp_url=cdp_url
            )
        ]
        per_target_pages = pages_cap
    else:
        targets_js = _compose_js(
            f"""
            const loaded = await _loadMergedConversations(true, 150);
            loaded.items.sort((a, b) => (b.lastReadableActivityDate || 0) - (a.lastReadableActivityDate || 0));
            return loaded.items.slice(0, {rooms_cap});
            """,
            include_merge=True,
        )
        targets = _cdp_eval(targets_js, cdp_url=cdp_url, await_promise=True, timeout=20)
        per_target_pages = 1

    hits: list[dict[str, Any]] = []
    verified_rooms: list[str] = []
    activity_metadata_only_rooms: list[str] = []
    partial_rooms: list[str] = []
    blocked_rooms: list[str] = []

    for c in targets:
        cname = c.get("displayName") or c.get("id") or ""
        res = _fetch_convo_activities_resilient(
            c,
            per_page=per_room,
            max_pages=per_target_pages,
            since_iso="",
            until_iso="",
            include_reactions=False,
            cdp_url=cdp_url,
            decrypt_timeout_disconnected=3.5,
            decrypt_timeout_connected=8.0,
        )
        vstatus = res["freshness"]["verification_status"]
        if vstatus == "BLOCKED":
            blocked_rooms.append(cname)
        elif vstatus == "PARTIAL":
            partial_rooms.append(cname)
        elif vstatus == "ACTIVITY_METADATA_ONLY":
            activity_metadata_only_rooms.append(cname)
        elif vstatus == "VERIFIED":
            verified_rooms.append(cname)

        for a in res["items"]:
            text = (a.get("text") or "").lower()
            file_str = " ".join((f.get("displayName") or "") for f in (a.get("files") or [])).lower()
            actor = (a.get("actor") or "").lower()
            if q in text or q in file_str or q in actor:
                hits.append({"room_id": c["id"], "room_name": c.get("displayName") or "", "activity": a})

    hits.sort(key=lambda h: h["activity"].get("published") or "", reverse=True)
    return {
        "query": query,
        "count": len(hits),
        "freshness": {
            "verified_rooms": verified_rooms,
            "activity_metadata_only_rooms": activity_metadata_only_rooms,
            "partial_rooms": partial_rooms,
            "blocked_rooms": blocked_rooms,
        },
        "hits": [
            {
                "room_id": h["room_id"],
                "room_name": h["room_name"],
                **_format_activity(h["activity"]),
            }
            for h in hits
        ],
    }


@mcp.tool()
def webex_get_messages(
    room_name: str = "",
    conversation_id: str = "",
    limit: int = 30,
    max_pages: int = 5,
    since_date_vn: str = "",
    until_date_vn: str = "",
    include_reactions: bool = False,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Read messages & attachment metadata from a Webex space or DM with freshness reporting."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.get_messages(
            room_name=room_name,
            conversation_id=conversation_id,
            limit=limit,
            max_pages=max_pages,
            since_date_vn=since_date_vn,
            until_date_vn=until_date_vn,
            include_reactions=include_reactions,
        )

    convo = _resolve_conversation(conversation_id=conversation_id, room_name=room_name, cdp_url=cdp_url)
    per_page = max(1, min(int(limit), 100))
    pages_cap = max(1, min(int(max_pages), 20))
    since_dt = _parse_vn_date_bound(since_date_vn, end_of_day=False)
    until_dt = _parse_vn_date_bound(until_date_vn, end_of_day=True)
    since_iso = since_dt.isoformat().replace("+00:00", "Z") if since_dt else ""
    until_iso = until_dt.isoformat().replace("+00:00", "Z") if until_dt else ""

    raw = _fetch_convo_activities_resilient(
        convo,
        per_page=per_page,
        max_pages=pages_cap,
        since_iso=since_iso,
        until_iso=until_iso,
        include_reactions=bool(include_reactions),
        cdp_url=cdp_url,
    )
    formatted = [_format_activity(a) for a in raw.get("items", [])]
    freshness = dict(raw.get("freshness", {}))
    if freshness.get("live_newest_utc"):
        freshness["live_newest_vn"] = _utc_iso_to_vn(freshness["live_newest_utc"])
    return {
        "conversation": {
            "id": convo["id"],
            "displayName": convo["displayName"],
            "isOneOnOne": convo["isOneOnOne"],
            "url": convo["url"],
        },
        "pages_fetched": raw.get("pagesFetched", 0),
        "count": len(formatted),
        "freshness": freshness,
        "messages": formatted,
    }


@mcp.tool()
def webex_get_thread(
    parent_id: str,
    room_name: str = "",
    conversation_id: str = "",
    include_reactions: bool = False,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Fetch thread replies for parent_id, verifying parent existence before concluding VERIFIED_EMPTY_THREAD."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.get_thread(
            parent_id=parent_id,
            room_name=room_name,
            conversation_id=conversation_id,
            include_reactions=include_reactions,
        )

    convo = _resolve_conversation(conversation_id=conversation_id, room_name=room_name, cdp_url=cdp_url)
    js = _compose_js(
        f"""
        const conv = window.webex.internal.conversation;
        const convoId = {json.dumps(convo['id'])};
        const convoUrl = {json.dumps(convo['url'])};
        const baseApi = convoUrl.split('/conversations/')[0];
        const requestedId = {json.dumps(parent_id.strip())};
        const includeReactions = {json.dumps(bool(include_reactions))};

        let recentMetaItems = null;
        const lookupActivityInConvo = async (actId) => {{
            if (!actId) return {{found: false, act: null, error: 'Empty activity ID'}};
            const fromStore = window.store?.getState?.()?.activities?.fullActivities?.[actId] || null;
            if (fromStore && (!fromStore.target?.id || fromStore.target.id === convoId)) {{
                return {{found: true, act: fromStore, error: null}};
            }}
            try {{
                const r = await conv.request({{
                    url: baseApi + '/activities/' + encodeURIComponent(actId),
                    disableTransform: true
                }});
                const body = r?.body || null;
                if (body && body.id === actId) {{
                    if (body.target?.id && body.target.id !== convoId) {{
                        return {{found: false, act: null, error: 'Activity belongs to a different conversation: ' + body.target.id}};
                    }}
                    return {{found: true, act: body, error: null}};
                }}
            }} catch (lookupErr) {{
                const code = lookupErr?.statusCode;
                if (code === 400 || code === 404) {{
                    return {{found: false, act: null, error: String(lookupErr)}};
                }}
                if (!recentMetaItems) {{
                    const recentMeta = await _fetchMetadataPage(conv, convoUrl, 50, null);
                    recentMetaItems = recentMeta.ok ? recentMeta.items : [];
                }}
                const foundRecent = recentMetaItems.find(a => a.id === actId) || null;
                if (foundRecent) {{
                    return {{found: true, act: foundRecent, error: null}};
                }}
                return {{found: false, act: null, error: String(lookupErr)}};
            }}
            return {{found: false, act: null, error: 'Activity not found'}};
        }};

        // 1. Verify requestedId exists in this conversation and resolve child reply -> root parent_id.
        const reqLookup = await lookupActivityInConvo(requestedId);
        if (!reqLookup.found) {{
            return {{
                resolved_parent_id: requestedId,
                parent_verified: false,
                verification_level: 'none',
                verification_status: 'NOT_FOUND_OR_INVALID_PARENT_ID',
                note: 'Parent activity ID was not found in this conversation.',
                error: reqLookup.error,
                items: []
            }};
        }}

        const knownAct = reqLookup.act;
        const resolvedParentId = knownAct?.parent?.id || requestedId;
        let parentVerified = true;
        let rootError = null;
        if (resolvedParentId !== requestedId) {{
            const rootLookup = await lookupActivityInConvo(resolvedParentId);
            parentVerified = rootLookup.found;
            rootError = rootLookup.error;
            if (!parentVerified) {{
                return {{
                    resolved_parent_id: resolvedParentId,
                    parent_verified: false,
                    verification_level: 'none',
                    verification_status: 'NOT_FOUND_OR_INVALID_PARENT_ID',
                    note: 'Resolved root parent activity ID was not found in this conversation.',
                    error: rootError,
                    items: []
                }};
            }}
        }}

        try {{
            const res = await conv.listChildActivitiesByParentId(convoUrl, resolvedParentId, 'reply');
            let items = res?.body?.items || res?.items || (Array.isArray(res) ? res : []);
            if (!includeReactions) {{
                items = items.filter(a => a.object?.objectType !== 'reaction2Summary');
            }}
            items.sort((a, b) => (a.published || '').localeCompare(b.published || ''));
            const shaped = items.map(a => _shapeActivity(a, resolvedParentId, false));
            if (shaped.length === 0) {{
                return {{
                    resolved_parent_id: resolvedParentId,
                    parent_verified: true,
                    verification_level: 'activity_metadata_only',
                    verification_status: 'VERIFIED_EMPTY_THREAD',
                    note: resolvedParentId !== requestedId
                        ? 'Resolved child reply ID to verified root parent_id; 0 replies returned.'
                        : 'Parent activity verified in conversation with 0 thread replies.',
                    items: []
                }};
            }}
            const undecryptedCount = shaped.filter(m => m.ciphertextUndecrypted).length;
            return {{
                resolved_parent_id: resolvedParentId,
                parent_verified: true,
                verification_level: undecryptedCount > 0 ? 'activity_metadata_only' : 'activity_decrypted',
                verification_status: undecryptedCount > 0 ? 'PARTIAL' : 'VERIFIED',
                note: resolvedParentId !== requestedId ? 'Resolved child reply ID to root parent_id' : null,
                items: shaped
            }};
        }} catch (e) {{
            const errStr = String(e) + ' ' + JSON.stringify(e?.body || '');
            const is14000015 = e?.statusCode === 404 || errStr.includes('14000015') || errStr.includes('Parent activity ID not found or invalid');
            if (is14000015) {{
                const replyIds = window.store?.getState?.()?.activities?.replyIdsByParentId?.[resolvedParentId] || [];
                if (parentVerified) {{
                    return {{
                        resolved_parent_id: resolvedParentId,
                        parent_verified: true,
                        verification_level: 'activity_metadata_only',
                        verification_status: 'VERIFIED_EMPTY_THREAD',
                        note: 'Activity verified as a root message in this conversation with 0 thread replies (Webex 404 / errorCode 14000015).',
                        items: []
                    }};
                }}
                return {{
                    resolved_parent_id: resolvedParentId,
                    parent_verified: false,
                    verification_level: 'none',
                    verification_status: 'NOT_FOUND_OR_INVALID_PARENT_ID',
                    note: 'Webex returned 404 / errorCode 14000015 and parent activity could not be verified.',
                    error: String(e),
                    cached_reply_count: replyIds.length,
                    items: []
                }};
            }}
            throw e;
        }}
        """,
        include_shape=True,
        include_fetch_meta=True,
    )
    res = _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=20)
    items = res.get("items", [])
    out = {
        "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
        "parent_id": parent_id,
        "resolved_parent_id": res.get("resolved_parent_id", parent_id),
        "parent_verified": bool(res.get("parent_verified", False)),
        "verification_level": res.get("verification_level", "none"),
        "verification_status": res.get("verification_status", "NOT_FOUND_OR_INVALID_PARENT_ID"),
        "count": len(items),
        "replies": [_format_activity(a) for a in items],
    }
    if res.get("note"):
        out["note"] = res["note"]
    if res.get("error"):
        out["error"] = res["error"]
    return out


@mcp.tool()
def webex_download_attachment(
    activity_id: str,
    room_name: str = "",
    conversation_id: str = "",
    file_index: int = 0,
    output_dir: str = "",
    max_pages: int = 8,
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Download a Webex attachment to local disk (official REST first, CDP E2EE fallback)."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.download_attachment(
            activity_id=activity_id,
            room_name=room_name,
            conversation_id=conversation_id,
            file_index=file_index,
            output_dir=output_dir,
            default_download_dir=DEFAULT_DOWNLOAD_DIR,
        )

    convo = _resolve_conversation(conversation_id=conversation_id, room_name=room_name, cdp_url=cdp_url)
    target_dir = Path(output_dir).expanduser() if output_dir.strip() else DEFAULT_DOWNLOAD_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    pages_cap = max(1, min(int(max_pages), 20))

    js = f"""(async () => {{
        const conv = window.webex.internal.conversation;
        const convoId = {json.dumps(convo['id'])};
        const convoUrl = {json.dumps(convo['url'])};
        const targetActId = {json.dumps(activity_id.strip())};
        const fileIndex = {int(file_index)};
        const maxPages = {pages_cap};

        let act = window.store?.getState?.()?.activities?.fullActivities?.[targetActId] || null;
        if (!act) {{
            let maxDate = undefined;
            for (let p = 0; p < maxPages; p++) {{
                const opts = {{conversationId: convoId, conversationUrl: convoUrl, limit: 50}};
                if (maxDate) opts.maxDate = maxDate;
                const res = await conv.listActivities(opts);
                const items = Array.isArray(res) ? res : (res?.items || []);
                if (!items.length) break;
                act = items.find(a => a.id === targetActId) || null;
                if (act) break;
                const earliest = items.reduce((min, a) => (!min || (a.published && a.published < min)) ? a.published : min, null);
                if (!earliest || (maxDate && earliest >= maxDate)) break;
                maxDate = earliest;
            }}
        }}
        if (!act) throw new Error('Activity not found: ' + targetActId);
        const files = act.object?.files?.items || [];
        if (fileIndex < 0 || fileIndex >= files.length) {{
            throw new Error('file_index out of range (' + fileIndex + '), total files: ' + files.length);
        }}
        const fItem = files[fileIndex];
        const downloaded = await conv.download(fItem);

        let bytes;
        if (downloaded instanceof Uint8Array) {{
            bytes = downloaded;
        }} else if (downloaded instanceof ArrayBuffer) {{
            bytes = new Uint8Array(downloaded);
        }} else if (downloaded instanceof Blob) {{
            bytes = new Uint8Array(await new Response(downloaded).arrayBuffer());
        }} else {{
            throw new Error('Unexpected download type: ' + (downloaded?.constructor?.name || typeof downloaded));
        }}

        let binary = '';
        const chunkSize = 0x8000;
        for (let i = 0; i < bytes.length; i += chunkSize) {{
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
        }}
        return {{
            displayName: fItem.displayName || downloaded.name || ('attachment_' + targetActId),
            mimeType: fItem.mimeType || downloaded.type || 'application/octet-stream',
            sizeBytes: bytes.length,
            b64: btoa(binary)
        }};
    }})()"""
    res = _cdp_eval(js, cdp_url=cdp_url, await_promise=True, timeout=60)
    raw_bytes = base64.b64decode(res["b64"])
    safe_name = _sanitize_filename(res["displayName"])
    dest_path = target_dir / f"{activity_id[:8]}_{safe_name}"
    dest_path.write_bytes(raw_bytes)
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    return {
        "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
        "activity_id": activity_id,
        "displayName": res["displayName"],
        "mimeType": res["mimeType"],
        "sizeBytes": len(raw_bytes),
        "sha256": sha256,
        "path": str(dest_path),
    }


@mcp.tool()
def webex_send_message(
    text: str,
    room_name: str = "",
    conversation_id: str = "",
    parent_id: str = "",
    cdp_url: str = DEFAULT_CDP_URL,
) -> dict[str, Any]:
    """Send a message or thread reply to a Webex space/DM (explicit user approval required)."""
    if _select_backend(cdp_url) == "rest":
        return _REST_CLIENT.send_message(
            text=text,
            room_name=room_name,
            conversation_id=conversation_id,
            parent_id=parent_id,
        )

    if not (text or "").strip():
        raise ValueError("Message text must not be empty.")
    convo = _resolve_conversation(conversation_id=conversation_id, room_name=room_name, cdp_url=cdp_url)
    parent = (parent_id or "").strip()

    js = f"""(async () => {{
        const conv = window.webex.internal.conversation;
        const convoRef = {{id: {json.dumps(convo['id'])}, url: {json.dumps(convo['url'])}}};
        const body = {{displayName: {json.dumps(text)}}};
        const parentId = {json.dumps(parent)};
        const opts = parentId ? {{parent: {{id: parentId, type: 'comment'}}}} : undefined;
        const posted = await conv.post(convoRef, body, opts);
        return {{
            id: posted?.id || null,
            published: posted?.published || null,
            verb: posted?.verb || null
        }};
    }})()"""
    posted = _cdp_eval(js, cdp_url=cdp_url, await_promise=True)
    return {
        "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
        "posted_id": posted.get("id"),
        "published_utc": posted.get("published"),
        "published_vn": _utc_iso_to_vn(posted.get("published")),
    }


def _coerce_cli_val(raw_val: str, default_val: Any) -> Any:
    if isinstance(default_val, bool):
        low = raw_val.strip().lower()
        if low in ("1", "true", "yes", "y", "on"):
            return True
        if low in ("0", "false", "no", "n", "off"):
            return False
        raise ValueError(f"Invalid boolean value: {raw_val!r}")
    if isinstance(default_val, int):
        return int(raw_val)
    return raw_val


def _run_cli(argv: list[str]) -> int:
    """Direct CLI tool runner for non-MCP harnesses (e.g. Codex, CLI agents)."""
    import inspect

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    tool_registry = {
        "webex_status": webex_status,
        "webex_list_spaces": webex_list_spaces,
        "webex_check_meetings": webex_check_meetings,
        "webex_recent_updates": webex_recent_updates,
        "webex_search_messages": webex_search_messages,
        "webex_get_messages": webex_get_messages,
        "webex_get_thread": webex_get_thread,
        "webex_download_attachment": webex_download_attachment,
        "webex_send_message": webex_send_message,
    }

    args = list(argv)
    if args[0] == "--call":
        args.pop(0)
    if not args or args[0] in ("-h", "--help", "help"):
        print(
            json.dumps(
                {
                    "usage": "python mcp/webex_web_mcp.py <tool_name> [--param value ... | --args '<json>']",
                    "available_tools": list(tool_registry.keys()),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    tool_name = args.pop(0).strip()
    fn = tool_registry.get(tool_name)
    if fn is None:
        sys.stderr.write(f"Unknown tool {tool_name!r}. Available: {', '.join(tool_registry)}\n")
        return 2

    sig = inspect.signature(fn)
    kwargs: dict[str, Any] = {}
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--args":
            if i + 1 >= len(args):
                sys.stderr.write("--args requires a JSON object string\n")
                return 2
            parsed = json.loads(args[i + 1])
            if not isinstance(parsed, dict):
                sys.stderr.write("--args must decode to a JSON object\n")
                return 2
            kwargs.update(parsed)
            i += 2
            continue
        if tok.startswith("--"):
            key_raw = tok[2:]
            if "=" in key_raw:
                k_part, v_part = key_raw.split("=", 1)
                norm_key = k_part.replace("-", "_")
                param = sig.parameters.get(norm_key)
                if param is None:
                    sys.stderr.write(f"Unknown parameter {k_part!r} for {tool_name}\n")
                    return 2
                default_val = None if param.default is inspect.Parameter.empty else param.default
                kwargs[norm_key] = _coerce_cli_val(v_part, default_val)
                i += 1
                continue
            norm_key = key_raw.replace("-", "_")
            param = sig.parameters.get(norm_key)
            if param is None:
                sys.stderr.write(f"Unknown parameter {key_raw!r} for {tool_name}\n")
                return 2
            default_val = None if param.default is inspect.Parameter.empty else param.default
            if isinstance(default_val, bool) and (i + 1 >= len(args) or args[i + 1].startswith("--")):
                kwargs[norm_key] = True
                i += 1
                continue
            if i + 1 >= len(args):
                sys.stderr.write(f"Missing value for {tok}\n")
                return 2
            kwargs[norm_key] = _coerce_cli_val(args[i + 1], default_val)
            i += 2
            continue
        if tok.startswith("{") and tok.endswith("}"):
            parsed = json.loads(tok)
            if not isinstance(parsed, dict):
                sys.stderr.write("Positional JSON argument must decode to an object\n")
                return 2
            kwargs.update(parsed)
            i += 1
            continue
        sys.stderr.write(f"Unexpected argument: {tok!r}\n")
        return 2

    result = fn(**kwargs)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        raise SystemExit(_run_cli(sys.argv[1:]))
    mcp.run(transport="stdio")
