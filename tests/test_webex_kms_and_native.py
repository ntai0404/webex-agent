"""Unit tests for Webex KMS JWE/SCR crypto and Priority #1 webex_web_native transport & onboarding."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.webex_kms import (  # noqa: E402
    WebexKmsKeyStore,
    _b64u_decode,
    _b64u_encode,
    decrypt_jwe_compact,
    decrypt_scr_bytes,
    encrypt_jwe_compact,
    fetch_kms_keys_native,
    format_native_calendar_event,
)
from tools.webex_headless import fetch_kms_keys_headless  # noqa: E402
from tools.webex_oauth import WebexOAuthManager  # noqa: E402
from tools.webex_rest import WebexRestClient, encode_hydra_id  # noqa: E402
from tools import webex_onboarding as onb  # noqa: E402


def _make_sample_jwk(key_uri: str) -> dict[str, Any]:
    raw_k = os.urandom(32)
    return {
        "kty": "oct",
        "kid": key_uri,
        "k": base64.urlsafe_b64encode(raw_k).decode("ascii").rstrip("="),
    }


def test_kms_jwe_roundtrip_and_scr_decryption(tmp_path: Path):
    k_uri = "kms://kms-aore.wbx2.com/keys/11111111-1111-1111-1111-111111111111"
    jwk = _make_sample_jwk(k_uri)
    store = WebexKmsKeyStore(path=tmp_path / "kms_keys.json")
    store.merge_keys({k_uri: {"jwk": jwk, "uri": k_uri}})
    loaded = store.load_keys()
    assert loaded[k_uri]["k"] == jwk["k"]

    cipher = encrypt_jwe_compact("Xin chào Webex Agent", k_uri, jwk)
    assert cipher.count(".") == 4
    assert decrypt_jwe_compact(cipher, loaded) == "Xin chào Webex Agent"
    assert decrypt_jwe_compact(cipher, {}) is None

    # Test SCR encrypted file decryption (UTF-8 AAD + tag)
    file_key = os.urandom(32)
    file_iv = os.urandom(12)
    aad_str = "2026-11-18T12:00:00Z"
    plain_bytes = b"\x89PNG\r\n\x1a\nhello-attachment"
    sealed = AESGCM(file_key).encrypt(file_iv, plain_bytes, aad_str.encode("utf-8"))
    ct, tag = sealed[:-16], sealed[-16:]
    scr = {
        "loc": "https://files.example/blob",
        "key": base64.urlsafe_b64encode(file_key).decode("ascii").rstrip("="),
        "iv": base64.urlsafe_b64encode(file_iv).decode("ascii").rstrip("="),
        "tag": base64.urlsafe_b64encode(tag).decode("ascii").rstrip("="),
        "aad": aad_str,
    }
    assert decrypt_scr_bytes(ct, scr) == plain_bytes

    cal_ev = {
        "id": "ev1",
        "encryptionKeyUrl": k_uri,
        "encryptedSubject": encrypt_jwe_compact("Họp review OCR", k_uri, jwk),
        "encryptedLocation": encrypt_jwe_compact("Webex", k_uri, jwk),
        "start": "2026-11-18T09:00:00Z",
        "durationMinutes": 30,
        "organizer": "u1",
        "encryptedParticipants": [
            {"id": "u1", "encryptedName": encrypt_jwe_compact("Nguyễn Văn A", k_uri, jwk)}
        ],
    }
    parsed_ev = format_native_calendar_event(cal_ev, loaded)
    assert parsed_ev["subject"] == "Họp review OCR"
    assert parsed_ev["organizer_name"] == "Nguyễn Văn A"
    assert "+0700" in (parsed_ev["start_vn"] or "")


def test_webex_native_oauth_refresh_basic_auth_and_scope_reduction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oauth_p = tmp_path / "webex_oauth.json"
    env_p = tmp_path / ".env"
    env_p.write_text("WEBEX_ACCESS_TOKEN=old\nKEEP=1\n", encoding="utf-8")
    now = int(time.time())
    oauth_p.write_text(
        json.dumps(
            {
                "provider": "webex_web_native",
                "token_url": "https://idbroker-sg.webex.com/idb/oauth2/v1/access_token",
                "redirect_uri": "https://web.webex.com",
                "client_id": "cid_native",
                "client_secret": "csec_native",
                "scope": "webexsquare:get_conversation spark:people_read spark:rooms_read spark:kms",
                "access_token": "super_old",
                "refresh_token": "ref_old",
                "expires_at": now - 10,
                "services": {"conversation": "https://conv-r.wbx2.com/conversation/api/v1"},
            }
        ),
        encoding="utf-8",
    )

    calls: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]):
            self.ok = True
            self.status_code = 200
            self._payload = payload

        def json(self):
            return self._payload

    def _fake_post(url, auth=None, data=None, timeout=None):
        calls.append({"url": url, "auth": auth, "data": data})
        if data["grant_type"] == "refresh_token":
            return _FakeResp({"access_token": "super_new", "refresh_token": "ref_new", "expires_in": 1209599})
        assert data["grant_type"] == "urn:cisco:oauth:grant-type:scope-reduction"
        assert "spark:kms" not in data["scope"]
        return _FakeResp({"access_token": "jwt_scoped", "expires_in": 64799})

    monkeypatch.setattr("tools.webex_oauth.requests.post", _fake_post)
    mgr = WebexOAuthManager(oauth_path=oauth_p, env_path=env_p)
    assert mgr.is_webex_native() is True

    scoped1 = mgr.get_scoped_token()
    scoped2 = mgr.get_scoped_token()
    assert scoped1 == "jwt_scoped"
    assert scoped2 == "jwt_scoped"
    assert len(calls) == 2  # 1 refresh + 1 scope-reduction, then cached!
    assert calls[0]["auth"] == ("cid_native", "csec_native")
    assert calls[0]["data"]["redirect_uri"] == "https://web.webex.com"
    assert "WEBEX_ACCESS_TOKEN=super_new" in env_p.read_text(encoding="utf-8")


def test_rest_client_native_messages_threads_calendar_and_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    k_uri = "kms://kms-aore.wbx2.com/keys/22222222-2222-2222-2222-222222222222"
    jwk = _make_sample_jwk(k_uri)
    kms_store = WebexKmsKeyStore(path=tmp_path / "kms.json")
    kms_store.save_keys({k_uri: jwk})

    oauth_p = tmp_path / "oauth.json"
    env_p = tmp_path / ".env"
    env_p.write_text("WEBEX_ACCESS_TOKEN=super_tok\n", encoding="utf-8")
    now = int(time.time())
    oauth_p.write_text(
        json.dumps(
            {
                "provider": "webex_web_native",
                "token_url": "https://idbroker-sg.webex.com/idb/oauth2/v1/access_token",
                "client_id": "cid",
                "client_secret": "csec",
                "scope": "webexsquare:get_conversation spark:rooms_read spark:people_read spark:calendar_read",
                "access_token": "super_tok",
                "refresh_token": "ref_tok",
                "expires_at": now + 3600,
                "me_uuid": "me-uuid-1",
                "services": {
                    "conversation": "https://conv-r.wbx2.com/conversation/api/v1",
                    "calendar": "https://calendar-r.wbx2.com/calendar/api/v1",
                },
                "scoped_tokens": {
                    "webexsquare:get_conversation spark:people_read spark:rooms_read spark:calendar_read": {
                        "access_token": "user_jwt",
                        "expires_at": now + 3600,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    room_uuid = "e0f67fc0-4776-11f1-b5b7-876020b2897d"
    room_hydra = encode_hydra_id("urn:TEAM:us-west-2_r", "ROOM", room_uuid)
    root_uuid = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    reply_uuid = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

    file_key = os.urandom(32)
    file_iv = os.urandom(12)
    file_plain = b"PDF-NATIVE-TEST"
    file_sealed = AESGCM(file_key).encrypt(file_iv, file_plain, None)
    scr_enc = encrypt_jwe_compact(
        json.dumps(
            {
                "loc": "https://files.example/enc-blob",
                "key": base64.urlsafe_b64encode(file_key).decode("ascii").rstrip("="),
                "iv": base64.urlsafe_b64encode(file_iv).decode("ascii").rstrip("="),
                "tag": base64.urlsafe_b64encode(file_sealed[-16:]).decode("ascii").rstrip("="),
            }
        ),
        k_uri,
        jwk,
    )

    class _FakeHttpResp:
        def __init__(self, *, json_data=None, content=b"", status_code=200):
            self._json = json_data
            self.content = content
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self.headers = {}
            self.text = ""

        def json(self):
            return self._json

    share_files_obj = {
        "objectType": "content",
        "displayName": encrypt_jwe_compact("Kiểm tra file", k_uri, jwk),
        "files": {
            "items": [
                {
                    "displayName": encrypt_jwe_compact("report.pdf", k_uri, jwk),
                    "mimeType": "application/pdf",
                    "fileSize": len(file_plain),
                    "scr": scr_enc,
                }
            ]
        },
    }

    def _fake_request(method, url, headers=None, params=None, json=None, timeout=None, stream=None):
        if url.endswith("/rooms"):
            return _FakeHttpResp(
                json_data={"items": [{"id": room_hydra, "title": "OCR Team", "type": "group", "lastActivity": "2026-11-18T10:00:00Z"}]}
            )
        if url.endswith(f"/conversations/{room_uuid}"):
            return _FakeHttpResp(
                json_data={
                    "id": room_uuid,
                    "url": f"https://conv-r.wbx2.com/conversation/api/v1/conversations/{room_uuid}",
                    "encryptionKeyUrl": k_uri,
                    "activities": {
                        "items": [
                            {
                                "id": root_uuid,
                                "verb": "share",
                                "published": "2026-11-18T10:00:00Z",
                                "actor": {"displayName": "Alice", "emailAddress": "alice@example.org"},
                                "encryptionKeyUrl": k_uri,
                                "object": share_files_obj,
                            }
                        ]
                    },
                }
            )
        if url.endswith(f"/activities/{reply_uuid}"):
            return _FakeHttpResp(
                json_data={
                    "id": reply_uuid,
                    "verb": "post",
                    "target": {"id": room_uuid},
                    "parent": {"id": root_uuid, "type": "reply"},
                }
            )
        if url.endswith(f"/activities/{root_uuid}"):
            return _FakeHttpResp(
                json_data={
                    "id": root_uuid,
                    "verb": "share",
                    "target": {"id": room_uuid},
                    "encryptionKeyUrl": k_uri,
                    "object": share_files_obj,
                }
            )
        if method == "POST" and url.endswith(f"/conversations/{room_uuid}/activities"):
            assert decrypt_jwe_compact(json["object"]["displayName"], {k_uri: jwk}) == "Ping test"
            return _FakeHttpResp(json_data={"id": "cccccccc-cccc-cccc-cccc-cccccccccccc", "published": "2026-11-18T10:06:00Z"})
        if f"/parents/{root_uuid}" in url:
            return _FakeHttpResp(
                json_data={
                    "items": [
                        {
                            "id": reply_uuid,
                            "verb": "post",
                            "published": "2026-11-18T10:05:00Z",
                            "actor": {"displayName": "Bob", "emailAddress": "bob@example.org"},
                            "parent": {"id": root_uuid, "type": "reply"},
                            "encryptionKeyUrl": k_uri,
                            "object": {
                                "objectType": "comment",
                                "displayName": encrypt_jwe_compact("Đã xem report", k_uri, jwk),
                            },
                        }
                    ]
                }
            )
        if url == "https://files.example/enc-blob":
            return _FakeHttpResp(content=file_sealed[:-16])
        if url.endswith("/calendarEvents"):
            return _FakeHttpResp(
                json_data={
                    "items": [
                        {
                            "id": "cal1",
                            "encryptionKeyUrl": k_uri,
                            "encryptedSubject": encrypt_jwe_compact("Daily Sync", k_uri, jwk),
                            "start": "2026-11-18T09:00:00Z",
                            "durationMinutes": 30,
                        }
                    ]
                }
            )
        return _FakeHttpResp(status_code=404)

    monkeypatch.setattr("tools.webex_rest.requests.request", _fake_request)
    mgr = WebexOAuthManager(oauth_path=oauth_p, env_path=env_p)
    client = WebexRestClient(oauth=mgr, kms_store=kms_store)

    msgs = client.get_messages(room_name="OCR Team", limit=10)
    assert msgs["freshness"]["source"] == "webex_web_native"
    assert msgs["freshness"]["verification_status"] == "VERIFIED"
    assert msgs["messages"][0]["text"] == "Kiểm tra file"
    assert msgs["messages"][0]["files"][0]["displayName"] == "report.pdf"

    thr = client.get_thread(parent_id=reply_uuid, room_name="OCR Team")
    assert thr["verification_status"] == "VERIFIED"
    assert thr["replies"][0]["text"] == "Đã xem report"

    dl = client.download_attachment(activity_id=root_uuid, room_name="OCR Team", default_download_dir=tmp_path / "dl")
    assert dl["transport"] == "webex_web_native"
    assert Path(dl["path"]).read_bytes() == file_plain

    cal = client.list_calendar_events_native()
    assert len(cal) == 1 and cal[0]["subject"] == "Daily Sync"

    sent = client.send_message("Ping test", room_name="OCR Team", parent_id=reply_uuid)
    assert sent["transport"] == "webex_web_native"
    assert sent["posted_id"]


def test_native_cluster_routing_and_thread_empty_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oauth_p = tmp_path / "oauth.json"
    env_p = tmp_path / ".env"
    now = int(time.time())
    oauth_p.write_text(
        json.dumps(
            {
                "provider": "webex_web_native",
                "token_url": "https://idbroker-sg.webex.com/idb/oauth2/v1/access_token",
                "client_id": "cid",
                "client_secret": "csec",
                "scope": "webexsquare:get_conversation",
                "access_token": "tok",
                "refresh_token": "ref",
                "expires_at": now + 3600,
                "services": {"conversation": "https://conv-r.wbx2.com/conversation/api/v1"},
                "scoped_tokens": {"webexsquare:get_conversation": {"access_token": "ujwt", "expires_at": now + 3600}},
            }
        ),
        encoding="utf-8",
    )
    client = WebexRestClient(oauth=WebexOAuthManager(oauth_path=oauth_p, env_path=env_p), kms_store=WebexKmsKeyStore(path=tmp_path / "kms.json"))
    assert client._conv_base("us") == "https://conv-a.wbx2.com/conversation/api/v1"
    assert client._conv_base("urn:TEAM:us-west-2_r") == "https://conv-r.wbx2.com/conversation/api/v1"
    assert client._conv_base("urn:TEAM:eu-central-1_k") == "https://conv-k.wbx2.com/conversation/api/v1"

    us_room_uuid = "417a6550-a762-11f1-9ce2-d7dd5af2fa19"
    us_room_hydra = encode_hydra_id("us", "ROOM", us_room_uuid)
    msg_uuid = "650266b0-e260-11f1-9d03-d1a0f9fe4810"
    seen_urls: list[tuple[str, Any]] = []

    class _Resp:
        def __init__(self, status_code=200, json_data=None):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._json = json_data or {}
            self.headers = {}
            self.text = ""

        def json(self):
            return self._json

    def _fake_req(method, url, headers=None, params=None, json=None, timeout=None, stream=None):
        seen_urls.append((url, params))
        if url.endswith("/rooms"):
            return _Resp(200, {"items": [{"id": us_room_hydra, "title": "US Peer", "type": "direct", "lastActivity": "2026-11-18T10:00:00Z"}]})
        if f"conv-a.wbx2.com/conversation/api/v1/activities/{msg_uuid}" in url:
            return _Resp(200, {"id": msg_uuid, "verb": "post", "target": {"id": us_room_uuid}})
        if f"conv-a.wbx2.com/conversation/api/v1/conversations/{us_room_uuid}/parents/{msg_uuid}" in url:
            assert params.get("limit") == 10
            return _Resp(404, {"errorCode": 14000015, "message": "Parent activity ID not found or invalid"})
        return _Resp(404)

    monkeypatch.setattr("tools.webex_rest.requests.request", _fake_req)
    thr = client.get_thread(parent_id=msg_uuid, room_name="US Peer")
    assert thr["verification_status"] == "VERIFIED_EMPTY_THREAD"
    assert thr["parent_verified"] is True
    assert thr["count"] == 0
    assert any("conv-a.wbx2.com" in u for u, _ in seen_urls)


def test_onboarding_priority1_native_runs_before_developer_portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = tmp_path / "clean_repo"
    (repo / "mcp").mkdir(parents=True, exist_ok=True)
    (repo / "mcp" / "webex_web_mcp.py").write_text("# stub\n", encoding="utf-8")
    onb.ensure_workspace_structure(repo)

    class _FakePage:
        url = "https://web.webex.com/spaces"

        def goto(self, url, **kw):
            self.url = url

        def evaluate(self, script):
            if "canAuthorize" in script:
                return True
            return {"displayName": "Fast User", "email": "fast@example.org"}

        def wait_for_timeout(self, ms):
            return None

    class _FakeCtx:
        def __init__(self):
            self.pages = [_FakePage()]
            self.closed = False

        def close(self):
            self.closed = True

    class _FakeBrowser:
        def __init__(self):
            self.contexts = [_FakeCtx()]
            self.disconnected = False

        def close(self):
            self.disconnected = True

    class _FakePW:
        def __init__(self, browser):
            class _Chromium:
                def connect_over_cdp(self, url):
                    assert url == "http://127.0.0.1:4444"
                    return browser

                def launch_persistent_context(self, *a, **kw):
                    raise AssertionError("Onboarding must never launch Chrome via Playwright!")

            self.chromium = _Chromium()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    skill_dir = repo / ".agents" / "skills" / "browse-open"
    (skill_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("---\nname: browse-open\n---\n", encoding="utf-8")
    (skill_dir / "scripts" / "browse-open.mjs").write_text("// stub\n", encoding="utf-8")
    (skill_dir / "scripts" / "mcp-server.mjs").write_text("// stub\n", encoding="utf-8")

    fake_browser = _FakeBrowser()
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: _FakePW(fake_browser))
    monkeypatch.setattr("tools.webex_onboarding._is_cdp_available", lambda url: url == "http://127.0.0.1:4444")
    monkeypatch.setattr(
        "tools.webex_onboarding._automate_developer_oauth",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Priority #2 Developer Portal must NOT run when Priority #1 succeeds")),
    )

    k_uri = "kms://kms-aore.wbx2.com/keys/33333333-3333-3333-3333-333333333333"
    jwk = _make_sample_jwk(k_uri)
    now = int(time.time())
    monkeypatch.setattr(
        "tools.webex_headless.extract_webex_native_from_page",
        lambda pg, **kw: (
            {
                "provider": "webex_web_native",
                "token_url": "https://idbroker-sg.webex.com/idb/oauth2/v1/access_token",
                "redirect_uri": "https://web.webex.com",
                "client_id": "cid_native",
                "client_secret": "csec_native",
                "scope": "webexsquare:get_conversation spark:rooms_read spark:people_read",
                "access_token": "tok_init",
                "refresh_token": "ref_init",
                "expires_in": 1209599,
                "expires_at": now + 1209599,
                "refresh_token_expires_in": 7714668,
                "refresh_token_expires_at": now + 7714668,
                "updated_at_epoch": now,
                "me_uuid": "me-1",
                "services": {"conversation": "https://conv-r.wbx2.com/conversation/api/v1"},
            },
            {k_uri: jwk},
            {"displayName": "Fast User", "email": "fast@example.org", "id": "me-1"},
        ),
    )

    class _OkPost:
        ok = True
        status_code = 200

        def json(self):
            return {"access_token": "tok_ref", "refresh_token": "ref_rot", "expires_in": 1209599}

    class _OkMe:
        ok = True
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"displayName": "Fast User", "emails": ["fast@example.org"]}

    monkeypatch.setattr("tools.webex_oauth.requests.post", lambda *a, **kw: _OkPost())
    monkeypatch.setattr("tools.webex_onboarding.requests.get", lambda *a, **kw: _OkMe())

    oauth_p = repo / ".local" / "webex_oauth.json"
    kms_p = repo / ".local" / "webex_kms_keys.json"
    res = onb.setup_oauth_interactive(
        repo,
        oauth_path=oauth_p,
        kms_path=kms_p,
        env_path=repo / ".env",
        cdp_url="http://127.0.0.1:4444",
        browse_open_dir=skill_dir,
    )
    assert res["status"] == "oauth_configured"
    assert res["oauth_mode"] == "webex_web_native"
    assert res["browser_launcher"] == "browse-open"
    assert res["has_refresh_token"] is True
    assert res["kms_keys_cached"] == 1
    assert fake_browser.disconnected is True
    assert json.loads(oauth_p.read_text(encoding="utf-8"))["access_token"] == "tok_ref"
    assert k_uri in WebexKmsKeyStore(path=kms_p).load_keys()


def _make_native_oauth_file(tmp_path: Path) -> tuple[Path, Path]:
    oauth_p = tmp_path / "oauth.json"
    env_p = tmp_path / ".env"
    env_p.write_text("WEBEX_ACCESS_TOKEN=super_tok\n", encoding="utf-8")
    now = int(time.time())
    oauth_p.write_text(
        json.dumps(
            {
                "provider": "webex_web_native",
                "token_url": "https://idbroker-sg.webex.com/idb/oauth2/v1/access_token",
                "client_id": "cid",
                "client_secret": "csec",
                "scope": "webexsquare:get_conversation spark:rooms_read spark:people_read spark:kms",
                "access_token": "super_tok",
                "refresh_token": "ref_tok",
                "expires_at": now + 3600,
                "me_uuid": "me-uuid-1",
                "services": {
                    "conversation": "https://conv-r.wbx2.com/conversation/api/v1",
                    "encryption": "https://encryption-r.wbx2.com/encryption/api/v1",
                    "wdm": "https://wdm-r.wbx2.com/wdm/api/v1",
                },
                "scoped_tokens": {
                    "webexsquare:get_conversation": {"access_token": "conv_jwt", "expires_at": now + 3600},
                    "spark:kms": {"access_token": "kms_jwt", "expires_at": now + 3600},
                    "webexsquare:get_conversation spark:people_read spark:rooms_read": {
                        "access_token": "user_jwt",
                        "expires_at": now + 3600,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    return oauth_p, env_p


def test_decrypt_jwe_compact_fallback_key_uri_without_inline_kid(tmp_path: Path):
    k_uri = "kms://kms-aore.wbx2.com/keys/44444444-4444-4444-4444-444444444444"
    jwk = _make_sample_jwk(k_uri)
    raw_k = _b64u_decode(jwk["k"])
    hdr_b64 = _b64u_encode(json.dumps({"alg": "dir", "enc": "A256GCM"}, separators=(",", ":")).encode("utf-8"))
    iv = os.urandom(12)
    sealed = AESGCM(raw_k).encrypt(iv, "Tin nhắn không có kid".encode("utf-8"), hdr_b64.encode("ascii"))
    ct_no_kid = f"{hdr_b64}..{_b64u_encode(iv)}.{_b64u_encode(sealed[:-16])}.{_b64u_encode(sealed[-16:])}"

    assert decrypt_jwe_compact(ct_no_kid, {k_uri: jwk}) is None
    assert decrypt_jwe_compact(ct_no_kid, {k_uri: jwk}, fallback_key_uri=k_uri) == "Tin nhắn không có kid"

    oauth_p, env_p = _make_native_oauth_file(tmp_path)
    client = WebexRestClient(
        oauth=WebexOAuthManager(oauth_path=oauth_p, env_path=env_p),
        kms_store=WebexKmsKeyStore(path=tmp_path / "kms.json"),
    )
    act = {
        "id": "55555555-5555-5555-5555-555555555555",
        "verb": "post",
        "published": "2026-11-18T01:00:00Z",
        "actor": {"displayName": "Peer", "emailAddress": "peer@example.org"},
        "encryptionKeyUrl": k_uri,
        "object": {"objectType": "comment", "displayName": ct_no_kid},
    }
    msg_out, undec = client._decrypt_native_activity(
        act,
        cluster="urn:TEAM:us-west-2_r",
        fallback_kms_url=None,
        keys={k_uri: jwk},
    )
    assert undec is False
    assert msg_out["text"] == "Tin nhắn không có kid"


def test_fetch_kms_keys_native_ecdhe_and_batch_retrieve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding as asym_padding, rsa
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    oauth_p, env_p = _make_native_oauth_file(tmp_path)
    mgr = WebexOAuthManager(oauth_path=oauth_p, env_path=env_p)

    # Real ephemeral test KMS RSA-2048 & server P-256 keys
    kms_rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kms_rsa_pub_nums = kms_rsa_priv.public_key().public_numbers()
    kms_rsa_jwk = {
        "kty": "RSA",
        "kid": "kms://kms-aore.wbx2.com/statickeys/test-rsa-1",
        "n": _b64u_encode(kms_rsa_pub_nums.n.to_bytes((kms_rsa_pub_nums.n.bit_length() + 7) // 8, "big")),
        "e": _b64u_encode(kms_rsa_pub_nums.e.to_bytes((kms_rsa_pub_nums.e.bit_length() + 7) // 8, "big")),
    }
    srv_ec_priv = ec.generate_private_key(ec.SECP256R1())
    srv_ec_pub_nums = srv_ec_priv.public_key().public_numbers()
    srv_ec_pub_jwk = {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64u_encode(srv_ec_pub_nums.x.to_bytes(32, "big")),
        "y": _b64u_encode(srv_ec_pub_nums.y.to_bytes(32, "big")),
    }

    k1_uri = "kms://kms-aore.wbx2.com/keys/66666666-6666-6666-6666-666666666666"
    k2_uri = "kms://kms-aore.wbx2.com/keys/77777777-7777-7777-7777-777777777777"
    k1_jwk = _make_sample_jwk(k1_uri)
    k2_jwk = _make_sample_jwk(k2_uri)
    store_on_kms = {k1_uri: k1_jwk, k2_uri: k2_jwk}

    state: dict[str, Any] = {"ws_url": None, "post_headers": [], "ephemeral_cek": None, "ephemeral_uri": None, "queue": []}

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any] | None = None):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._payload = payload or {}

        def json(self):
            return self._payload

    def _fake_get(url, headers=None, timeout=None):
        if url.endswith("/devices"):
            return _FakeResp(
                200,
                {
                    "devices": [
                        {
                            "deviceType": "WEB",
                            "userId": "me-uuid-1",
                            "url": "https://wdm-r.wbx2.com/wdm/api/v1/devices/dev-web-1",
                            "webSocketUrl": "wss://mercury-connection-r.wbx2.com/v1/apps/wx2/registrations/reg-1/messages",
                            "modificationTime": "2026-11-17T00:00:00Z",
                        }
                    ]
                },
            )
        if "/kms/me-uuid-1" in url:
            assert headers.get("cisco-device-url") == "https://wdm-r.wbx2.com/wdm/api/v1/devices/dev-web-1"
            return _FakeResp(
                200,
                {
                    "kmsCluster": "kms://kms-aore.wbx2.com",
                    "rsaPublicKey": json.dumps(kms_rsa_jwk),
                },
            )
        return _FakeResp(404)

    def _fake_post(url, headers=None, json=None, timeout=None):
        assert url.endswith("/kms/messages")
        assert headers.get("cisco-device-url") == "https://wdm-r.wbx2.com/wdm/api/v1/devices/dev-web-1"
        state["post_headers"].append(headers)
        out_kms_msgs: list[str] = []
        for wrapped in json["kmsMessages"]:
            parts = wrapped.split(".")
            hdr = json_mod.loads(_b64u_decode(parts[0]).decode("utf-8"))
            if hdr["alg"] == "RSA-OAEP":
                cek = kms_rsa_priv.decrypt(
                    _b64u_decode(parts[1]),
                    asym_padding.OAEP(mgf=asym_padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None),
                )
                pt = AESGCM(cek).decrypt(
                    _b64u_decode(parts[2]),
                    _b64u_decode(parts[3]) + _b64u_decode(parts[4]),
                    parts[0].encode("ascii"),
                )
                req = json_mod.loads(pt.decode("utf-8"))
                cli_jwk = req["jwk"]
                cli_pub = ec.EllipticCurvePublicNumbers(
                    int.from_bytes(_b64u_decode(cli_jwk["x"]), "big"),
                    int.from_bytes(_b64u_decode(cli_jwk["y"]), "big"),
                    ec.SECP256R1(),
                ).public_key()
                shared = srv_ec_priv.exchange(ec.ECDH(), cli_pub)
                eph_cek = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"\x00" * 32, info=b"").derive(shared)
                eph_uri = "kms://kms-aore.wbx2.com/keys/ephemeral-test-1"
                state["ephemeral_cek"] = eph_cek
                state["ephemeral_uri"] = eph_uri
                resp_payload = {
                    "status": 201,
                    "requestId": req["requestId"],
                    "key": {"uri": eph_uri, "jwk": srv_ec_pub_jwk},
                }
                jws_hdr = _b64u_encode(json_mod.dumps({"alg": "RS256", "kid": kms_rsa_jwk["kid"]}).encode("utf-8"))
                jws_pay = _b64u_encode(json_mod.dumps(resp_payload).encode("utf-8"))
                sig = kms_rsa_priv.sign(
                    f"{jws_hdr}.{jws_pay}".encode("ascii"),
                    asym_padding.PKCS1v15(),
                    hashes.SHA256(),
                )
                out_kms_msgs.append(f"{jws_hdr}.{jws_pay}.{_b64u_encode(sig)}")
            else:
                eph_map = {state["ephemeral_uri"]: {"kty": "oct", "k": _b64u_encode(state["ephemeral_cek"])}}
                req = json_mod.loads(decrypt_jwe_compact(wrapped, eph_map))
                target = req["uri"]
                resp_payload = {
                    "status": 200,
                    "requestId": req["requestId"],
                    "key": {"uri": target, "jwk": store_on_kms[target]},
                }
                out_kms_msgs.append(
                    encrypt_jwe_compact(
                        json_mod.dumps(resp_payload),
                        state["ephemeral_uri"],
                        eph_map[state["ephemeral_uri"]],
                    )
                )
        state["queue"].append(
            json_mod.dumps(
                {
                    "id": f"ev-{len(state['post_headers'])}",
                    "data": {"eventType": "encryption.kms_message", "encryption": {"kmsMessages": out_kms_msgs}},
                }
            )
        )
        return _FakeResp(202)

    json_mod = json

    class _FakeWS:
        def __init__(self, url: str):
            state["ws_url"] = url
            self.closed = False

        def settimeout(self, t):
            return None

        def send(self, raw: str):
            msg = json.loads(raw)
            if msg.get("type") == "authorization":
                state["queue"].append(
                    json.dumps({"id": "buf-1", "data": {"eventType": "mercury.buffer_state"}})
                )

        def recv(self) -> str:
            return state["queue"].pop(0)

        def close(self):
            self.closed = True

    monkeypatch.setattr("tools.webex_kms.requests.get", _fake_get)
    monkeypatch.setattr("tools.webex_kms.requests.post", _fake_post)
    monkeypatch.setattr("tools.webex_kms.websocket.create_connection", lambda url, timeout=None: _FakeWS(url))

    fetched = fetch_kms_keys_native(mgr, [k1_uri, k2_uri], timeout_seconds=5.0)
    assert "multipleConnections=true" in (state["ws_url"] or "")
    assert len(state["post_headers"]) == 2  # 1 ECDHE + 1 batched retrieve for both keys
    assert fetched[k1_uri]["k"] == k1_jwk["k"]
    assert fetched[k2_uri]["k"] == k2_jwk["k"]


def test_ensure_kms_keys_native_primary_and_headless_fallback(tmp_path: Path):
    oauth_p, env_p = _make_native_oauth_file(tmp_path)
    k1 = "kms://kms-aore.wbx2.com/keys/88888888-8888-8888-8888-888888888888"
    k2 = "kms://kms-aore.wbx2.com/keys/99999999-9999-9999-9999-999999999999"
    jwk1 = _make_sample_jwk(k1)
    jwk2 = _make_sample_jwk(k2)
    native_calls: list[list[str]] = []
    headless_calls: list[list[str]] = []

    def _native(uris: list[str]) -> dict[str, dict[str, Any]]:
        native_calls.append(list(uris))
        return {k1: jwk1}

    def _headless(uris: list[str]) -> dict[str, dict[str, Any]]:
        headless_calls.append(list(uris))
        return {k2: jwk2}

    store = WebexKmsKeyStore(path=tmp_path / "kms.json")
    client = WebexRestClient(
        oauth=WebexOAuthManager(oauth_path=oauth_p, env_path=env_p),
        kms_store=store,
        kms_fetcher=_headless,
        native_kms_fetcher=_native,
    )
    got1 = client._ensure_kms_keys([k1, k2])
    assert got1[k1]["k"] == jwk1["k"]
    assert got1[k2]["k"] == jwk2["k"]
    assert native_calls == [[k1, k2]]
    assert headless_calls == [[k2]]

    # Second call is 100% cached: zero fetcher calls
    got2 = client._ensure_kms_keys([k1, k2])
    assert got2[k1]["k"] == jwk1["k"]
    assert len(native_calls) == 1
    assert len(headless_calls) == 1


def test_send_message_native_idempotency_and_no_duplicate_on_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import requests as req_lib

    k_uri = "kms://kms-aore.wbx2.com/keys/abababab-abab-abab-abab-abababababab"
    jwk = _make_sample_jwk(k_uri)
    store = WebexKmsKeyStore(path=tmp_path / "kms.json")
    store.save_keys({k_uri: jwk})
    oauth_p, env_p = _make_native_oauth_file(tmp_path)

    room_uuid = "11112222-3333-4444-5555-666677778888"
    room_hydra = encode_hydra_id("urn:TEAM:us-west-2_r", "ROOM", room_uuid)

    server_activities: list[dict[str, Any]] = []
    post_calls: list[dict[str, Any]] = []
    mode = {"behavior": "ok"}

    class _FakeHttpResp:
        def __init__(self, status_code=200, json_data=None, text=""):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._json = json_data or {}
            self.headers = {}
            self.text = text

        def json(self):
            return self._json

    def _fake_request(method, url, headers=None, params=None, json=None, timeout=None, stream=None):
        if url.endswith("/rooms"):
            return _FakeHttpResp(
                200,
                {"items": [{"id": room_hydra, "title": "Test Direct Peer", "type": "direct", "lastActivity": "2026-11-19T00:00:00Z"}]},
            )
        if method == "GET" and url.endswith(f"/conversations/{room_uuid}"):
            return _FakeHttpResp(
                200,
                {
                    "id": room_uuid,
                    "url": f"https://conv-r.wbx2.com/conversation/api/v1/conversations/{room_uuid}",
                    "defaultActivityEncryptionKeyUrl": k_uri,
                    "activities": {"items": list(server_activities)},
                },
            )
        if method == "POST" and url.endswith(f"/conversations/{room_uuid}/activities"):
            post_calls.append(dict(json))
            if mode["behavior"] == "timeout_after_commit":
                committed = {
                    "id": "11111111-2222-3333-4444-555555555555",
                    "published": "2026-11-19T04:00:00Z",
                    "clientTempId": json["clientTempId"],
                }
                server_activities.append(committed)
                mode["behavior"] = "ok"
                raise req_lib.exceptions.Timeout("simulated read timeout after commit")
            if mode["behavior"] == "503_before_commit":
                mode["behavior"] = "ok"
                return _FakeHttpResp(503, text="service unavailable")
            created = {
                "id": f"aaaa0000-0000-0000-0000-{len(post_calls):012d}",
                "published": "2026-11-19T04:01:00Z",
                "clientTempId": json["clientTempId"],
            }
            server_activities.append(created)
            return _FakeHttpResp(200, created)
        return _FakeHttpResp(404)

    monkeypatch.setattr("tools.webex_rest.requests.request", _fake_request)
    mgr = WebexOAuthManager(oauth_path=oauth_p, env_path=env_p)
    client = WebexRestClient(oauth=mgr, kms_store=store, send_dedupe_window_seconds=15.0)

    # 1. Explicit client_temp_id: first send posts once, warm retry & cold-client retry deduplicate without POST
    r1 = client.send_message("xin chào", conversation_id=room_uuid, client_temp_id="cid-fixed-1")
    r2 = client.send_message("xin chào", conversation_id=room_uuid, client_temp_id="cid-fixed-1")
    cold_client = WebexRestClient(oauth=mgr, kms_store=store, send_dedupe_window_seconds=15.0)
    r3 = cold_client.send_message("xin chào", conversation_id=room_uuid, client_temp_id="cid-fixed-1")
    assert r1["deduplicated"] is False
    assert r2["deduplicated"] is True and r2["posted_id"] == r1["posted_id"]
    assert r3["deduplicated"] is True and r3["posted_id"] == r1["posted_id"]
    assert len(post_calls) == 1

    # 2. Omitted client_temp_id repeated within dedupe window -> 1 POST total
    f1 = client.send_message("xin chào lần 2", conversation_id=room_uuid)
    f2 = client.send_message("xin chào lần 2", conversation_id=room_uuid)
    assert f1["deduplicated"] is False
    assert f2["deduplicated"] is True and f2["posted_id"] == f1["posted_id"]
    assert len(post_calls) == 2

    # 3. Simulated Timeout AFTER server committed -> recovered via GET without second POST
    mode["behavior"] = "timeout_after_commit"
    t1 = client.send_message("timeout test", conversation_id=room_uuid, client_temp_id="cid-timeout-1")
    assert t1["deduplicated"] is True
    assert t1.get("recovered_after_retry") is True
    assert len(post_calls) == 3

    # 4. Simulated HTTP 503 BEFORE commit -> retries once with identical clientTempId
    mode["behavior"] = "503_before_commit"
    s1 = client.send_message("retry 503 test", conversation_id=room_uuid, client_temp_id="cid-503-1")
    assert s1["deduplicated"] is False
    assert len(post_calls) == 5
    assert post_calls[-2]["clientTempId"] == "cid-503-1"
    assert post_calls[-1]["clientTempId"] == "cid-503-1"


def test_fetch_kms_keys_headless_raises_on_sign_in_redirect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    prof = tmp_path / "profile"
    (prof / "Default").mkdir(parents=True, exist_ok=True)

    class _SignInPage:
        def goto(self, url, **kw):
            return None

        def evaluate(self, script, *args):
            return {
                "url": "https://web.webex.com/sign-in",
                "canAuth": False,
                "mercConn": False,
                "hasGetKey": True,
            }

        def wait_for_timeout(self, ms):
            return None

    class _FakeCtx:
        def __init__(self):
            self.pages = [_SignInPage()]
            self.closed = False

        def close(self):
            self.closed = True

    class _FakePW:
        def __enter__(self):
            return object()

        def __exit__(self, *a):
            return False

    fake_ctx = _FakeCtx()
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: _FakePW())
    monkeypatch.setattr("tools.webex_headless._launch_persistent_context", lambda p, prof_dir, **kw: fake_ctx)

    with pytest.raises(RuntimeError, match="sign-in"):
        fetch_kms_keys_headless(
            ["kms://kms-aore.wbx2.com/keys/12345678-1234-1234-1234-1234567890ab"],
            profile_dir=prof,
            timeout_seconds=5.0,
        )
    assert fake_ctx.closed is True
