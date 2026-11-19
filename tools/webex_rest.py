"""Official Webex REST API (`https://webexapis.com/v1`) client backing Chrome-independent MCP tools."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from tools.webex_kms import (
    WebexKmsKeyStore,
    decrypt_jwe_compact,
    decrypt_scr_bytes,
    encrypt_jwe_compact,
    fetch_kms_keys_native,
    format_native_calendar_event,
    is_compact_jwe,
)
from tools.webex_oauth import WebexOAuthManager

API_BASE = "https://webexapis.com/v1"
VN_TZ = timezone(timedelta(hours=7))
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


def _utc_iso_to_vn(iso_str: str | None) -> str | None:
    if not iso_str:
        return None
    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    return dt.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def _to_epoch_ms(val: int | float | str | None) -> int | None:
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
    return datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc).astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def _parse_vn_date_bound(date_str: str, end_of_day: bool = False) -> datetime | None:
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


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (name or "attachment").strip())
    return cleaned or "attachment"


def decode_hydra_id(raw_id: str) -> str:
    """Decode base64 Webex Hydra ID -> `ciscospark://.../TYPE/<uuid>`, or return input if not base64."""
    s = (raw_id or "").strip()
    if not s or UUID_RE.match(s) or s.startswith("ciscospark://"):
        return s
    try:
        pad = s + "=" * (-len(s) % 4)
        decoded = base64.b64decode(pad).decode("utf-8", errors="ignore")
        if decoded.startswith("ciscospark://"):
            return decoded
    except Exception:
        pass
    return s


def encode_hydra_id(cluster: str, resource_type: str, uuid_str: str) -> str:
    raw = f"ciscospark://{cluster}/{resource_type}/{uuid_str}"
    return base64.b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def extract_uuid(id_or_hydra: str) -> str:
    decoded = decode_hydra_id(id_or_hydra)
    if decoded.startswith("ciscospark://"):
        return decoded.rsplit("/", 1)[-1].lower()
    return (id_or_hydra or "").strip().lower()


def extract_cluster(hydra_or_uri: str) -> str | None:
    decoded = decode_hydra_id(hydra_or_uri)
    if decoded.startswith("ciscospark://"):
        rest = decoded[len("ciscospark://") :]
        parts = rest.split("/", 2)
        if parts and parts[0]:
            return parts[0]
    return None


def parse_content_disposition_filename(header_val: str | None) -> str | None:
    if not header_val:
        return None
    m_star = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\s]+)", header_val)
    if m_star:
        return urllib.parse.unquote_plus(m_star.group(1).strip('"\''))
    m_std = re.search(r'filename\s*=\s*"([^"]+)"', header_val)
    if not m_std:
        m_std = re.search(r"filename\s*=\s*([^;\s]+)", header_val)
    if m_std:
        return urllib.parse.unquote_plus(m_std.group(1).strip('"\''))
    return None


class WebexRestClient:
    """High-level Webex REST client with auto-refreshing OAuth2, native Conversation E2EE, and caching."""

    def __init__(
        self,
        oauth: WebexOAuthManager | None = None,
        kms_store: WebexKmsKeyStore | None = None,
        kms_fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
        *,
        native_kms_fetcher: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
        send_dedupe_window_seconds: float = 15.0,
    ) -> None:
        self.oauth = oauth or WebexOAuthManager()
        self.kms_store = kms_store or WebexKmsKeyStore()
        self.kms_fetcher = kms_fetcher
        self.native_kms_fetcher = native_kms_fetcher
        self._send_dedupe_window_seconds = float(send_dedupe_window_seconds)
        self._kms_fetch_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._sent_idempotency_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self._sent_fingerprint_cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
        self._file_meta_cache: dict[str, dict[str, Any]] = {}
        self._room_actors_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self._person_cache: dict[str, str] = {}

    def _native_request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 20.0,
        scopes: tuple[str, ...] | list[str] | str | None = None,
    ) -> requests.Response:
        token = self.oauth.get_scoped_token(scopes=scopes, force_refresh=False)
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        resp = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=timeout)
        if resp.status_code == 401:
            token = self.oauth.get_scoped_token(scopes=scopes, force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            resp = requests.request(method, url, headers=headers, params=params, json=json_body, timeout=timeout)
        return resp

    def _conv_base(self, cluster: str | None = None) -> str:
        c = (cluster or "").strip()
        if c == "us":
            return "https://conv-a.wbx2.com/conversation/api/v1"
        m = re.search(r"_([a-z0-9]+)$", c, re.IGNORECASE)
        if m:
            return f"https://conv-{m.group(1).lower()}.wbx2.com/conversation/api/v1"
        return (self.oauth.get_services().get("conversation") or "https://conv-r.wbx2.com/conversation/api/v1").rstrip("/")

    def _calendar_base(self) -> str:
        return (self.oauth.get_services().get("calendar") or "https://calendar-r.wbx2.com/calendar/api/v1").rstrip("/")

    def _ensure_kms_keys(self, key_uris: list[str]) -> dict[str, dict[str, Any]]:
        keys = self.kms_store.load_keys()
        missing = [u for u in dict.fromkeys(key_uris) if isinstance(u, str) and u.startswith("kms://") and u not in keys]
        if not missing:
            return keys
        with self._kms_fetch_lock:
            keys = self.kms_store.load_keys()
            missing = [u for u in dict.fromkeys(key_uris) if isinstance(u, str) and u.startswith("kms://") and u not in keys]
            if not missing:
                return keys
            # 1. Pure-Python native KMS retrieval (zero browser required)
            if self.oauth.is_webex_native():
                try:
                    fetched_native = (
                        self.native_kms_fetcher(missing)
                        if self.native_kms_fetcher is not None
                        else fetch_kms_keys_native(self.oauth, missing)
                    ) or {}
                    if fetched_native:
                        keys = self.kms_store.merge_keys(fetched_native)
                        missing = [u for u in missing if u not in keys]
                except Exception:
                    pass
            # 2. Secondary fallback (e.g. headless Playwright profile)
            if missing and self.kms_fetcher is not None:
                try:
                    fetched = self.kms_fetcher(missing) or {}
                    if fetched:
                        keys = self.kms_store.merge_keys(fetched)
                except Exception:
                    pass
        return keys

    def _extract_jwe_kids(self, values: list[Any]) -> list[str]:
        kids: list[str] = []
        for val in values:
            if not is_compact_jwe(val):
                continue
            try:
                hdr_b64 = val.strip().split(".")[0]
                hdr = json.loads(base64.urlsafe_b64decode(hdr_b64 + "=" * (-len(hdr_b64) % 4)).decode("utf-8"))
                if hdr.get("kid"):
                    kids.append(str(hdr["kid"]))
            except Exception:
                pass
        return kids

    def _decrypt_native_activity(
        self,
        act: dict[str, Any],
        *,
        cluster: str,
        fallback_kms_url: str | None,
        keys: dict[str, dict[str, Any]],
    ) -> tuple[dict[str, Any], bool]:
        obj = act.get("object") or {}
        raw_text = obj.get("displayName") or ""
        raw_html = obj.get("content") or ""
        files_raw = ((obj.get("files") or {}).get("items") or []) if isinstance(obj.get("files"), dict) else []
        act_kms_url = act.get("encryptionKeyUrl") or fallback_kms_url

        undecrypted = False
        text = ""
        if isinstance(raw_text, str) and raw_text:
            if is_compact_jwe(raw_text):
                dec = decrypt_jwe_compact(raw_text, keys, fallback_key_uri=act_kms_url)
                if dec is None:
                    undecrypted = True
                else:
                    text = dec
            else:
                text = raw_text

        html = ""
        if isinstance(raw_html, str) and raw_html:
            if is_compact_jwe(raw_html):
                dec_h = decrypt_jwe_compact(raw_html, keys, fallback_key_uri=act_kms_url)
                if dec_h is None:
                    undecrypted = True
                else:
                    html = dec_h
            else:
                html = raw_html

        files_out: list[dict[str, Any]] = []
        for idx, f in enumerate(files_raw):
            fname_raw = f.get("displayName")
            fname: str | None = None
            if isinstance(fname_raw, str) and fname_raw:
                if is_compact_jwe(fname_raw):
                    fname = decrypt_jwe_compact(fname_raw, keys, fallback_key_uri=act_kms_url)
                    if fname is None:
                        undecrypted = True
                else:
                    fname = fname_raw
            scr_raw = f.get("scr")
            has_scr = bool(scr_raw)
            if isinstance(scr_raw, str) and is_compact_jwe(scr_raw):
                if decrypt_jwe_compact(scr_raw, keys, fallback_key_uri=act_kms_url) is None:
                    undecrypted = True
            files_out.append(
                {
                    "index": idx,
                    "displayName": fname,
                    "mimeType": f.get("mimeType"),
                    "fileSize": f.get("fileSize"),
                    "hasScr": has_scr,
                    "url": f.get("url"),
                }
            )

        act_uuid = extract_uuid(act.get("id") or "")
        parent_raw = (act.get("parent") or {}).get("id")
        parent_hydra = (
            encode_hydra_id(cluster, "MESSAGE", extract_uuid(parent_raw))
            if parent_raw and UUID_RE.match(extract_uuid(parent_raw))
            else parent_raw
        )
        msg_hydra = encode_hydra_id(cluster, "MESSAGE", act_uuid) if UUID_RE.match(act_uuid) else act.get("id")
        published = act.get("published")
        actor = act.get("actor") or {}
        if undecrypted and not text:
            text = "[UNDECRYPTED_CIPHERTEXT]"

        return (
            {
                "id": msg_hydra,
                "uuid": act_uuid,
                "verb": act.get("verb") or ("share" if files_out else "post"),
                "published_utc": published,
                "published_vn": _utc_iso_to_vn(published),
                "actor_name": actor.get("displayName") or actor.get("emailAddress"),
                "actor_email": actor.get("emailAddress"),
                "parent_id": parent_hydra,
                "object_type": obj.get("objectType") or ("comment" if parent_hydra else ("content" if files_out else "note")),
                "text": text,
                "html": html,
                "files": files_out,
                **({"ciphertextUndecrypted": True} if undecrypted else {}),
            },
            undecrypted,
        )

    def _fetch_native_messages_paginated(
        self,
        room_id: str,
        *,
        per_page: int,
        max_pages: int,
        since_iso: str = "",
        until_iso: str = "",
    ) -> dict[str, Any]:
        cluster = extract_cluster(room_id) or "urn:TEAM:us-west-2_r"
        conv_base = self._conv_base(cluster)
        room_uuid = extract_uuid(room_id)

        seen_ids: set[str] = set()
        collected: list[dict[str, Any]] = []
        pages_fetched = 0
        live_newest_utc: str | None = None
        fallback_kms_url: str | None = None
        max_date: str | None = until_iso or None

        for page_idx in range(max_pages):
            if page_idx == 0 and not until_iso:
                resp = self._native_request(
                    "GET",
                    f"{conv_base}/conversations/{room_uuid}",
                    params={"activitiesLimit": per_page, "uuidEntryFormat": "true"},
                    timeout=20.0,
                )
                if not resp.ok:
                    raise RuntimeError(f"Webex Native GET conversation/{room_uuid} HTTP {resp.status_code}: {resp.text[:200]}")
                data = resp.json()
                fallback_kms_url = data.get("encryptionKeyUrl") or data.get("defaultActivityEncryptionKeyUrl")
                items = ((data.get("activities") or {}).get("items") or []) if isinstance(data.get("activities"), dict) else []
            else:
                params: dict[str, Any] = {"limit": per_page, "uuidEntryFormat": "true"}
                if max_date:
                    params["maxDate"] = max_date
                resp = self._native_request("GET", f"{conv_base}/conversations/{room_uuid}/activities", params=params, timeout=20.0)
                if not resp.ok:
                    raise RuntimeError(f"Webex Native GET activities HTTP {resp.status_code}: {resp.text[:200]}")
                items = (resp.json() or {}).get("items") or []

            pages_fetched += 1
            if not items:
                break

            earliest_on_page: str | None = None
            new_added = 0
            for a in items:
                aid = a.get("id")
                pub = a.get("published")
                if pub and (live_newest_utc is None or pub > live_newest_utc):
                    live_newest_utc = pub
                if pub and (earliest_on_page is None or pub < earliest_on_page):
                    earliest_on_page = pub
                if aid and aid not in seen_ids:
                    seen_ids.add(aid)
                    collected.append(a)
                    new_added += 1

            if since_iso and earliest_on_page and earliest_on_page <= since_iso:
                break
            if new_added == 0 or len(items) < per_page or not earliest_on_page or (max_date and earliest_on_page >= max_date):
                break
            max_date = earliest_on_page

        filtered = [a for a in collected if a.get("verb") in ("post", "share")]
        if since_iso:
            filtered = [a for a in filtered if (a.get("published") or "") >= since_iso]
        if until_iso:
            filtered = [a for a in filtered if (a.get("published") or "") <= until_iso]
        filtered.sort(key=lambda a: a.get("published") or "")

        needed_uris = [u for u in [fallback_kms_url, *(a.get("encryptionKeyUrl") for a in filtered)] if u]
        jwe_vals: list[Any] = []
        for a in filtered:
            o = a.get("object") or {}
            jwe_vals.extend([o.get("displayName"), o.get("content")])
            for f in ((o.get("files") or {}).get("items") or []):
                jwe_vals.extend([f.get("displayName"), f.get("scr")])
        needed_uris.extend(self._extract_jwe_kids(jwe_vals))
        keys = self._ensure_kms_keys(needed_uris)

        formatted: list[dict[str, Any]] = []
        undecrypted_count = 0
        for a in filtered:
            msg_out, had_undec = self._decrypt_native_activity(
                a,
                cluster=cluster,
                fallback_kms_url=fallback_kms_url,
                keys=keys,
            )
            if had_undec:
                undecrypted_count += 1
            formatted.append(msg_out)

        has_in_range = len(formatted) > 0
        if not has_in_range:
            vstatus = "ACTIVITY_METADATA_ONLY"
            vlevel = "activity_metadata_only"
        elif undecrypted_count > 0:
            vstatus = "PARTIAL"
            vlevel = "activity_decrypted"
        else:
            vstatus = "VERIFIED"
            vlevel = "activity_decrypted"

        return {
            "pages_fetched": pages_fetched,
            "live_newest_utc": live_newest_utc,
            "items": formatted,
            "freshness": {
                "source": "webex_web_native",
                "verification_level": vlevel,
                "verification_status": vstatus,
                "has_activities_in_range": has_in_range,
                "mercury_connected": None,
                "kms_error": None if undecrypted_count == 0 else f"{undecrypted_count} activities had missing KMS keys",
                "undecrypted_count": undecrypted_count,
                "store_cached_count": 0,
                "live_newest_utc": live_newest_utc,
                **({"live_newest_vn": _utc_iso_to_vn(live_newest_utc)} if live_newest_utc else {}),
            },
        }

    def _request(
        self,
        method: str,
        url_or_path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 20.0,
        stream: bool = False,
    ) -> requests.Response:
        url = url_or_path if url_or_path.startswith("http") else f"{API_BASE}/{url_or_path.lstrip('/')}"
        token = self.oauth.get_access_token(force_refresh=False)
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        resp = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=timeout,
            stream=stream,
        )
        if resp.status_code == 401:
            if stream:
                resp.close()
            token = self.oauth.get_access_token(force_refresh=True)
            headers["Authorization"] = f"Bearer {token}"
            resp = requests.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=timeout,
                stream=stream,
            )
        return resp

    def _get_json(self, path: str, *, params: dict[str, Any] | None = None, timeout: float = 20.0) -> Any:
        resp = self._request("GET", path, params=params, timeout=timeout)
        if not resp.ok:
            raise RuntimeError(f"Webex REST GET {path} HTTP {resp.status_code}: {resp.text[:240]}")
        return resp.json()

    def _list_raw_rooms(self, limit: int = 200) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit), 1000))
        data = self._get_json("rooms", params={"sortBy": "lastactivity", "max": lim})
        return data.get("items", []) or []

    def _format_room(self, r: dict[str, Any]) -> dict[str, Any]:
        last_act = r.get("lastActivity") or r.get("created")
        ms = _to_epoch_ms(last_act) or 0
        return {
            "id": r["id"],
            "uuid": extract_uuid(r["id"]),
            "displayName": r.get("title") or "",
            "isOneOnOne": r.get("type") == "direct",
            "lastReadableActivityDate": ms,
            "lastReadableVN": _ms_to_vn(ms),
            "url": f"{API_BASE}/messages?roomId={r['id']}",
            "source": "official_rest_api",
            "verification_level": "conversation_metadata_only",
        }

    def resolve_room(self, conversation_id: str = "", room_name: str = "") -> dict[str, Any]:
        cid = (conversation_id or "").strip()
        rname = (room_name or "").strip()
        if not cid and not rname:
            raise ValueError("Provide either conversation_id or room_name.")

        raw_rooms = self._list_raw_rooms(limit=300)
        formatted = [self._format_room(r) for r in raw_rooms]
        if cid:
            cid_uuid = extract_uuid(cid)
            matches = [
                rm
                for rm in formatted
                if rm["id"] == cid or rm["uuid"] == cid_uuid
            ]
            if not matches and not UUID_RE.match(cid):
                # Direct lookup if user provided full Hydra ID outside top 300 rooms
                resp = self._request("GET", f"rooms/{urllib.parse.quote(cid, safe='')}")
                if resp.ok:
                    return self._format_room(resp.json())
        else:
            needle = rname.lower()
            matches = [rm for rm in formatted if needle in rm["displayName"].lower()]

        if not matches:
            raise LookupError(f"Conversation not found for id={cid!r}, room_name={rname!r}")
        matches.sort(key=lambda m: m.get("lastReadableActivityDate") or 0, reverse=True)
        if rname and not cid:
            exact = [m for m in matches if m["displayName"].strip().lower() == rname.lower()]
            if exact:
                return exact[0]
        return matches[0]

    def _get_room_actors(self, room_id: str) -> dict[str, str]:
        now = time.monotonic()
        cached = self._room_actors_cache.get(room_id)
        if cached and now - cached[0] < 120:
            return cached[1]
        actors: dict[str, str] = {}
        try:
            res = self._get_json("memberships", params={"roomId": room_id, "max": 200}, timeout=12.0)
            for m in res.get("items", []) or []:
                name = (m.get("personDisplayName") or "").strip()
                if not name:
                    continue
                if m.get("personId"):
                    actors[m["personId"]] = name
                    self._person_cache[m["personId"]] = name
                if m.get("personEmail"):
                    actors[m["personEmail"].lower()] = name
        except Exception:
            pass
        self._room_actors_cache[room_id] = (now, actors)
        return actors

    def _resolve_actor_name(self, msg: dict[str, Any], room_actors: dict[str, str]) -> str | None:
        pid = msg.get("personId")
        pemail = (msg.get("personEmail") or "").lower()
        if pid and pid in room_actors:
            return room_actors[pid]
        if pemail and pemail in room_actors:
            return room_actors[pemail]
        if pid and pid in self._person_cache:
            return self._person_cache[pid]
        if pid:
            try:
                p = self._get_json(f"people/{urllib.parse.quote(pid, safe='')}", timeout=8.0)
                name = (p.get("displayName") or "").strip()
                if name:
                    self._person_cache[pid] = name
                    return name
            except Exception:
                pass
        return msg.get("personEmail") or None

    def _head_file_meta(self, url: str) -> dict[str, Any]:
        cached = self._file_meta_cache.get(url)
        if cached is not None:
            return cached
        info: dict[str, Any] = {"displayName": None, "mimeType": None, "fileSize": None}
        try:
            r = self._request("HEAD", url, timeout=8.0)
            if r.ok:
                cd = r.headers.get("Content-Disposition")
                ct = r.headers.get("Content-Type")
                cl = r.headers.get("Content-Length")
                info = {
                    "displayName": parse_content_disposition_filename(cd),
                    "mimeType": ct.split(";")[0].strip() if ct else None,
                    "fileSize": int(cl) if cl and cl.isdigit() else None,
                }
        except Exception:
            pass
        if len(self._file_meta_cache) > 500:
            self._file_meta_cache.clear()
        self._file_meta_cache[url] = info
        return info

    def _enrich_files_metadata(self, messages: list[dict[str, Any]], max_probes: int = 25) -> None:
        urls: list[str] = []
        seen: set[str] = set()
        for m in messages:
            for u in m.get("files") or []:
                if u and u not in self._file_meta_cache and u not in seen:
                    seen.add(u)
                    urls.append(u)
                    if len(urls) >= max_probes:
                        break
            if len(urls) >= max_probes:
                break
        if not urls:
            return
        with ThreadPoolExecutor(max_workers=min(6, len(urls))) as ex:
            list(ex.map(self._head_file_meta, urls))

    def _format_rest_message(
        self,
        m: dict[str, Any],
        room_actors: dict[str, str],
        *,
        resolve_actor: bool = True,
    ) -> dict[str, Any]:
        actor_name = (
            self._resolve_actor_name(m, room_actors)
            if resolve_actor
            else (room_actors.get(m.get("personId") or "") or room_actors.get((m.get("personEmail") or "").lower()) or m.get("personEmail"))
        )
        file_urls = m.get("files") or []
        files = []
        for idx, u in enumerate(file_urls):
            meta = self._file_meta_cache.get(u, {})
            files.append(
                {
                    "index": idx,
                    "displayName": meta.get("displayName"),
                    "mimeType": meta.get("mimeType"),
                    "fileSize": meta.get("fileSize"),
                    "hasScr": False,
                    "url": u,
                }
            )
        published = m.get("created")
        return {
            "id": m.get("id"),
            "uuid": extract_uuid(m.get("id") or ""),
            "verb": "share" if files else "post",
            "published_utc": published,
            "published_vn": _utc_iso_to_vn(published),
            "actor_name": actor_name,
            "actor_email": m.get("personEmail"),
            "parent_id": m.get("parentId"),
            "object_type": "comment" if m.get("parentId") else ("content" if files else "note"),
            "text": m.get("text") or "",
            "html": m.get("html") or "",
            "files": files,
        }

    def _fetch_messages_paginated(
        self,
        room_id: str,
        *,
        per_page: int,
        max_pages: int,
        since_iso: str = "",
        until_iso: str = "",
        enrich_files: bool = True,
    ) -> dict[str, Any]:
        if self.oauth.is_webex_native():
            return self._fetch_native_messages_paginated(
                room_id,
                per_page=per_page,
                max_pages=max_pages,
                since_iso=since_iso,
                until_iso=until_iso,
            )
        seen_ids: set[str] = set()
        collected: list[dict[str, Any]] = []
        before_msg: str | None = None
        pages_fetched = 0
        live_newest_utc: str | None = None

        for _ in range(max_pages):
            params: dict[str, Any] = {"roomId": room_id, "max": per_page}
            if before_msg:
                params["beforeMessage"] = before_msg
            data = self._get_json("messages", params=params, timeout=20.0)
            items = data.get("items", []) or []
            pages_fetched += 1
            if not items:
                break

            earliest_on_page: str | None = None
            new_added = 0
            for m in items:
                mid = m.get("id")
                created = m.get("created")
                if created and (live_newest_utc is None or created > live_newest_utc):
                    live_newest_utc = created
                if created and (earliest_on_page is None or created < earliest_on_page):
                    earliest_on_page = created
                if mid and mid not in seen_ids:
                    seen_ids.add(mid)
                    collected.append(m)
                    new_added += 1

            last_id = items[-1].get("id")
            if since_iso and earliest_on_page and earliest_on_page <= since_iso:
                break
            if new_added == 0 or len(items) < per_page or not last_id or last_id == before_msg:
                break
            before_msg = last_id

        filtered = collected
        if since_iso:
            filtered = [m for m in filtered if (m.get("created") or "") >= since_iso]
        if until_iso:
            filtered = [m for m in filtered if (m.get("created") or "") <= until_iso]
        filtered.sort(key=lambda m: m.get("created") or "")

        if enrich_files and filtered:
            self._enrich_files_metadata(filtered)
        room_actors = self._get_room_actors(room_id)
        formatted = [self._format_rest_message(m, room_actors) for m in filtered]

        has_in_range = len(formatted) > 0
        return {
            "pages_fetched": pages_fetched,
            "live_newest_utc": live_newest_utc,
            "items": formatted,
            "freshness": {
                "source": "official_rest_api",
                "verification_level": "activity_decrypted" if has_in_range else "activity_metadata_only",
                "verification_status": "VERIFIED" if has_in_range else "ACTIVITY_METADATA_ONLY",
                "has_activities_in_range": has_in_range,
                "mercury_connected": None,
                "kms_error": None,
                "undecrypted_count": 0,
                "store_cached_count": 0,
                "live_newest_utc": live_newest_utc,
                **({"live_newest_vn": _utc_iso_to_vn(live_newest_utc)} if live_newest_utc else {}),
            },
        }

    def _lookup_message_by_id_or_uuid(
        self,
        raw_id: str,
        preferred_room_id: str = "",
    ) -> dict[str, Any] | None:
        rid = (raw_id or "").strip()
        if not rid:
            return None
        candidates: list[str] = []
        if not UUID_RE.match(rid):
            candidates.append(rid)
        else:
            pref_cluster = extract_cluster(preferred_room_id) if preferred_room_id else None
            clusters = [c for c in (pref_cluster, "urn:TEAM:us-west-2_r", "us") if c]
            seen_c: set[str] = set()
            for cl in clusters:
                if cl not in seen_c:
                    seen_c.add(cl)
                    candidates.append(encode_hydra_id(cl, "MESSAGE", rid))

        for cand in candidates:
            resp = self._request("GET", f"messages/{urllib.parse.quote(cand, safe='')}", timeout=12.0)
            if resp.ok:
                return resp.json()
            if resp.status_code not in (400, 404):
                raise RuntimeError(f"Webex REST GET messages/{cand[:24]} HTTP {resp.status_code}: {resp.text[:200]}")
        return None

    # ---- Public MCP-compatible methods ----

    def status(self, cdp_url: str = "") -> dict[str, Any]:
        me_raw = self._get_json("people/me", timeout=15.0)
        rooms = self._list_raw_rooms(limit=100)
        return {
            "cdp_url": cdp_url,
            "transport": "official_oauth_rest",
            "chrome_cdp_required": False,
            "ws_connected": False,
            "rest_connected": True,
            "page_url": API_BASE,
            "page_title": "Webex Official REST API (OAuth2)",
            "hasSdk": True,
            "hasStore": False,
            "convoCount": len(rooms),
            "activeConversationId": None,
            "mercury": {"connected": None, "note": "Not required for official Webex REST API"},
            "oauth": self.oauth.get_health(),
            "me": {
                "id": me_raw.get("id"),
                "displayName": me_raw.get("displayName"),
                "emails": me_raw.get("emails") or [],
            },
        }

    def list_spaces(self, search: str = "", limit: int = 50, refresh: bool = False) -> dict[str, Any]:
        lim = max(1, min(int(limit), 300))
        raw_rooms = self._list_raw_rooms(limit=max(lim, 200))
        items = [self._format_room(r) for r in raw_rooms]
        q = (search or "").strip().lower()
        if q:
            items = [
                c
                for c in items
                if q in c["displayName"].lower() or q in c["id"].lower() or q in c["uuid"].lower()
            ]
        items.sort(key=lambda c: c.get("lastReadableActivityDate") or 0, reverse=True)
        return {
            "source": "official_rest_api",
            "refresh_error": None,
            "total": len(items),
            "verification_level": "conversation_metadata_only",
            "verification_status": "CONVERSATION_METADATA_ONLY",
            "items": items[:lim],
        }

    def get_messages(
        self,
        room_name: str = "",
        conversation_id: str = "",
        limit: int = 30,
        max_pages: int = 5,
        since_date_vn: str = "",
        until_date_vn: str = "",
        include_reactions: bool = False,
    ) -> dict[str, Any]:
        convo = self.resolve_room(conversation_id=conversation_id, room_name=room_name)
        per_page = max(1, min(int(limit), 100))
        pages_cap = max(1, min(int(max_pages), 20))
        since_dt = _parse_vn_date_bound(since_date_vn, end_of_day=False)
        until_dt = _parse_vn_date_bound(until_date_vn, end_of_day=True)
        since_iso = since_dt.isoformat().replace("+00:00", "Z") if since_dt else ""
        until_iso = until_dt.isoformat().replace("+00:00", "Z") if until_dt else ""

        res = self._fetch_messages_paginated(
            convo["id"],
            per_page=per_page,
            max_pages=pages_cap,
            since_iso=since_iso,
            until_iso=until_iso,
            enrich_files=True,
        )
        return {
            "conversation": {
                "id": convo["id"],
                "uuid": convo["uuid"],
                "displayName": convo["displayName"],
                "isOneOnOne": convo["isOneOnOne"],
                "url": convo["url"],
            },
            "pages_fetched": res["pages_fetched"],
            "count": len(res["items"]),
            "freshness": res["freshness"],
            "messages": res["items"],
        }

    def recent_updates(
        self,
        since_date_vn: str = "",
        room_filter: str = "",
        max_rooms: int = 15,
        limit_per_room: int = 20,
        include_reactions: bool = False,
    ) -> dict[str, Any]:
        if not (since_date_vn or "").strip():
            since_date_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d")
        since_dt = _parse_vn_date_bound(since_date_vn, end_of_day=False)
        since_ms = int(since_dt.timestamp() * 1000) if since_dt else 0
        since_iso = since_dt.isoformat().replace("+00:00", "Z") if since_dt else ""

        rooms_cap = max(1, min(int(max_rooms), 30))
        per_room = max(1, min(int(limit_per_room), 100))
        rfilter = (room_filter or "").strip().lower()

        raw_rooms = self._list_raw_rooms(limit=200)
        pool = [self._format_room(r) for r in raw_rooms]
        if rfilter:
            pool = [c for c in pool if rfilter in (c.get("displayName") or "").lower()]
        pool.sort(key=lambda c: c.get("lastReadableActivityDate") or 0, reverse=True)

        active_candidates = [c for c in pool if (c.get("lastReadableActivityDate") or 0) >= since_ms]
        candidates = active_candidates[:rooms_cap]
        skipped_older = len(pool) - len(active_candidates)
        truncated = [c.get("displayName") or c["id"] for c in active_candidates[rooms_cap:]]

        def _fetch_one(c: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
            try:
                res = self._fetch_messages_paginated(
                    c["id"],
                    per_page=per_room,
                    max_pages=1,
                    since_iso=since_iso,
                    until_iso="",
                    enrich_files=True,
                )
                return c, res, None
            except Exception as exc:
                return c, None, str(exc)

        results: list[tuple[dict[str, Any], dict[str, Any] | None, str | None]] = []
        if candidates:
            with ThreadPoolExecutor(max_workers=min(5, len(candidates))) as ex:
                results = list(ex.map(_fetch_one, candidates))

        verified_rooms: list[str] = []
        activity_metadata_only_rooms: list[str] = []
        partial_rooms: list[dict[str, Any]] = []
        blocked_rooms: list[dict[str, Any]] = []
        formatted_rooms: list[dict[str, Any]] = []

        for c, res, err in results:
            cname = c.get("displayName") or c["id"]
            if err or res is None:
                blocked_rooms.append({"displayName": cname, "error": err or "Unknown error"})
                formatted_rooms.append(
                    {
                        "id": c["id"],
                        "uuid": c["uuid"],
                        "displayName": c["displayName"],
                        "isOneOnOne": c["isOneOnOne"],
                        "lastReadableVN": c["lastReadableVN"],
                        "source": "error",
                        "verification_level": "none",
                        "verification_status": "BLOCKED",
                        "count": 0,
                        "messages": [],
                    }
                )
                continue

            items = res["items"]
            if not items:
                activity_metadata_only_rooms.append(cname)
                continue

            vstatus = (res.get("freshness") or {}).get("verification_status") or "VERIFIED"
            vlevel = (res.get("freshness") or {}).get("verification_level") or "activity_decrypted"
            src_name = (res.get("freshness") or {}).get("source") or "official_rest_api"
            if vstatus == "PARTIAL":
                partial_rooms.append({"displayName": cname, "undecrypted_count": (res.get("freshness") or {}).get("undecrypted_count", 0)})
            else:
                verified_rooms.append(cname)
            formatted_rooms.append(
                {
                    "id": c["id"],
                    "uuid": c["uuid"],
                    "displayName": c["displayName"],
                    "isOneOnOne": c["isOneOnOne"],
                    "lastReadableVN": c["lastReadableVN"],
                    "source": src_name,
                    "verification_level": vlevel,
                    "verification_status": vstatus,
                    "count": len(items),
                    "messages": items,
                }
            )

        return {
            "since_date_vn": since_date_vn,
            "rooms_matched": len(formatted_rooms),
            "freshness": {
                "space_list_source": "official_rest_api",
                "space_list_refresh_error": None,
                "mercury_connected": None,
                "total_known_spaces": len(pool),
                "candidates_checked": len(candidates),
                "skipped_older_rooms_count": skipped_older,
                "skipped_older_rooms_verification_status": "CONVERSATION_METADATA_ONLY",
                "conversation_metadata_only_rooms_count": skipped_older,
                "truncated_candidates": truncated,
                "verified_rooms": verified_rooms,
                "activity_metadata_only_rooms": activity_metadata_only_rooms,
                "partial_rooms": partial_rooms,
                "blocked_rooms": blocked_rooms,
            },
            "rooms": formatted_rooms,
        }

    def search_messages(
        self,
        query: str,
        room_name: str = "",
        conversation_id: str = "",
        max_rooms: int = 8,
        limit_per_room: int = 40,
        max_pages: int = 3,
    ) -> dict[str, Any]:
        q = (query or "").strip().lower()
        if not q:
            raise ValueError("Search query must not be empty.")
        rooms_cap = max(1, min(int(max_rooms), 20))
        per_room = max(1, min(int(limit_per_room), 100))
        pages_cap = max(1, min(int(max_pages), 10))

        if (conversation_id or "").strip() or (room_name or "").strip():
            targets = [self.resolve_room(conversation_id=conversation_id, room_name=room_name)]
            per_target_pages = pages_cap
        else:
            raw_rooms = self._list_raw_rooms(limit=200)
            targets = [self._format_room(r) for r in raw_rooms][:rooms_cap]
            per_target_pages = 1

        hits: list[dict[str, Any]] = []
        verified_rooms: list[str] = []
        activity_metadata_only_rooms: list[str] = []
        partial_rooms: list[str] = []
        blocked_rooms: list[str] = []

        def _scan_room(c: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
            try:
                res = self._fetch_messages_paginated(
                    c["id"],
                    per_page=per_room,
                    max_pages=per_target_pages,
                    enrich_files=True,
                )
                return c, res, None
            except Exception as exc:
                return c, None, str(exc)

        with ThreadPoolExecutor(max_workers=min(5, max(1, len(targets)))) as ex:
            scanned = list(ex.map(_scan_room, targets))

        for c, res, err in scanned:
            cname = c.get("displayName") or c["id"]
            if err or res is None:
                blocked_rooms.append(cname)
                continue
            vstatus = res["freshness"]["verification_status"]
            if vstatus == "VERIFIED":
                verified_rooms.append(cname)
            elif vstatus == "ACTIVITY_METADATA_ONLY":
                activity_metadata_only_rooms.append(cname)
            elif vstatus == "PARTIAL":
                partial_rooms.append(cname)

            for m in res["items"]:
                text = (m.get("text") or "").lower()
                file_str = " ".join((f.get("displayName") or "") for f in (m.get("files") or [])).lower()
                actor = (m.get("actor_name") or "").lower()
                email = (m.get("actor_email") or "").lower()
                if q in text or q in file_str or q in actor or q in email:
                    hits.append({"room_id": c["id"], "room_name": c["displayName"], **m})

        hits.sort(key=lambda h: h.get("published_utc") or "", reverse=True)
        return {
            "query": query,
            "count": len(hits),
            "freshness": {
                "source": "official_rest_api",
                "verified_rooms": verified_rooms,
                "activity_metadata_only_rooms": activity_metadata_only_rooms,
                "partial_rooms": partial_rooms,
                "blocked_rooms": blocked_rooms,
            },
            "hits": hits,
        }

    def _lookup_native_activity(self, raw_id: str, preferred_room_id: str = "") -> dict[str, Any] | None:
        act_uuid = extract_uuid(raw_id)
        if not act_uuid:
            return None
        primary_cluster = extract_cluster(raw_id) or extract_cluster(preferred_room_id)
        bases: list[str] = [self._conv_base(primary_cluster)]
        if UUID_RE.match((raw_id or "").strip()) or not extract_cluster(raw_id):
            for fallback_cl in ("us", None):
                b = self._conv_base(fallback_cl)
                if b not in bases:
                    bases.append(b)
        for base in bases:
            resp = self._native_request(
                "GET",
                f"{base}/activities/{urllib.parse.quote(act_uuid, safe='')}",
                params={"uuidEntryFormat": "true"},
                timeout=15.0,
            )
            if resp.ok:
                return resp.json()
            if resp.status_code not in (400, 404):
                raise RuntimeError(f"Webex Native GET activity/{act_uuid} HTTP {resp.status_code}: {resp.text[:200]}")
        return None

    def _get_thread_native(self, convo: dict[str, Any], parent_id: str) -> dict[str, Any]:
        req_id = (parent_id or "").strip()
        req_act = self._lookup_native_activity(req_id, preferred_room_id=convo["id"])
        if not req_act:
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": req_id,
                "parent_verified": False,
                "verification_level": "none",
                "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                "note": "Parent activity ID was not found in this conversation.",
                "error": "Message not found",
                "count": 0,
                "replies": [],
            }

        target_uuid = extract_uuid(((req_act.get("target") or {}).get("id")) or "")
        if target_uuid and target_uuid != convo["uuid"]:
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": req_id,
                "parent_verified": False,
                "verification_level": "none",
                "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                "note": "Parent activity ID belongs to a different conversation.",
                "error": f"Activity belongs to a different conversation: {target_uuid}",
                "count": 0,
                "replies": [],
            }

        cluster = extract_cluster(convo["id"]) or "urn:TEAM:us-west-2_r"
        conv_base = self._conv_base(cluster)
        req_parent_raw = (req_act.get("parent") or {}).get("id")
        root_uuid = extract_uuid(req_parent_raw or req_act.get("id") or req_id)
        resolved_parent_id = encode_hydra_id(cluster, "MESSAGE", root_uuid) if UUID_RE.match(root_uuid) else root_uuid
        if req_parent_raw:
            root_act = self._lookup_native_activity(root_uuid, preferred_room_id=convo["id"])
            root_target = extract_uuid(((root_act or {}).get("target") or {}).get("id") or "")
            if not root_act or (root_target and root_target != convo["uuid"]):
                return {
                    "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                    "parent_id": parent_id,
                    "resolved_parent_id": resolved_parent_id,
                    "parent_verified": False,
                    "verification_level": "none",
                    "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                    "note": "Resolved root parent activity ID was not found in this conversation.",
                    "error": "Root parent message not found",
                    "count": 0,
                    "replies": [],
                }

        raw_replies: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        next_url: str | None = f"{conv_base}/conversations/{convo['uuid']}/parents/{root_uuid}"
        next_params: dict[str, Any] | None = {"activityType": "reply", "limit": 10, "uuidEntryFormat": "true"}
        for _ in range(20):
            if not next_url:
                break
            resp = self._native_request("GET", next_url, params=next_params, timeout=20.0)
            if resp.status_code == 404:
                # Webex conversation service returns 404 when a verified message has 0 child replies
                break
            if not resp.ok:
                raise RuntimeError(f"Webex Native GET thread replies HTTP {resp.status_code}: {resp.text[:200]}")
            for a in (resp.json() or {}).get("items") or []:
                aid = a.get("id")
                if a.get("verb") in ("post", "share") and aid and aid not in seen_ids:
                    seen_ids.add(aid)
                    raw_replies.append(a)
            link_hdr = resp.headers.get("Link") or ""
            m_next = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', link_hdr, re.IGNORECASE)
            next_url = m_next.group(1) if m_next else None
            next_params = None

        raw_replies.sort(key=lambda a: a.get("published") or "")

        if not raw_replies:
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": resolved_parent_id,
                "parent_verified": True,
                "verification_level": "activity_metadata_only",
                "verification_status": "VERIFIED_EMPTY_THREAD",
                "count": 0,
                "note": (
                    "Resolved child reply ID to verified root parent_id; 0 replies returned."
                    if extract_uuid(req_id) != root_uuid
                    else "Parent activity verified in conversation with 0 thread replies."
                ),
                "replies": [],
            }

        jwe_vals: list[Any] = []
        kms_urls = [u for u in (a.get("encryptionKeyUrl") for a in raw_replies) if u]
        for a in raw_replies:
            o = a.get("object") or {}
            jwe_vals.extend([o.get("displayName"), o.get("content")])
            for f in ((o.get("files") or {}).get("items") or []):
                jwe_vals.extend([f.get("displayName"), f.get("scr")])
        kms_urls.extend(self._extract_jwe_kids(jwe_vals))
        keys = self._ensure_kms_keys(kms_urls)

        formatted: list[dict[str, Any]] = []
        undecrypted = 0
        for a in raw_replies:
            msg_out, had_undec = self._decrypt_native_activity(
                a,
                cluster=cluster,
                fallback_kms_url=a.get("encryptionKeyUrl"),
                keys=keys,
            )
            if had_undec:
                undecrypted += 1
            formatted.append(msg_out)

        out: dict[str, Any] = {
            "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
            "parent_id": parent_id,
            "resolved_parent_id": resolved_parent_id,
            "parent_verified": True,
            "verification_level": "activity_decrypted",
            "verification_status": "VERIFIED" if undecrypted == 0 else "PARTIAL",
            "count": len(formatted),
            "replies": formatted,
        }
        if extract_uuid(req_id) != root_uuid:
            out["note"] = "Resolved child reply ID to root parent_id"
        return out

    def get_thread(
        self,
        parent_id: str,
        room_name: str = "",
        conversation_id: str = "",
        include_reactions: bool = False,
    ) -> dict[str, Any]:
        convo = self.resolve_room(conversation_id=conversation_id, room_name=room_name)
        req_id = (parent_id or "").strip()
        if not req_id:
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": parent_id,
                "parent_verified": False,
                "verification_level": "none",
                "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                "note": "Empty activity ID.",
                "error": "Empty activity ID",
                "count": 0,
                "replies": [],
            }
        if self.oauth.is_webex_native():
            return self._get_thread_native(convo, req_id)

        req_msg = self._lookup_message_by_id_or_uuid(req_id, preferred_room_id=convo["id"])
        if not req_msg:
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": req_id,
                "parent_verified": False,
                "verification_level": "none",
                "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                "note": "Parent activity ID was not found in this conversation.",
                "error": "Message not found",
                "count": 0,
                "replies": [],
            }

        if req_msg.get("roomId") and extract_uuid(req_msg["roomId"]) != convo["uuid"]:
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": req_id,
                "parent_verified": False,
                "verification_level": "none",
                "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                "note": "Parent activity ID belongs to a different conversation.",
                "error": f"Activity belongs to a different conversation: {req_msg.get('roomId')}",
                "count": 0,
                "replies": [],
            }

        resolved_parent_id = req_msg.get("parentId") or req_msg["id"]
        root_msg = req_msg
        if resolved_parent_id != req_msg["id"]:
            root_msg = self._lookup_message_by_id_or_uuid(resolved_parent_id, preferred_room_id=convo["id"])
            if not root_msg or (root_msg.get("roomId") and extract_uuid(root_msg["roomId"]) != convo["uuid"]):
                return {
                    "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                    "parent_id": parent_id,
                    "resolved_parent_id": resolved_parent_id,
                    "parent_verified": False,
                    "verification_level": "none",
                    "verification_status": "NOT_FOUND_OR_INVALID_PARENT_ID",
                    "note": "Resolved root parent activity ID was not found in this conversation.",
                    "error": "Root parent message not found",
                    "count": 0,
                    "replies": [],
                }

        root_created = root_msg.get("created") or ""
        root_uuid = extract_uuid(resolved_parent_id)
        # Paginate backward from newest until passing root_created (replies always happen >= root_created)
        raw_replies: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        before_msg: str | None = None
        reached_root = False
        max_scan_pages = 15
        for _ in range(max_scan_pages):
            params: dict[str, Any] = {"roomId": convo["id"], "max": 100}
            if before_msg:
                params["beforeMessage"] = before_msg
            data = self._get_json("messages", params=params, timeout=20.0)
            items = data.get("items", []) or []
            if not items:
                reached_root = True
                break
            earliest: str | None = None
            for m in items:
                mid = m.get("id")
                cr = m.get("created") or ""
                if cr and (earliest is None or cr < earliest):
                    earliest = cr
                pid = m.get("parentId")
                if pid and (pid == resolved_parent_id or extract_uuid(pid) == root_uuid):
                    if mid and mid not in seen_ids:
                        seen_ids.add(mid)
                        raw_replies.append(m)
            if root_created and earliest and earliest <= root_created:
                reached_root = True
                break
            last_id = items[-1].get("id")
            if len(items) < 100 or not last_id or last_id == before_msg:
                reached_root = True
                break
            before_msg = last_id

        raw_replies.sort(key=lambda m: m.get("created") or "")
        if raw_replies:
            self._enrich_files_metadata(raw_replies)
        room_actors = self._get_room_actors(convo["id"])
        formatted = [self._format_rest_message(m, room_actors) for m in raw_replies]

        if not formatted:
            status = "VERIFIED_EMPTY_THREAD" if reached_root else "PARTIAL"
            return {
                "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
                "parent_id": parent_id,
                "resolved_parent_id": resolved_parent_id,
                "parent_verified": True,
                "verification_level": "activity_metadata_only",
                "verification_status": status,
                "count": 0,
                "note": (
                    "Resolved child reply ID to verified root parent_id; 0 replies returned."
                    if resolved_parent_id != req_id
                    else "Parent activity verified in conversation with 0 thread replies."
                )
                if reached_root
                else "Parent verified, but room scan cap was reached before reaching root timestamp.",
                "replies": [],
            }

        out: dict[str, Any] = {
            "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
            "parent_id": parent_id,
            "resolved_parent_id": resolved_parent_id,
            "parent_verified": True,
            "verification_level": "activity_decrypted",
            "verification_status": "VERIFIED" if reached_root else "PARTIAL",
            "count": len(formatted),
            "replies": formatted,
        }
        if resolved_parent_id != req_id:
            out["note"] = "Resolved child reply ID to root parent_id"
        return out

    def _download_attachment_native(
        self,
        activity_id: str,
        *,
        room_name: str = "",
        conversation_id: str = "",
        file_index: int = 0,
        output_dir: str = "",
        default_download_dir: Path | None = None,
    ) -> dict[str, Any]:
        convo: dict[str, Any] | None = None
        if (conversation_id or "").strip() or (room_name or "").strip():
            convo = self.resolve_room(conversation_id=conversation_id, room_name=room_name)

        act = self._lookup_native_activity(activity_id, preferred_room_id=convo["id"] if convo else "")
        if not act:
            raise RuntimeError(f"Activity not found: {activity_id}")
        act_room_uuid = extract_uuid(((act.get("target") or {}).get("id")) or "")
        if convo and act_room_uuid and act_room_uuid != convo["uuid"]:
            raise RuntimeError(f"Activity {activity_id} does not belong to conversation {convo['displayName']}")
        if convo is None:
            convo = self.resolve_room(conversation_id=act_room_uuid)

        files = (((act.get("object") or {}).get("files") or {}).get("items")) or []
        idx = int(file_index)
        if idx < 0 or idx >= len(files):
            raise RuntimeError(f"file_index out of range ({idx}), total files: {len(files)}")
        fitem = files[idx]

        act_kms_url = act.get("encryptionKeyUrl") or None
        kms_candidates = [u for u in [act_kms_url, *self._extract_jwe_kids([fitem.get("displayName"), fitem.get("scr")])] if u]
        keys = self._ensure_kms_keys(kms_candidates)

        raw_name = fitem.get("displayName") or ""
        display_name = (
            decrypt_jwe_compact(raw_name, keys, fallback_key_uri=act_kms_url) if is_compact_jwe(raw_name) else raw_name
        ) or f"attachment_{extract_uuid(activity_id)}"

        scr_raw = fitem.get("scr")
        if isinstance(scr_raw, str) and is_compact_jwe(scr_raw):
            scr_json = decrypt_jwe_compact(scr_raw, keys, fallback_key_uri=act_kms_url)
            if not scr_json:
                raise RuntimeError("Could not decrypt attachment SCR metadata (missing KMS key).")
            scr = json.loads(scr_json)
        elif isinstance(scr_raw, dict):
            scr = scr_raw
        else:
            scr = {}

        dl_url = scr.get("loc") or fitem.get("url")
        if not dl_url:
            raise RuntimeError("Attachment metadata has no download URL.")
        resp = self._native_request("GET", dl_url, timeout=60.0)
        if not resp.ok:
            raise RuntimeError(f"Attachment download HTTP {resp.status_code}")

        raw_bytes = decrypt_scr_bytes(resp.content, scr) if scr.get("key") and scr.get("iv") else resp.content
        target_dir = Path(output_dir).expanduser() if (output_dir or "").strip() else (default_download_dir or Path.cwd())
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_name = _sanitize_filename(display_name)
        prefix = extract_uuid(act.get("id") or activity_id)[:8] or _sanitize_filename(activity_id)[:8]
        dest_path = target_dir / f"{prefix}_{safe_name}"
        dest_path.write_bytes(raw_bytes)
        return {
            "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
            "activity_id": activity_id,
            "displayName": display_name,
            "mimeType": fitem.get("mimeType") or "application/octet-stream",
            "sizeBytes": len(raw_bytes),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "path": str(dest_path),
            "transport": "webex_web_native",
        }

    def download_attachment(
        self,
        activity_id: str,
        room_name: str = "",
        conversation_id: str = "",
        file_index: int = 0,
        output_dir: str = "",
        default_download_dir: Path | None = None,
    ) -> dict[str, Any]:
        if self.oauth.is_webex_native():
            return self._download_attachment_native(
                activity_id,
                room_name=room_name,
                conversation_id=conversation_id,
                file_index=file_index,
                output_dir=output_dir,
                default_download_dir=default_download_dir,
            )
        convo: dict[str, Any] | None = None
        if (conversation_id or "").strip() or (room_name or "").strip():
            convo = self.resolve_room(conversation_id=conversation_id, room_name=room_name)

        msg = self._lookup_message_by_id_or_uuid(
            activity_id,
            preferred_room_id=convo["id"] if convo else "",
        )
        if not msg:
            raise RuntimeError(f"Activity not found: {activity_id}")
        if convo and msg.get("roomId") and extract_uuid(msg["roomId"]) != convo["uuid"]:
            raise RuntimeError(f"Activity {activity_id} does not belong to conversation {convo['displayName']}")
        if convo is None:
            convo = self.resolve_room(conversation_id=msg.get("roomId") or "")

        files = msg.get("files") or []
        idx = int(file_index)
        if idx < 0 or idx >= len(files):
            raise RuntimeError(f"file_index out of range ({idx}), total files: {len(files)}")

        file_url = files[idx]
        resp = self._request("GET", file_url, timeout=60.0)
        if not resp.ok:
            raise RuntimeError(f"Attachment download HTTP {resp.status_code}")

        raw_bytes = resp.content
        cd_name = parse_content_disposition_filename(resp.headers.get("Content-Disposition"))
        mime = (resp.headers.get("Content-Type") or "application/octet-stream").split(";")[0].strip()
        display_name = cd_name or f"attachment_{extract_uuid(activity_id)}"

        target_dir = Path(output_dir).expanduser() if (output_dir or "").strip() else (default_download_dir or Path.cwd())
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_name = _sanitize_filename(display_name)
        prefix = extract_uuid(msg.get("id") or activity_id)[:8] or _sanitize_filename(activity_id)[:8]
        dest_path = target_dir / f"{prefix}_{safe_name}"
        dest_path.write_bytes(raw_bytes)
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        return {
            "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
            "activity_id": activity_id,
            "displayName": display_name,
            "mimeType": mime,
            "sizeBytes": len(raw_bytes),
            "sha256": sha256,
            "path": str(dest_path),
            "transport": "official_rest_api",
        }

    def _format_native_posted(
        self,
        convo: dict[str, Any],
        posted: dict[str, Any],
        *,
        client_temp_id: str,
        deduplicated: bool = False,
        recovered_after_retry: bool = False,
    ) -> dict[str, Any]:
        cluster = extract_cluster(convo["id"]) or "urn:TEAM:us-west-2_r"
        posted_uuid = extract_uuid(posted.get("id") or "")
        posted_id = encode_hydra_id(cluster, "MESSAGE", posted_uuid) if UUID_RE.match(posted_uuid) else posted.get("id")
        out: dict[str, Any] = {
            "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
            "posted_id": posted_id,
            "published_utc": posted.get("published"),
            "published_vn": _utc_iso_to_vn(posted.get("published")),
            "client_temp_id": client_temp_id,
            "deduplicated": deduplicated,
            "transport": "webex_web_native",
        }
        if recovered_after_retry:
            out["recovered_after_retry"] = True
        return out

    def _find_native_activity_by_client_temp_id(
        self,
        convo_url: str,
        client_temp_id: str,
        *,
        limit: int = 10,
    ) -> dict[str, Any] | None:
        if not client_temp_id:
            return None
        try:
            resp = self._native_request(
                "GET",
                convo_url,
                params={"activitiesLimit": max(1, int(limit)), "uuidEntryFormat": "true"},
                timeout=15.0,
            )
            if not resp.ok:
                return None
            items = ((resp.json() or {}).get("activities") or {}).get("items") or []
            for act in reversed(items):
                if act.get("clientTempId") == client_temp_id:
                    return act
        except Exception:
            return None
        return None

    def _send_message_native(
        self,
        text: str,
        convo: dict[str, Any],
        *,
        parent_id: str = "",
        client_temp_id: str = "",
    ) -> dict[str, Any]:
        explicit_cid = (client_temp_id or "").strip()
        parent = (parent_id or "").strip()
        fp_key = (convo["uuid"], parent, text.strip())

        with self._send_lock:
            if explicit_cid:
                cached = self._sent_idempotency_cache.get((convo["uuid"], explicit_cid))
                if cached is not None:
                    return {**cached, "deduplicated": True}
            elif self._send_dedupe_window_seconds > 0:
                fp_entry = self._sent_fingerprint_cache.get(fp_key)
                if fp_entry is not None and (time.monotonic() - fp_entry[0]) <= self._send_dedupe_window_seconds:
                    return {**fp_entry[1], "deduplicated": True}

            conv_base = self._conv_base(extract_cluster(convo["id"]))
            c_resp = self._native_request(
                "GET",
                f"{conv_base}/conversations/{convo['uuid']}",
                params={"activitiesLimit": 10 if explicit_cid else 0, "uuidEntryFormat": "true"},
                timeout=15.0,
            )
            if not c_resp.ok:
                raise RuntimeError(f"Webex Native GET conversation HTTP {c_resp.status_code}")
            cj = c_resp.json()
            convo_url = (cj.get("url") or f"{conv_base}/conversations/{convo['uuid']}").rstrip("/")

            # Server-side idempotency check for explicit client_temp_id (survives cold restarts)
            if explicit_cid:
                for act in reversed(((cj.get("activities") or {}).get("items") or [])):
                    if act.get("clientTempId") == explicit_cid:
                        res = self._format_native_posted(
                            convo,
                            act,
                            client_temp_id=explicit_cid,
                            deduplicated=True,
                        )
                        self._sent_idempotency_cache[(convo["uuid"], explicit_cid)] = dict(res)
                        return res

            kms_url = cj.get("defaultActivityEncryptionKeyUrl") or cj.get("encryptionKeyUrl")

            display_text = text
            if kms_url:
                keys = self._ensure_kms_keys([kms_url])
                jwk = keys.get(kms_url)
                if not jwk:
                    raise RuntimeError(f"Missing KMS key for encrypted conversation: {kms_url}")
                display_text = encrypt_jwe_compact(text, kms_url, jwk)

            me_uuid = self.oauth.get_me_uuid() or extract_uuid(self._get_json("people/me", timeout=10.0).get("id") or "")
            target_obj: dict[str, Any] = {"id": convo["uuid"], "url": convo_url, "objectType": "conversation"}
            if kms_url:
                target_obj["defaultActivityEncryptionKeyUrl"] = kms_url

            cid = explicit_cid or str(uuid.uuid4())
            payload: dict[str, Any] = {
                "verb": "post",
                "objectType": "activity",
                "clientTempId": cid,
                "actor": {"objectType": "person", "id": me_uuid},
                "target": target_obj,
                "object": {"objectType": "comment", "displayName": display_text},
            }
            if kms_url:
                payload["encryptionKeyUrl"] = kms_url

            if parent:
                pact = self._lookup_native_activity(parent, preferred_room_id=convo["id"])
                if not pact:
                    raise RuntimeError(f"Parent activity not found: {parent}")
                root_uuid = extract_uuid((pact.get("parent") or {}).get("id") or pact["id"])
                payload["parent"] = {"id": root_uuid, "type": "reply"}

            resp: requests.Response | None = None
            last_exc: Exception | None = None
            for attempt in (1, 2):
                last_exc = None
                try:
                    resp = self._native_request(
                        "POST",
                        f"{convo_url}/activities",
                        params={"personRefresh": "true"},
                        json_body=payload,
                        timeout=20.0,
                    )
                except requests.RequestException as exc:
                    last_exc = exc
                    resp = None

                is_transient = last_exc is not None or (resp is not None and resp.status_code in (500, 502, 503, 504))
                if is_transient:
                    # Verify on server whether the first POST actually landed before any retry
                    existing = self._find_native_activity_by_client_temp_id(convo_url, cid)
                    if existing is not None:
                        recovered = self._format_native_posted(
                            convo,
                            existing,
                            client_temp_id=cid,
                            deduplicated=True,
                            recovered_after_retry=True,
                        )
                        self._sent_idempotency_cache[(convo["uuid"], cid)] = dict(recovered)
                        if not explicit_cid:
                            self._sent_fingerprint_cache[fp_key] = (time.monotonic(), dict(recovered))
                        return recovered
                    if attempt == 1:
                        continue
                    if last_exc is not None:
                        raise RuntimeError(f"Webex Native POST activity failed after retry: {last_exc}") from last_exc
                    raise RuntimeError(f"Webex Native POST activity HTTP {resp.status_code}: {resp.text[:240]}")
                break

            if resp is None or not resp.ok:
                status = resp.status_code if resp is not None else "unknown"
                body_snip = resp.text[:240] if resp is not None else ""
                raise RuntimeError(f"Webex Native POST activity HTTP {status}: {body_snip}")

            posted = resp.json()
            result = self._format_native_posted(
                convo,
                posted,
                client_temp_id=cid,
                deduplicated=False,
            )
            self._sent_idempotency_cache[(convo["uuid"], cid)] = dict(result)
            if not explicit_cid:
                self._sent_fingerprint_cache[fp_key] = (time.monotonic(), dict(result))
            return result

    def send_message(
        self,
        text: str,
        room_name: str = "",
        conversation_id: str = "",
        parent_id: str = "",
        *,
        client_temp_id: str = "",
    ) -> dict[str, Any]:
        if not (text or "").strip():
            raise ValueError("Message text must not be empty.")
        convo = self.resolve_room(conversation_id=conversation_id, room_name=room_name)
        if self.oauth.is_webex_native():
            return self._send_message_native(
                text,
                convo,
                parent_id=parent_id,
                client_temp_id=client_temp_id,
            )
        body: dict[str, Any] = {"roomId": convo["id"], "text": text}
        parent = (parent_id or "").strip()
        if parent:
            pmsg = self._lookup_message_by_id_or_uuid(parent, preferred_room_id=convo["id"])
            if not pmsg:
                raise RuntimeError(f"Parent activity not found: {parent}")
            body["parentId"] = pmsg.get("parentId") or pmsg["id"]
        resp = self._request("POST", "messages", json_body=body, timeout=20.0)
        if not resp.ok:
            raise RuntimeError(f"Webex REST POST messages HTTP {resp.status_code}: {resp.text[:240]}")
        posted = resp.json()
        return {
            "conversation": {"id": convo["id"], "displayName": convo["displayName"]},
            "posted_id": posted.get("id"),
            "published_utc": posted.get("created"),
            "published_vn": _utc_iso_to_vn(posted.get("created")),
            "transport": "official_rest_api",
        }

    def list_scheduled_meetings(self, days_back: int = 1, days_ahead: int = 14) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        frm = (now - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
        to = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")
        data = self._get_json("meetings", params={"from": frm, "to": to, "max": 50}, timeout=15.0)
        items = data.get("items", []) or []
        out = []
        for m in items:
            out.append(
                {
                    "id": m.get("id"),
                    "convo_id": None,
                    "room_name": m.get("title"),
                    "type": m.get("meetingType"),
                    "state": m.get("state"),
                    "meeting_state": m.get("state"),
                    "is_joined": False,
                    "moderator": bool(m.get("hostEmail")),
                    "owner_id": m.get("hostUserId"),
                    "host_name": m.get("hostDisplayName"),
                    "host_id": m.get("hostUserId"),
                    "meeting_number": m.get("meetingNumber"),
                    "scheduled_start_utc": m.get("start"),
                    "scheduled_start_vn": _utc_iso_to_vn(m.get("start")),
                    "duration_minutes": None,
                    "webex_link": m.get("webLink"),
                }
            )
        return out

    def list_calendar_events_native(self) -> list[dict[str, Any]]:
        """Fetch and decrypt Webex E2EE Calendar events via native REST (`calendar-r.wbx2.com`)."""
        resp = self._native_request("GET", f"{self._calendar_base()}/calendarEvents", timeout=20.0)
        if not resp.ok:
            raise RuntimeError(f"Webex Native GET calendarEvents HTTP {resp.status_code}: {resp.text[:200]}")
        items = (resp.json() or {}).get("items") or []
        kms_urls = [str(ev["encryptionKeyUrl"]) for ev in items if ev.get("encryptionKeyUrl")]
        keys = self._ensure_kms_keys(kms_urls)
        return [format_native_calendar_event(ev, keys) for ev in items]
