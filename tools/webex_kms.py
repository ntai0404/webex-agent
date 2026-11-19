"""Webex KMS JWE / SCR encryption & decryption helpers for Chrome-independent Webex Web native transport."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import requests
import websocket
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KMS_PATH = DEFAULT_ROOT / ".local" / "webex_kms_keys.json"
COMPACT_JWE_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*\.[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*$")
VN_TZ = timezone(timedelta(hours=7))


def _b64u_decode(data: str) -> bytes:
    s = (data or "").strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def is_compact_jwe(value: Any) -> bool:
    return isinstance(value, str) and bool(COMPACT_JWE_RE.match(value.strip()))


def normalize_jwk(entry: Any) -> dict[str, Any] | None:
    """Normalize localStorage/KMS entry (`{jwk: {...}}` or raw `{kty, k, kid}`) to bare JWK dict."""
    if isinstance(entry, str):
        try:
            entry = json.loads(entry)
        except Exception:
            return None
    if not isinstance(entry, dict):
        return None
    jwk = entry.get("jwk") if isinstance(entry.get("jwk"), dict) else entry
    if isinstance(jwk, dict) and jwk.get("k"):
        return dict(jwk)
    return None


def decrypt_jwe_compact(
    compact: str,
    keys: dict[str, dict[str, Any]],
    fallback_key_uri: str | None = None,
) -> str | None:
    """Decrypt Webex `alg=dir` (`A256GCM` / `A128GCM`) compact JWE using cached symmetric JWK."""
    if not is_compact_jwe(compact):
        return None
    parts = compact.strip().split(".")
    hdr_b64, _ek_b64, iv_b64, ct_b64, tag_b64 = parts
    try:
        hdr = json.loads(_b64u_decode(hdr_b64).decode("utf-8"))
        kid = (hdr.get("kid") or fallback_key_uri or "").strip()
        alg = hdr.get("alg")
        enc = hdr.get("enc")
        if alg != "dir" or enc not in ("A256GCM", "A128GCM") or not kid:
            return None
        jwk = normalize_jwk(keys.get(kid))
        if not jwk:
            return None
        cek = _b64u_decode(jwk["k"])
        iv = _b64u_decode(iv_b64)
        ct_and_tag = _b64u_decode(ct_b64) + _b64u_decode(tag_b64)
        pt = AESGCM(cek).decrypt(iv, ct_and_tag, hdr_b64.encode("ascii"))
        return pt.decode("utf-8")
    except Exception:
        return None


def encrypt_jwe_compact(plaintext: str, key_uri: str, jwk: dict[str, Any]) -> str:
    """Encrypt UTF-8 plaintext into Webex `alg=dir, enc=A256GCM` compact JWE."""
    norm = normalize_jwk(jwk)
    if not norm or not norm.get("k"):
        raise ValueError(f"Invalid JWK for key {key_uri}")
    cek = _b64u_decode(norm["k"])
    hdr = {"alg": "dir", "enc": "A256GCM", "kid": key_uri}
    hdr_b64 = _b64u_encode(json.dumps(hdr, separators=(",", ":")).encode("utf-8"))
    iv = os.urandom(12)
    encrypted = AESGCM(cek).encrypt(iv, plaintext.encode("utf-8"), hdr_b64.encode("ascii"))
    ct, tag = encrypted[:-16], encrypted[-16:]
    return f"{hdr_b64}..{_b64u_encode(iv)}.{_b64u_encode(ct)}.{_b64u_encode(tag)}"


def decrypt_scr_bytes(ciphertext: bytes, scr: dict[str, Any]) -> bytes:
    """Decrypt Webex encrypted attachment bytes using decrypted SCR `{key, iv, tag, aad}` metadata."""
    key_bytes = _b64u_decode(scr["key"])
    iv_bytes = _b64u_decode(scr["iv"])
    tag_bytes = _b64u_decode(scr["tag"]) if scr.get("tag") else b""
    ct_and_tag = ciphertext + tag_bytes if tag_bytes and not ciphertext.endswith(tag_bytes) else ciphertext
    aad_raw = scr.get("aad")

    aad_candidates: list[bytes | None] = []
    if isinstance(aad_raw, str) and aad_raw:
        aad_candidates.append(aad_raw.encode("utf-8"))
        try:
            aad_candidates.append(_b64u_decode(aad_raw))
        except Exception:
            pass
    aad_candidates.append(None)

    last_err: Exception | None = None
    aes = AESGCM(key_bytes)
    for aad in aad_candidates:
        try:
            return aes.decrypt(iv_bytes, ct_and_tag, aad)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Failed to decrypt attachment bytes: {last_err}")


def format_native_calendar_event(ev: dict[str, Any], keys: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Normalize and decrypt a `calendar-r.wbx2.com/calendar/api/v1/calendarEvents` item."""
    ev_kms = ev.get("encryptionKeyUrl")

    def _dec(val: Any) -> str | None:
        if val is None:
            return None
        if isinstance(val, str) and is_compact_jwe(val):
            pt = decrypt_jwe_compact(val, keys, fallback_key_uri=ev_kms)
            return pt if pt is not None else "[UNDECRYPTED_CIPHERTEXT]"
        return str(val)

    parts = ev.get("encryptedParticipants") or []
    org_id = ev.get("organizer")
    org_entry = next((p for p in parts if p.get("id") == org_id), {}) if isinstance(parts, list) else {}
    start_utc = ev.get("start")
    start_vn = None
    if isinstance(start_utc, str) and start_utc:
        try:
            dt = datetime.fromisoformat(start_utc.replace("Z", "+00:00"))
            start_vn = dt.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S %z")
        except Exception:
            start_vn = None

    return {
        "id": ev.get("id"),
        "subject": _dec(ev.get("encryptedSubject")),
        "location": _dec(ev.get("encryptedLocation")),
        "start_utc": start_utc,
        "start_vn": start_vn,
        "duration_minutes": ev.get("durationMinutes"),
        "is_recurring": bool(ev.get("isRecurring")),
        "organizer_id": org_id,
        "organizer_name": _dec(org_entry.get("encryptedName")),
        "organizer_email": _dec(org_entry.get("encryptedEmailAddress")),
        "participant_count": len(parts) if isinstance(parts, list) else 0,
    }


