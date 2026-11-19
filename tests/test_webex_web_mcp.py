"""Unit tests for pure helper functions in mcp/webex_web_mcp.py."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "mcp"))

import webex_web_mcp as mod  # noqa: E402


def test_default_download_dir_points_to_repo_downloads():
    expected = Path(__file__).resolve().parent.parent / "downloads" / "webex_mcp"
    assert mod.DEFAULT_DOWNLOAD_DIR == expected


def test_utc_iso_to_vn():
    assert mod._utc_iso_to_vn("2026-11-16T03:23:16.000Z") == "2026-11-16 10:23:16 +0700"
    assert mod._utc_iso_to_vn(None) is None


def test_ms_to_vn():
    ms = int(datetime(2026, 11, 16, 3, 23, 16, tzinfo=timezone.utc).timestamp() * 1000)
    assert mod._ms_to_vn(ms) == "2026-11-16 10:23:16 +0700"
    assert mod._ms_to_vn(str(ms)) == "2026-11-16 10:23:16 +0700"
    assert mod._ms_to_vn("2026-11-16T03:23:16.000Z") == "2026-11-16 10:23:16 +0700"
    assert mod._ms_to_vn("2026-11-16T03:23:16") == "2026-11-16 10:23:16 +0700"
    assert mod._ms_to_vn(0) is None
    assert mod._ms_to_vn("") is None
    assert mod._ms_to_vn(None) is None


def test_to_epoch_ms_types_and_errors():
    import pytest

    expected = int(datetime(2026, 11, 16, 3, 23, 16, tzinfo=timezone.utc).timestamp() * 1000)
    assert mod._to_epoch_ms("2026-11-16T03:23:16Z") == expected
    assert mod._to_epoch_ms(float(expected)) == expected
    assert mod._to_epoch_ms(f"{expected}.0") == expected
    assert mod._to_epoch_ms("   ") is None
    with pytest.raises(TypeError):
        mod._to_epoch_ms(["bad"])  # type: ignore[arg-type]


def test_parse_vn_date_bound():
    start_utc = mod._parse_vn_date_bound("2026-11-16", end_of_day=False)
    end_utc = mod._parse_vn_date_bound("2026-11-16", end_of_day=True)
    assert start_utc == datetime(2026, 11, 15, 17, 0, 0, tzinfo=timezone.utc)
    assert end_utc.date().isoformat() == "2026-11-16"
    assert end_utc.hour == 16 and end_utc.minute == 59 and end_utc.second == 59
    assert mod._parse_vn_date_bound("") is None


def test_sanitize_filename():
    assert mod._sanitize_filename('a<b>c:d/e\\f|g?h*i.png') == "a_b_c_d_e_f_g_h_i.png"
    assert mod._sanitize_filename("   ") == "attachment"


def test_format_activity():
    raw = {
        "id": "act-1",
        "verb": "share",
        "published": "2026-11-16T03:23:03.072Z",
        "actor": "Alice",
        "actorEmail": "alice@example.org",
        "parentId": None,
        "objectType": "content",
        "text": "Hello",
        "content": "<p>Hello</p>",
        "files": [
            {
                "displayName": "shot.png",
                "mimeType": "image/png",
                "fileSize": 1234,
                "hasScr": True,
                "url": "https://files-api-r.wbx2.com/...",
            }
        ],
    }
    formatted = mod._format_activity(raw)
    assert formatted["published_vn"] == "2026-11-16 10:23:03 +0700"
    assert formatted["files"][0]["index"] == 0
    assert formatted["files"][0]["hasScr"] is True
    assert "ciphertext_undecrypted" not in formatted


def test_format_activity_marks_undecrypted_ciphertext():
    raw = {
        "id": "act-enc",
        "verb": "post",
        "published": "2026-11-16T03:23:03.072Z",
        "actor": "Bob Tran",
        "text": "",
        "content": "",
        "ciphertextUndecrypted": True,
        "files": [],
    }
    formatted = mod._format_activity(raw)
    assert formatted["ciphertext_undecrypted"] is True
    assert formatted["text"] == ""
    assert formatted["html"] == ""


def test_webex_list_spaces_refresh_normalizes_iso_and_int_timestamps(monkeypatch):
    monkeypatch.setenv("WEBEX_MCP_BACKEND", "cdp")
    seen_js = {}

    def fake_cdp_eval(js, cdp_url=mod.DEFAULT_CDP_URL, await_promise=False, timeout=25):
        seen_js["js"] = js
        seen_js["await_promise"] = await_promise
        return {
            "source": "live_sdk_merged_with_store",
            "refresh_error": None,
            "total": 2,
            "items": [
                {
                    "id": "c1",
                    "displayName": "DM ISO",
                    "isOneOnOne": True,
                    "lastReadableActivityDate": "2026-11-16T03:23:16.000Z",
                },
                {
                    "id": "c2",
                    "displayName": "Group Int",
                    "isOneOnOne": False,
                    "lastReadableActivityDate": 1763263396000,
                },
            ],
        }

    monkeypatch.setattr(mod, "_cdp_eval", fake_cdp_eval)
    res = mod.webex_list_spaces(limit=20, refresh=True)
    assert seen_js["await_promise"] is True
    assert "_loadMergedConversations(doRefresh" in seen_js["js"]
    assert res["source"] == "live_sdk_merged_with_store"
    assert res["verification_level"] == "conversation_metadata_only"
    assert res["verification_status"] == "CONVERSATION_METADATA_ONLY"
    assert isinstance(res["items"][0]["lastReadableActivityDate"], int)
    assert res["items"][0]["lastReadableVN"] == "2026-11-16 10:23:16 +0700"
    assert res["items"][1]["lastReadableVN"] is not None


def test_compose_js_has_no_duplicate_helper_declarations():
    js = mod._compose_js(
        "return 1;",
        include_shape=True,
        include_merge=True,
        include_fetch_meta=True,
    )
    assert js.count("const _toEpochMs") == 1
    assert js.count("const _isCompactJwe") == 1
    assert js.count("const _shapeActivity") == 1
    assert js.count("const _loadMergedConversations") == 1
    assert js.count("const _fetchMetadataPage") == 1


def test_webex_get_messages_freshness_states(monkeypatch):
    import websocket

    monkeypatch.setenv("WEBEX_MCP_BACKEND", "cdp")
    convo = {"id": "dm-1", "displayName": "Bob Tran", "isOneOnOne": True, "url": "https://conv/1"}
    monkeypatch.setattr(mod, "_resolve_conversation", lambda **_: convo)

    meta_undecrypted = {
        "pagesFetched": 1,
        "blocked": False,
        "error": None,
        "mercuryConnected": False,
        "undecryptedCount": 1,
        "storeCachedCount": 0,
        "liveNewestUtc": "2026-11-16T03:23:16.000Z",
        "items": [
            {
                "id": "act-1",
                "verb": "post",
                "published": "2026-11-16T03:23:16.000Z",
                "actor": "Bob Tran",
                "text": "",
                "content": "",
                "ciphertextUndecrypted": True,
                "files": [],
            }
        ],
    }

    calls = {"n": 0}

    def fake_timeout_fallback(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return meta_undecrypted
        raise websocket.WebSocketTimeoutException("Connection timed out")

    monkeypatch.setattr(mod, "_cdp_eval", fake_timeout_fallback)
    partial = mod.webex_get_messages(room_name="Bob Tran", since_date_vn="2026-11-06")
    assert calls["n"] == 2
    assert partial["freshness"]["verification_status"] == "PARTIAL"
    assert partial["freshness"]["verification_level"] == "activity_metadata_only"
    assert partial["freshness"]["source"] == "live_sdk_metadata_only"
    assert partial["freshness"]["live_newest_vn"] == "2026-11-16 10:23:16 +0700"
    assert partial["messages"][0]["ciphertext_undecrypted"] is True

    calls["n"] = 0

    def fake_decrypt_success(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return meta_undecrypted
        return {
            "pagesFetched": 1,
            "mercuryConnected": False,
            "undecryptedCount": 0,
            "storeCachedCount": 0,
            "liveNewestUtc": "2026-11-16T03:23:16.000Z",
            "items": [{**meta_undecrypted["items"][0], "ciphertextUndecrypted": False, "text": "Hello", "content": "<p>Hello</p>"}],
        }

    monkeypatch.setattr(mod, "_cdp_eval", fake_decrypt_success)
    verified = mod.webex_get_messages(room_name="Bob Tran", since_date_vn="2026-11-06")
    assert verified["freshness"]["verification_status"] == "VERIFIED"
    assert verified["freshness"]["verification_level"] == "activity_decrypted"
    assert verified["freshness"]["source"] == "live_sdk_decrypted"
    assert verified["messages"][0]["text"] == "Hello"

    empty_calls = {"n": 0}

    def fake_empty(*a, **kw):
        empty_calls["n"] += 1
        return {
            "pagesFetched": 1,
            "blocked": False,
            "error": None,
            "mercuryConnected": False,
            "undecryptedCount": 0,
            "storeCachedCount": 0,
            "liveNewestUtc": "2026-11-01T00:00:00.000Z",
            "items": [],
        }

    monkeypatch.setattr(mod, "_cdp_eval", fake_empty)
    empty = mod.webex_get_messages(room_name="Bob Tran", since_date_vn="2026-11-06")
    assert empty_calls["n"] == 1
    assert empty["freshness"]["verification_status"] == "ACTIVITY_METADATA_ONLY"
    assert empty["freshness"]["verification_level"] == "activity_metadata_only"
    assert empty["freshness"]["has_activities_in_range"] is False
    assert empty["freshness"]["live_newest_vn"] == "2026-11-01 07:00:00 +0700"

    # Regression: non-empty metadata items with undecryptedCount=0 must still run Phase B
    # and never claim VERIFIED if Phase B times out.
    meta_no_jwe_flag = {
        **meta_undecrypted,
        "undecryptedCount": 0,
        "items": [{**meta_undecrypted["items"][0], "ciphertextUndecrypted": False}],
    }
    calls["n"] = 0

    def fake_meta_only_timeout(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return meta_no_jwe_flag
        raise websocket.WebSocketTimeoutException("Connection timed out")

    monkeypatch.setattr(mod, "_cdp_eval", fake_meta_only_timeout)
    never_verified_on_meta = mod.webex_get_messages(room_name="Bob Tran", since_date_vn="2026-11-06")
    assert calls["n"] == 2
    assert never_verified_on_meta["freshness"]["verification_status"] == "PARTIAL"
    assert never_verified_on_meta["freshness"]["verification_level"] == "activity_metadata_only"


def test_webex_get_thread_child_resolution_and_parent_existence_verification(monkeypatch):
    monkeypatch.setenv("WEBEX_MCP_BACKEND", "cdp")
    convo = {"id": "grp-1", "displayName": "Sourcecode", "isOneOnOne": False, "url": "https://conv/conversations/grp-1"}
    monkeypatch.setattr(mod, "_resolve_conversation", lambda **_: convo)

    seen_js = {}

    def fake_child(js, *a, **kw):
        seen_js["js"] = js
        return {
            "resolved_parent_id": "root-1",
            "parent_verified": True,
            "verification_level": "activity_decrypted",
            "verification_status": "VERIFIED",
            "note": "Resolved child reply ID to root parent_id",
            "items": [
                {
                    "id": "child-1",
                    "verb": "post",
                    "published": "2026-11-16T03:23:16.000Z",
                    "actor": "Trung",
                    "text": "ok",
                    "content": "<p>ok</p>",
                    "ciphertextUndecrypted": False,
                    "files": [],
                }
            ],
        }

    monkeypatch.setattr(mod, "_cdp_eval", fake_child)
    child_res = mod.webex_get_thread(parent_id="child-1", room_name="Sourcecode")
    assert "lookupActivityInConvo(requestedId)" in seen_js["js"]
    assert seen_js["js"].index("lookupActivityInConvo(requestedId)") < seen_js["js"].index("listChildActivitiesByParentId")
    assert child_res["parent_id"] == "child-1"
    assert child_res["resolved_parent_id"] == "root-1"
    assert child_res["parent_verified"] is True
    assert child_res["verification_status"] == "VERIFIED"

    monkeypatch.setattr(
        mod,
        "_cdp_eval",
        lambda *a, **kw: {
            "resolved_parent_id": "root-empty",
            "parent_verified": True,
            "verification_level": "activity_metadata_only",
            "verification_status": "VERIFIED_EMPTY_THREAD",
            "note": "Activity verified as a root message in this conversation with 0 thread replies (Webex 404 / errorCode 14000015).",
            "items": [],
        },
    )
    empty_res = mod.webex_get_thread(parent_id="root-empty", room_name="Sourcecode")
    assert empty_res["parent_verified"] is True
    assert empty_res["verification_status"] == "VERIFIED_EMPTY_THREAD"
    assert empty_res["count"] == 0

    # Regression: nonexistent UUID (e.g. 00000000-...) must NOT return VERIFIED when API returns 200 [].
    monkeypatch.setattr(
        mod,
        "_cdp_eval",
        lambda *a, **kw: {
            "resolved_parent_id": "00000000-0000-0000-0000-000000000000",
            "parent_verified": False,
            "verification_level": "none",
            "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
            "note": "Parent activity ID was not found in this conversation.",
            "error": "Activity uuid is not time uuid",
            "items": [],
        },
    )
    bad_res = mod.webex_get_thread(parent_id="00000000-0000-0000-0000-000000000000", room_name="Sourcecode")
    assert bad_res["parent_verified"] is False
    assert bad_res["verification_status"] == "NOT_FOUND_OR_INVALID_PARENT_ID"
    assert "error" in bad_res


def test_webex_recent_updates_reports_freshness_breakdown(monkeypatch):
    import websocket

    monkeypatch.setenv("WEBEX_MCP_BACKEND", "cdp")
    seen_js = []

    def fake_eval(js, *a, **kw):
        seen_js.append(js)
        assert js.count("const _toEpochMs") <= 1
        if len(seen_js) == 1:
            return {
                "space_list_source": "live_sdk_merged_with_store",
                "space_list_refresh_error": None,
                "mercury_connected": False,
                "total_known_spaces": 38,
                "candidates_checked": 3,
                "skipped_older_rooms_count": 35,
                "truncated_candidates": [],
                "activity_metadata_empty_rooms": ["Empty Group"],
                "blocked_rooms": [],
                "rooms": [
                    {
                        "id": "r1",
                        "url": "https://conv/r1",
                        "displayName": "Sourcecode",
                        "isOneOnOne": False,
                        "lastReadableActivityDate": 1794800596000,
                        "ok": True,
                        "error": None,
                        "items": [
                            {
                                "id": "m1",
                                "verb": "post",
                                "published": "2026-11-16T03:23:16.000Z",
                                "actor": "Phuong",
                                "text": "",
                                "content": "",
                                "ciphertextUndecrypted": True,
                                "files": [],
                            }
                        ],
                    },
                    {
                        "id": "r2",
                        "url": "https://conv/r2",
                        "displayName": "Bob Tran",
                        "isOneOnOne": True,
                        "lastReadableActivityDate": 1794800500000,
                        "ok": True,
                        "error": None,
                        "items": [
                            {
                                "id": "m2",
                                "verb": "post",
                                "published": "2026-11-16T03:20:00.000Z",
                                "actor": "Bob Tran",
                                "text": "",
                                "content": "",
                                "ciphertextUndecrypted": True,
                                "files": [],
                            }
                        ],
                    },
                ],
            }
        if len(seen_js) == 2:
            return {
                "pagesFetched": 1,
                "mercuryConnected": False,
                "undecryptedCount": 0,
                "storeCachedCount": 10,
                "liveNewestUtc": "2026-11-16T03:23:16.000Z",
                "items": [
                    {
                        "id": "m1",
                        "verb": "post",
                        "published": "2026-11-16T03:23:16.000Z",
                        "actor": "Alice",
                        "text": "Decrypted ok",
                        "content": "<p>Decrypted ok</p>",
                        "ciphertextUndecrypted": False,
                        "files": [],
                    }
                ],
            }
        raise websocket.WebSocketTimeoutException("Connection timed out")

    monkeypatch.setattr(mod, "_cdp_eval", fake_eval)
    res = mod.webex_recent_updates(since_date_vn="2026-11-16", max_rooms=10)
    assert res["freshness"]["space_list_source"] == "live_sdk_merged_with_store"
    assert res["freshness"]["verified_rooms"] == ["Sourcecode"]
    assert res["freshness"]["activity_metadata_only_rooms"] == ["Empty Group"]
    assert res["freshness"]["conversation_metadata_only_rooms_count"] == 35
    assert res["freshness"]["skipped_older_rooms_verification_status"] == "CONVERSATION_METADATA_ONLY"
    assert res["freshness"]["partial_rooms"][0]["displayName"] == "Bob Tran"
    assert res["freshness"]["blocked_rooms"] == []
    assert res["rooms"][0]["verification_status"] == "VERIFIED"
    assert res["rooms"][0]["verification_level"] == "activity_decrypted"
    assert res["rooms"][0]["messages"][0]["text"] == "Decrypted ok"
    assert res["rooms"][1]["verification_status"] == "PARTIAL"
    assert res["rooms"][1]["verification_level"] == "activity_metadata_only"
    assert res["rooms"][1]["messages"][0]["ciphertext_undecrypted"] is True


def test_webex_search_messages_handles_verified_and_partial_rooms(monkeypatch):
    import websocket

    monkeypatch.setenv("WEBEX_MCP_BACKEND", "cdp")
    convo = {"id": "grp-1", "displayName": "Sourcecode", "isOneOnOne": False, "url": "https://conv/g1"}
    monkeypatch.setattr(mod, "_resolve_conversation", lambda **_: convo)

    calls = {"n": 0}

    def fake_eval(js, *a, **kw):
        assert js.count("const _toEpochMs") <= 1
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "pagesFetched": 1,
                "blocked": False,
                "error": None,
                "mercuryConnected": False,
                "undecryptedCount": 1,
                "storeCachedCount": 10,
                "liveNewestUtc": "2026-11-16T03:23:16.000Z",
                "items": [
                    {
                        "id": "h1",
                        "verb": "post",
                        "published": "2026-11-16T03:23:16.000Z",
                        "actor": "Trung",
                        "text": "",
                        "content": "",
                        "ciphertextUndecrypted": True,
                        "files": [],
                    }
                ],
            }
        raise websocket.WebSocketTimeoutException("Connection timed out")

    monkeypatch.setattr(mod, "_cdp_eval", fake_eval)
    res = mod.webex_search_messages(query="Trung", room_name="Sourcecode")
    assert res["freshness"]["verified_rooms"] == []
    assert res["freshness"]["activity_metadata_only_rooms"] == []
    assert res["freshness"]["partial_rooms"] == ["Sourcecode"]
    assert res["freshness"]["blocked_rooms"] == []
    assert res["count"] == 1
    assert res["hits"][0]["actor_name"] == "Trung"

    # Also verify cross-room classification into verified_rooms vs activity_metadata_only_rooms.
    monkeypatch.setattr(
        mod,
        "_resolve_conversation",
        lambda **_: {"id": "grp-2", "displayName": "VerifiedRoom", "isOneOnOne": False, "url": "https://conv/g2"},
    )
    seq = {"n": 0}

    def fake_verified_eval(js, *a, **kw):
        seq["n"] += 1
        if seq["n"] == 1:
            return {
                "pagesFetched": 1,
                "blocked": False,
                "error": None,
                "mercuryConnected": False,
                "undecryptedCount": 1,
                "storeCachedCount": 1,
                "liveNewestUtc": "2026-11-16T03:23:16.000Z",
                "items": [
                    {
                        "id": "h2",
                        "verb": "post",
                        "published": "2026-11-16T03:23:16.000Z",
                        "actor": "Trung",
                        "text": "",
                        "content": "",
                        "ciphertextUndecrypted": True,
                        "files": [],
                    }
                ],
            }
        if seq["n"] == 2:
            return {
                "pagesFetched": 1,
                "mercuryConnected": False,
                "undecryptedCount": 0,
                "storeCachedCount": 1,
                "liveNewestUtc": "2026-11-16T03:23:16.000Z",
                "items": [
                    {
                        "id": "h2",
                        "verb": "post",
                        "published": "2026-11-16T03:23:16.000Z",
                        "actor": "Trung",
                        "text": "Matched body",
                        "content": "<p>Matched body</p>",
                        "ciphertextUndecrypted": False,
                        "files": [],
                    }
                ],
            }
        return {
            "pagesFetched": 1,
            "blocked": False,
            "error": None,
            "mercuryConnected": False,
            "undecryptedCount": 0,
            "storeCachedCount": 0,
            "liveNewestUtc": None,
            "items": [],
        }

    monkeypatch.setattr(mod, "_cdp_eval", fake_verified_eval)
    res_verified = mod.webex_search_messages(query="Matched", room_name="VerifiedRoom")
    assert res_verified["freshness"]["verified_rooms"] == ["VerifiedRoom"]
    assert res_verified["freshness"]["activity_metadata_only_rooms"] == []
    assert res_verified["count"] == 1

    res_empty_meta = mod.webex_search_messages(query="Matched", room_name="VerifiedRoom")
    assert res_empty_meta["freshness"]["verified_rooms"] == []
    assert res_empty_meta["freshness"]["activity_metadata_only_rooms"] == ["VerifiedRoom"]
    assert res_empty_meta["count"] == 0
