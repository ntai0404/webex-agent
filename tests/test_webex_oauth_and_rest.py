"""Unit & contract tests for Chrome-independent OAuth2, REST API client, and hybrid MCP routing."""

from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "mcp") not in sys.path:
    sys.path.insert(0, str(ROOT / "mcp"))

import webex_web_mcp as mcp_mod  # noqa: E402
from tools.webex_oauth import WebexOAuthManager, update_env_access_token  # noqa: E402
from tools.webex_rest import (  # noqa: E402
    WebexRestClient,
    decode_hydra_id,
    encode_hydra_id,
    extract_cluster,
    extract_uuid,
    parse_content_disposition_filename,
)


class _DummyResponse:
    def __init__(self, status_code: int = 200, json_data=None, content: bytes = b"", headers=None, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.headers = headers or {}
        self.text = text

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self):
        return self._json

    def close(self) -> None:
        return None


def test_update_env_access_token_preserves_other_keys(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("name=user@example.com\nWEBEX_ACCESS_TOKEN=old_tok\npass=secret_val\n", encoding="utf-8")

    update_env_access_token("new_tok_123", env_path=env_file)
    updated = env_file.read_text(encoding="utf-8")
    assert "WEBEX_ACCESS_TOKEN=new_tok_123\n" in updated
    assert "name=user@example.com\n" in updated
    assert "pass=secret_val\n" in updated


def test_oauth_manager_refreshes_expiring_token_and_masks_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oauth_path = tmp_path / "webex_oauth.json"
    env_path = tmp_path / ".env"
    env_path.write_text("name=user@example.com\nWEBEX_ACCESS_TOKEN=stale_tok\npass=pw\n", encoding="utf-8")
    oauth_path.write_text(
        json.dumps(
            {
                "provider": "webex_official_integration",
                "token_url": "https://webexapis.com/v1/access_token",
                "client_id": "cid_1",
                "client_secret": "csec_1",
                "scope": "spark:messages_read spark:rooms_read",
                "access_token": "stale_tok",
                "refresh_token": "ref_1",
                "expires_at": int(time.time()) + 60,  # inside 300s refresh margin
                "refresh_token_expires_at": int(time.time()) + 86400,
            }
        ),
        encoding="utf-8",
    )

    calls = []

    def fake_post(url, data=None, timeout=20):
        calls.append((url, data))
        return _DummyResponse(
            200,
            {
                "access_token": "fresh_tok_xyz",
                "refresh_token": "ref_2",
                "expires_in": 1209600,
                "refresh_token_expires_in": 7776000,
            },
        )

    monkeypatch.setattr("tools.webex_oauth.requests.post", fake_post)
    mgr = WebexOAuthManager(oauth_path=oauth_path, env_path=env_path)
    tok = mgr.get_access_token()
    assert tok == "fresh_tok_xyz"
    assert len(calls) == 1
    assert calls[0][1]["grant_type"] == "refresh_token"
    assert calls[0][1]["refresh_token"] == "ref_1"

    saved = json.loads(oauth_path.read_text(encoding="utf-8"))
    assert saved["access_token"] == "fresh_tok_xyz"
    assert saved["refresh_token"] == "ref_2"
    assert "WEBEX_ACCESS_TOKEN=fresh_tok_xyz" in env_path.read_text(encoding="utf-8")
    assert "pass=pw" in env_path.read_text(encoding="utf-8")

    health = mgr.get_health()
    health_serialized = json.dumps(health)
    assert "fresh_tok_xyz" not in health_serialized
    assert "csec_1" not in health_serialized
    assert "ref_2" not in health_serialized
    assert health["configured"] is True
    assert health["has_refresh_token"] is True


def test_hydra_uuid_and_content_disposition_helpers():
    room_uuid = "e0f67fc0-4776-11f1-b5b7-876020b2897d"
    hid = encode_hydra_id("urn:TEAM:us-west-2_r", "ROOM", room_uuid)
    assert decode_hydra_id(hid) == f"ciscospark://urn:TEAM:us-west-2_r/ROOM/{room_uuid}"
    assert extract_uuid(hid) == room_uuid
    assert extract_cluster(hid) == "urn:TEAM:us-west-2_r"
    assert extract_uuid(room_uuid) == room_uuid

    cd = 'attachment; filename="TEST+TRANG+OCR_l%E1%BA%A7n+2+_20261117.docx"'
    assert parse_content_disposition_filename(cd) == "TEST TRANG OCR_lần 2 _20261117.docx"


def test_rest_client_401_auto_refresh_and_thread_verification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oauth_path = tmp_path / "webex_oauth.json"
    env_path = tmp_path / ".env"
    env_path.write_text("WEBEX_ACCESS_TOKEN=expired\n", encoding="utf-8")
    oauth_path.write_text(
        json.dumps(
            {
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "expired",
                "refresh_token": "ref",
                "expires_at": int(time.time()) + 3600,
            }
        ),
        encoding="utf-8",
    )

    room_uuid = "e0f67fc0-4776-11f1-b5b7-876020b2897d"
    room_hid = encode_hydra_id("urn:TEAM:us-west-2_r", "ROOM", room_uuid)
    root_uuid = "689fa0c0-e257-11f1-9c65-539664aed588"
    root_hid = encode_hydra_id("urn:TEAM:us-west-2_r", "MESSAGE", root_uuid)
    child_hid = encode_hydra_id("urn:TEAM:us-west-2_r", "MESSAGE", "910063b0-e257-11f1-9675-e547590e2dba")

    monkeypatch.setattr(
        "tools.webex_oauth.requests.post",
        lambda *a, **kw: _DummyResponse(200, {"access_token": "reloaded_tok", "refresh_token": "ref2", "expires_in": 3600}),
    )

    def fake_request(method, url, headers=None, params=None, json=None, timeout=20, stream=False):
        if headers.get("Authorization") == "Bearer expired":
            return _DummyResponse(401, {"message": "Expired"})
        if url.endswith("/rooms"):
            return _DummyResponse(
                200,
                {
                    "items": [
                        {
                            "id": room_hid,
                            "title": "Sourcecode-Knowlegebase-Agents-Phase2",
                            "type": "group",
                            "lastActivity": "2026-11-17T08:25:06.459Z",
                        }
                    ]
                },
            )
        if url.endswith("/memberships"):
            return _DummyResponse(
                200,
                {"items": [{"personId": "p1", "personEmail": "a@b.com", "personDisplayName": "Phuong"}]},
            )
        if url.endswith(f"/messages/{child_hid}"):
            return _DummyResponse(
                200,
                {
                    "id": child_hid,
                    "roomId": room_hid,
                    "parentId": root_hid,
                    "personId": "p1",
                    "personEmail": "a@b.com",
                    "text": "Reply body",
                    "created": "2026-11-17T07:30:00.000Z",
                },
            )
        if url.endswith(f"/messages/{root_hid}"):
            return _DummyResponse(
                200,
                {
                    "id": root_hid,
                    "roomId": room_hid,
                    "personId": "p1",
                    "personEmail": "a@b.com",
                    "text": "Root body",
                    "created": "2026-11-17T07:20:00.000Z",
                },
            )
        if url.endswith("/messages") and params:
            return _DummyResponse(
                200,
                {
                    "items": [
                        {
                            "id": child_hid,
                            "roomId": room_hid,
                            "parentId": root_hid,
                            "personId": "p1",
                            "personEmail": "a@b.com",
                            "text": "Reply body",
                            "created": "2026-11-17T07:30:00.000Z",
                        },
                        {
                            "id": root_hid,
                            "roomId": room_hid,
                            "personId": "p1",
                            "personEmail": "a@b.com",
                            "text": "Root body",
                            "created": "2026-11-17T07:20:00.000Z",
                        },
                    ]
                },
            )
        if "/messages/" in url:
            return _DummyResponse(404, {"message": "Not found"})
        if url.endswith("/contents/f1"):
            payload = b"hello-docx-bytes"
            return _DummyResponse(
                200,
                content=payload,
                headers={"Content-Disposition": 'attachment; filename="report.docx"', "Content-Type": "application/octet-stream"},
            )
        return _DummyResponse(404)

    monkeypatch.setattr("tools.webex_rest.requests.request", fake_request)
    client = WebexRestClient(oauth=WebexOAuthManager(oauth_path=oauth_path, env_path=env_path))

    # Child reply resolves to root parent_id & returns replies (even passing raw UUID for room_name/conversation_id)
    thr = client.get_thread(parent_id=child_hid, conversation_id=room_uuid)
    assert thr["parent_verified"] is True
    assert thr["resolved_parent_id"] == root_hid
    assert thr["verification_status"] == "VERIFIED"
    assert thr["count"] == 1
    assert thr["replies"][0]["text"] == "Reply body"
    assert thr["replies"][0]["actor_name"] == "Phuong"

    # Nonexistent zero UUID must NOT claim VERIFIED_EMPTY_THREAD
    bad_thr = client.get_thread(parent_id="00000000-0000-0000-0000-000000000000", conversation_id=room_uuid)
    assert bad_thr["parent_verified"] is False
    assert bad_thr["verification_status"] == "NOT_FOUND_OR_INVALID_PARENT_ID"


def test_mcp_check_meetings_hybrid_and_partial_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("WEBEX_MCP_BACKEND", raising=False)
    monkeypatch.setattr(mcp_mod, "_select_backend", lambda *a, **kw: "rest")
    monkeypatch.setattr(mcp_mod, "_is_cdp_available", lambda *a, **kw: False)
    monkeypatch.setattr(mcp_mod._OAUTH_MANAGER, "is_webex_native", lambda: False)
    monkeypatch.setattr(
        mcp_mod._REST_CLIENT,
        "list_scheduled_meetings",
        lambda: [
            {
                "id": "m-rest-1",
                "room_name": "REST Scheduled",
                "scheduled_start_utc": "2026-11-18T09:00:00Z",
                "scheduled_start_vn": "2026-11-18 16:00:00 +0700",
            }
        ],
    )
    monkeypatch.setattr(
        mcp_mod,
        "check_meetings_headless",
        lambda **kw: {
            "active_meeting_id": None,
            "meetings": [],
            "calendar_events": [
                {
                    "id": "cal-1",
                    "subject": "Sourcecode Sync",
                    "start_utc": "2026-11-18T09:00:00.000Z",
                    "duration_minutes": 30,
                }
            ],
            "recent_calls": [{"id": "call-1", "name": "Trung"}],
        },
    )
    ok = mcp_mod.webex_check_meetings(include_calls=True, include_calendar=True)
    assert ok["freshness"]["source"] == "official_rest+headless_webex_runtime"
    assert ok["freshness"]["verification_status"] == "VERIFIED"
    assert ok["freshness"]["chrome_cdp_required"] is False
    assert len(ok["meetings"]) == 1
    assert ok["calendar_events"][0]["start_vn"] == "2026-11-18 16:00:00 +0700"
    assert len(ok["recent_calls"]) == 1

    # If headless runtime fails, report honest PARTIAL without faking calendar events
    def fail_headless(**kw):
        raise RuntimeError("Headless runtime profile locked")

    monkeypatch.setattr(mcp_mod, "check_meetings_headless", fail_headless)
    partial = mcp_mod.webex_check_meetings(include_calls=True, include_calendar=True)
    assert partial["freshness"]["verification_status"] == "PARTIAL"
    assert "locked" in partial["freshness"]["headless_error"]
    assert partial["calendar_events"] == []
    assert len(partial["meetings"]) == 1


def test_download_attachment_rest_saves_file_and_sha256(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oauth_path = tmp_path / "webex_oauth.json"
    oauth_path.write_text(json.dumps({"access_token": "tok", "expires_at": int(time.time()) + 3600}), encoding="utf-8")
    room_hid = encode_hydra_id("us", "ROOM", "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    msg_hid = encode_hydra_id("us", "MESSAGE", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    payload = b"binary-png-content"

    def fake_request(method, url, headers=None, params=None, json=None, timeout=20, stream=False):
        if url.endswith("/rooms"):
            return _DummyResponse(200, {"items": [{"id": room_hid, "title": "Test Room", "type": "group"}]})
        if url.endswith(f"/messages/{msg_hid}"):
            return _DummyResponse(200, {"id": msg_hid, "roomId": room_hid, "files": ["https://webexapis.com/v1/contents/c1"]})
        if url.endswith("/contents/c1"):
            return _DummyResponse(
                200,
                content=payload,
                headers={"Content-Disposition": 'attachment; filename="shot.png"', "Content-Type": "image/png"},
            )
        return _DummyResponse(404)

    monkeypatch.setattr("tools.webex_rest.requests.request", fake_request)
    client = WebexRestClient(oauth=WebexOAuthManager(oauth_path=oauth_path, env_path=tmp_path / ".env"))
    out = client.download_attachment(activity_id=msg_hid, room_name="Test Room", output_dir=str(tmp_path / "dl"))
    saved = Path(out["path"])
    assert saved.exists()
    assert saved.read_bytes() == payload
    assert out["displayName"] == "shot.png"
    assert out["sha256"] == hashlib.sha256(payload).hexdigest()


def test_headless_run_without_event_loop_inside_asyncio():
    import asyncio
    from tools.webex_headless import _run_without_event_loop

    def probe_thread():
        try:
            asyncio.get_running_loop()
            return "HAS_LOOP"
        except RuntimeError:
            return "CLEAN_THREAD"

    async def inside_loop():
        return _run_without_event_loop(probe_thread)

    assert _run_without_event_loop(probe_thread) == "CLEAN_THREAD"
    assert asyncio.run(inside_loop()) == "CLEAN_THREAD"