class WebexKmsKeyStore:
    """Thread-safe JSON persistence for unwrapped Webex KMS symmetric JWKs (`kms://...`)."""

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._path = path

    @property
    def path(self) -> Path:
        if self._path is not None:
            return self._path
        return Path(os.environ.get("WEBEX_KMS_KEYS_PATH", str(DEFAULT_KMS_PATH)))

    def load_keys(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            p = self.path
            if not p.exists():
                return {}
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return {}
            src = raw.get("keys") if isinstance(raw, dict) and isinstance(raw.get("keys"), dict) else raw
            if not isinstance(src, dict):
                return {}
            out: dict[str, dict[str, Any]] = {}
            for k, v in src.items():
                norm = normalize_jwk(v)
                if isinstance(k, str) and norm:
                    out[k] = norm
            return out

    def save_keys(self, keys: dict[str, Any]) -> dict[str, dict[str, Any]]:
        with self._lock:
            clean: dict[str, dict[str, Any]] = {}
            for k, v in (keys or {}).items():
                norm = normalize_jwk(v)
                if isinstance(k, str) and norm:
                    clean[k] = norm
            p = self.path
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"schema_version": 1, "keys": clean}, indent=2), encoding="utf-8")
            os.replace(tmp, p)
            return clean

    def merge_keys(self, new_keys: dict[str, Any]) -> dict[str, dict[str, Any]]:
        with self._lock:
            merged = self.load_keys()
            for k, v in (new_keys or {}).items():
                norm = normalize_jwk(v)
                if isinstance(k, str) and norm:
                    merged[k] = norm
            return self.save_keys(merged)


def _rsa_public_key_from_jwk(rsa_jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    n = int.from_bytes(_b64u_decode(rsa_jwk["n"]), "big")
    e = int.from_bytes(_b64u_decode(rsa_jwk["e"]), "big")
    return rsa.RSAPublicNumbers(e, n).public_key()


def _jwe_rsa_oaep_a256gcm_encrypt(plaintext: bytes, rsa_jwk: dict[str, Any]) -> str:
    """Encrypt bytes using JWE compact `RSA-OAEP` (SHA-1) + `A256GCM` for Webex KMS ECDHE."""
    pub = _rsa_public_key_from_jwk(rsa_jwk)
    cek = os.urandom(32)
    iv = os.urandom(12)
    enc_key = pub.encrypt(
        cek,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA1()),
            algorithm=hashes.SHA1(),
            label=None,
        ),
    )
    header: dict[str, Any] = {"alg": "RSA-OAEP", "enc": "A256GCM"}
    if rsa_jwk.get("kid"):
        header["kid"] = str(rsa_jwk["kid"])
    hdr_b64 = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    ct_tag = AESGCM(cek).encrypt(iv, plaintext, hdr_b64.encode("ascii"))
    ct, tag = ct_tag[:-16], ct_tag[-16:]
    return ".".join([hdr_b64, _b64u_encode(enc_key), _b64u_encode(iv), _b64u_encode(ct), _b64u_encode(tag)])


def _jwe_dir_a256gcm_encrypt_bytes(plaintext: bytes, cek: bytes, kid: str) -> str:
    """Encrypt raw bytes into compact JWE `dir` + `A256GCM` with explicit `kid`."""
    header = {"alg": "dir", "enc": "A256GCM", "kid": kid}
    hdr_b64 = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    iv = os.urandom(12)
    ct_tag = AESGCM(cek).encrypt(iv, plaintext, hdr_b64.encode("ascii"))
    ct, tag = ct_tag[:-16], ct_tag[-16:]
    return ".".join([hdr_b64, "", _b64u_encode(iv), _b64u_encode(ct), _b64u_encode(tag)])


def _verify_and_decode_jws(compact_jws: str, rsa_jwk: dict[str, Any]) -> dict[str, Any]:
    """Verify RSA JWS signature (`RS256/384/512` or `PS256/384/512`) and return decoded JSON payload."""
    parts = (compact_jws or "").strip().split(".")
    if len(parts) != 3:
        raise ValueError("Invalid compact JWS format")
    hdr_b64, payload_b64, sig_b64 = parts
    hdr = json.loads(_b64u_decode(hdr_b64).decode("utf-8"))
    alg = str(hdr.get("alg") or "").upper()
    hash_map: dict[str, hashes.HashAlgorithm] = {
        "RS256": hashes.SHA256(),
        "RS384": hashes.SHA384(),
        "RS512": hashes.SHA512(),
        "PS256": hashes.SHA256(),
        "PS384": hashes.SHA384(),
        "PS512": hashes.SHA512(),
    }
    hash_alg = hash_map.get(alg)
    if hash_alg is None:
        raise ValueError(f"Unsupported KMS JWS algorithm: {alg}")

    pub = _rsa_public_key_from_jwk(rsa_jwk)
    signing_input = f"{hdr_b64}.{payload_b64}".encode("ascii")
    sig_bytes = _b64u_decode(sig_b64)
    if alg.startswith("RS"):
        pad: padding.AsymmetricPadding = padding.PKCS1v15()
    else:
        pad = padding.PSS(mgf=padding.MGF1(hash_alg), salt_length=padding.PSS.AUTO)
    pub.verify(sig_bytes, signing_input, pad, hash_alg)
    return json.loads(_b64u_decode(payload_b64).decode("utf-8"))


def _build_mercury_ws_url(ws_base: str) -> str:
    parsed = urlparse(ws_base)
    qs = parse_qs(parsed.query)
    qs.update(
        {
            "outboundWireFormat": ["text"],
            "bufferStates": ["true"],
            "aliasHttpStatus": ["true"],
            "multipleConnections": ["true"],
        }
    )
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def fetch_kms_keys_native(
    oauth: Any,
    key_uris: list[str],
    *,
    timeout_seconds: float = 15.0,
) -> dict[str, dict[str, Any]]:
    """Retrieve missing `kms://` symmetric JWKs purely in Python via Webex KMS + Mercury WS.

    Requires an authenticated `webex_web_native` OAuth manager with `spark:kms` and
    `webexsquare:get_conversation` scopes. Zero Chrome/Playwright dependency.
    """
    uris = [u for u in dict.fromkeys(key_uris or []) if isinstance(u, str) and u.startswith("kms://")]
    if not uris or not oauth or not oauth.is_webex_native():
        return {}

    conv_tok = oauth.get_scoped_token("webexsquare:get_conversation")
    kms_tok = oauth.get_scoped_token("spark:kms")
    services = oauth.get_services() or {}
    wdm_base = str(services.get("wdm") or "https://wdm-r.wbx2.com/wdm/api/v1").rstrip("/")
    enc_base = str(services.get("encryption") or "https://encryption-r.wbx2.com/encryption/api/v1").rstrip("/")

    # 1. Discover an existing registered device (prefer WEB browser device with multipleConnections=true)
    devs_resp = requests.get(
        f"{wdm_base}/devices",
        headers={"Authorization": f"Bearer {conv_tok}", "Accept": "application/json"},
        timeout=15.0,
    )
    if devs_resp.status_code == 401:
        conv_tok = oauth.get_scoped_token("webexsquare:get_conversation", force_refresh=True)
        devs_resp = requests.get(
            f"{wdm_base}/devices",
            headers={"Authorization": f"Bearer {conv_tok}", "Accept": "application/json"},
            timeout=15.0,
        )
    if not devs_resp.ok:
        raise RuntimeError(f"WDM GET /devices failed: HTTP {devs_resp.status_code}")

    devs = [d for d in ((devs_resp.json() or {}).get("devices") or []) if d.get("webSocketUrl") and d.get("url")]
    if not devs:
        return {}
    web_devs = [d for d in devs if d.get("deviceType") == "WEB"]
    candidates = sorted(web_devs or devs, key=lambda d: str(d.get("modificationTime") or ""))
    dev = candidates[0]
    user_id = str(dev.get("userId") or oauth.get_me_uuid() or "").strip()
    client_id = str(dev["url"]).strip()
    ws_base = str(dev["webSocketUrl"]).strip()
    if not user_id or not client_id or not ws_base:
        return {}

    # 2. Fetch KMS cluster URL and static RSA public key
    kms_headers = {
        "Authorization": f"Bearer {conv_tok}",
        "cisco-device-url": client_id,
        "Accept": "application/json",
    }
    kms_det_resp = requests.get(f"{enc_base}/kms/{user_id}", headers=kms_headers, timeout=15.0)
    if kms_det_resp.status_code == 401:
        conv_tok = oauth.get_scoped_token("webexsquare:get_conversation", force_refresh=True)
        kms_headers["Authorization"] = f"Bearer {conv_tok}"
        kms_det_resp = requests.get(f"{enc_base}/kms/{user_id}", headers=kms_headers, timeout=15.0)
    if not kms_det_resp.ok:
        raise RuntimeError(f"KMS GET /kms/{{userId}} failed: HTTP {kms_det_resp.status_code}")

    kms_det = kms_det_resp.json() or {}
    kms_cluster = str(kms_det.get("kmsCluster") or "").strip().rstrip("/")
    rsa_raw = kms_det.get("rsaPublicKey")
    rsa_jwk = json.loads(rsa_raw) if isinstance(rsa_raw, str) else rsa_raw
    if not kms_cluster or not isinstance(rsa_jwk, dict) or not rsa_jwk.get("n") or not rsa_jwk.get("e"):
        raise RuntimeError("KMS details missing kmsCluster or rsaPublicKey")

    # 3. Connect Mercury WebSocket and complete ECDHE + batched key retrieval
    ws_url = _build_mercury_ws_url(ws_base)
    total_timeout = max(5.0, float(timeout_seconds))
    deadline = time.monotonic() + total_timeout
    ws = websocket.create_connection(ws_url, timeout=min(total_timeout, 10.0))

    def _recv_json() -> dict[str, Any] | None:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return None
        if hasattr(ws, "settimeout"):
            ws.settimeout(max(0.25, min(rem, 5.0)))
        try:
            raw = ws.recv()
        except (websocket.WebSocketTimeoutException, TimeoutError):
            return None
        if not raw:
            return None
        msg = json.loads(raw)
        if msg.get("id"):
            ws.send(json.dumps({"messageId": msg["id"], "type": "ack"}))
        return msg

    try:
        # 3a. Authorize Mercury WS
        ws.send(
            json.dumps(
                {
                    "id": str(uuid.uuid4()),
                    "type": "authorization",
                    "data": {"token": f"Bearer {conv_tok}"},
                    "trackingId": f"webex_agent_{int(time.time() * 1000)}",
                }
            )
        )
        authed = False
        while time.monotonic() < deadline:
            msg = _recv_json()
            if msg is None:
                continue
            ev = (msg.get("data") or {}).get("eventType")
            if ev in ("mercury.buffer_state", "mercury.registration_status"):
                authed = True
                break
        if not authed:
            raise RuntimeError("Mercury WebSocket authorization timed out")

        # 3b. Ephemeral P-256 ECDHE handshake with KMS
        priv = ec.generate_private_key(ec.SECP256R1())
        pub_nums = priv.public_key().public_numbers()
        local_pub_jwk = {
            "kty": "EC",
            "crv": "P-256",
            "x": _b64u_encode(pub_nums.x.to_bytes(32, "big")),
            "y": _b64u_encode(pub_nums.y.to_bytes(32, "big")),
            "kid": str(uuid.uuid4()),
        }
        client_info = {
            "clientId": client_id,
            "credential": {"userId": user_id, "bearer": kms_tok},
        }
        ecdhe_req_id = str(uuid.uuid4())
        ecdhe_body = {
            "client": client_info,
            "requestId": ecdhe_req_id,
            "uri": f"{kms_cluster}/ecdhe",
            "method": "create",
            "jwk": local_pub_jwk,
        }
        wrapped_ecdhe = _jwe_rsa_oaep_a256gcm_encrypt(
            json.dumps(ecdhe_body, separators=(",", ":")).encode("utf-8"),
            rsa_jwk,
        )
        post_headers = {
            "Authorization": f"Bearer {conv_tok}",
            "cisco-device-url": client_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        r_ecdhe = requests.post(
            f"{enc_base}/kms/messages",
            headers=post_headers,
            json={"destination": kms_cluster, "kmsMessages": [wrapped_ecdhe]},
            timeout=15.0,
        )
        if not r_ecdhe.ok:
            raise RuntimeError(f"KMS POST /kms/messages (ecdhe) failed: HTTP {r_ecdhe.status_code}")

        ecdhe_resp: dict[str, Any] | None = None
        while time.monotonic() < deadline and ecdhe_resp is None:
            msg = _recv_json()
            if msg is None:
                continue
            data = msg.get("data") or {}
            if data.get("eventType") not in ("encryption.kms_message", "encryption.kmsMessages"):
                continue
            for km in (data.get("encryption") or {}).get("kmsMessages") or []:
                if not isinstance(km, str) or km.count(".") != 2:
                    continue
                try:
                    payload = _verify_and_decode_jws(km, rsa_jwk)
                except Exception:
                    continue
                if payload.get("requestId") == ecdhe_req_id:
                    ecdhe_resp = payload
                    break

        if not ecdhe_resp or not (200 <= int(ecdhe_resp.get("status") or 0) < 300) or not ecdhe_resp.get("key"):
            raise RuntimeError(f"KMS ECDHE failed (status={(ecdhe_resp or {}).get('status')})")

        rem_key = ecdhe_resp["key"]
        rem_jwk = rem_key["jwk"]
        rem_pub = ec.EllipticCurvePublicNumbers(
            int.from_bytes(_b64u_decode(rem_jwk["x"]), "big"),
            int.from_bytes(_b64u_decode(rem_jwk["y"]), "big"),
            ec.SECP256R1(),
        ).public_key()
        shared_secret = priv.exchange(ec.ECDH(), rem_pub)
        ephemeral_cek = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"\x00" * 32,
            info=b"",
        ).derive(shared_secret)
        ephemeral_uri = str(rem_key["uri"])
        ephemeral_key_map = {
            ephemeral_uri: {"kty": "oct", "k": _b64u_encode(ephemeral_cek), "kid": ephemeral_uri}
        }

        # 3c. Batched retrieve for all missing KMS key URIs
        pending: dict[str, str] = {}
        wrapped_batch: list[str] = []
        for target_uri in uris:
            req_id = str(uuid.uuid4())
            ret_body = {
                "client": client_info,
                "requestId": req_id,
                "uri": target_uri,
                "method": "retrieve",
            }
            wrapped_batch.append(
                _jwe_dir_a256gcm_encrypt_bytes(
                    json.dumps(ret_body, separators=(",", ":")).encode("utf-8"),
                    ephemeral_cek,
                    ephemeral_uri,
                )
            )
            pending[req_id] = target_uri

        r_ret = requests.post(
            f"{enc_base}/kms/messages",
            headers=post_headers,
            json={"destination": kms_cluster, "kmsMessages": wrapped_batch},
            timeout=15.0,
        )
        if not r_ret.ok:
            raise RuntimeError(f"KMS POST /kms/messages (retrieve) failed: HTTP {r_ret.status_code}")

        out: dict[str, dict[str, Any]] = {}
        while pending and time.monotonic() < deadline:
            msg = _recv_json()
            if msg is None:
                continue
            data = msg.get("data") or {}
            if data.get("eventType") not in ("encryption.kms_message", "encryption.kmsMessages"):
                continue
            for km in (data.get("encryption") or {}).get("kmsMessages") or []:
                if not isinstance(km, str) or km.count(".") != 4:
                    continue
                pt = decrypt_jwe_compact(km, ephemeral_key_map, fallback_key_uri=ephemeral_uri)
                if not pt:
                    continue
                try:
                    payload = json.loads(pt)
                except Exception:
                    continue
                req_id = payload.get("requestId")
                if req_id not in pending:
                    continue
                target_uri = pending.pop(req_id)
                if 200 <= int(payload.get("status") or 0) < 300:
                    norm = normalize_jwk(payload.get("key"))
                    if norm:
                        norm.setdefault("kid", target_uri)
                        out[target_uri] = norm

        return out
    finally:
        try:
            ws.close()
        except Exception:
            pass
