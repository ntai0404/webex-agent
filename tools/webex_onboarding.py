"""Turnkey onboarding & setup pipeline for Webex Agent (`python setup.py`).

Flow: Clone -> Install `/browse-open` -> Setup -> Login Once -> Chrome-independent MCP usage:
1. Verify required Python packages and the mandatory `/browse-open` skill dependency
   (`https://github.com/ntai0404/browse-open`) — never silently falls back to launching Chrome via Playwright.
2. Initialize gitignored local workspace directories & starter templates if missing.
3. Coordinate with `/browse-open` to reuse or open a Native Chrome CDP session at
   `https://web.webex.com/spaces` so the user signs in to Webex once.
4. Attach over CDP to extract `webex_web_native` OAuth2 (`refresh_token` ~90d) + KMS keys
   (Priority #1, or Developer Portal OAuth2 Priority #2 if requested), persist `.local/webex_oauth.json`
   and `.local/webex_kms_keys.json`, and sync ONLY `WEBEX_ACCESS_TOKEN` in `.env`.
5. Auto-configure IDE MCP (`~/.gemini/config/mcp_config.json`) pointing to this repo.
6. Run live Chrome-free MCP stdio smoke test (`webex_status`, `webex_list_spaces`,
   `webex_get_messages`) verifying read access without keeping Chrome open.
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

VN_TZ = timezone(timedelta(hours=7))
TOKEN_URL = "https://webexapis.com/v1/access_token"
STARTER_MARKER = "<!-- WEBEX_AGENT_STARTER -->"
OAUTH_SCOPES = [
    "spark:messages_read",
    "spark:messages_write",
    "spark:rooms_read",
    "spark:memberships_read",
    "spark:people_read",
    "meeting:schedules_read",
    "meeting:recordings_read",
]
REQUIRED_IMPORTS = ("dotenv", "requests", "websocket", "mcp", "playwright", "cryptography")
BROWSE_OPEN_REPO_URL = "https://github.com/ntai0404/browse-open"
DEFAULT_BROWSE_OPEN_PORT = 4444


class BrowseOpenDependencyError(RuntimeError):
    """Raised when the mandatory `browse-open` skill/runtime dependency is missing."""


class BrowseOpenActionRequiredError(RuntimeError):
    """Raised when `/browse-open` requires interactive profile/port selection from the user."""


def find_free_port(preferred: int = 4449) -> int:
    """Bind `preferred` localhost port if free, otherwise allocate an ephemeral port."""
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
        except OSError:
            continue
    raise RuntimeError("Could not bind any local callback port on 127.0.0.1.")


def _ensure_512_png(path: Path) -> Path:
    """Generate a valid minimal 512x512 RGBA PNG icon using Python stdlib only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 512, 512
    raw_row = b"\x00" + (b"\x1e\x88\xe5\xff" * w)
    compressed = zlib.compress(raw_row * h, level=6)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")
    path.write_bytes(png)
    return path


def _is_cdp_available(cdp_url: str | None) -> bool:
    if not cdp_url:
        return False
    try:
        resp = requests.get(f"{cdp_url.rstrip('/')}/json/version", timeout=1.5)
        return bool(resp.ok and resp.json().get("webSocketDebuggerUrl"))
    except Exception:
        return False


def _has_system_chrome() -> bool:
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    return any(p.exists() for p in candidates if str(p)) or bool(shutil.which("google-chrome") or shutil.which("chromium"))


def _validate_browse_open_dir(candidate: Path) -> dict[str, Path] | None:
    try:
        resolved = candidate.expanduser().resolve()
    except Exception:
        return None
    skill_md = resolved / "SKILL.md"
    cli_script = resolved / "scripts" / "browse-open.mjs"
    mcp_script = resolved / "scripts" / "mcp-server.mjs"
    if skill_md.is_file() and cli_script.is_file() and mcp_script.is_file():
        return {
            "skill_dir": resolved,
            "skill_md": skill_md,
            "cli_script": cli_script,
            "mcp_server_script": mcp_script,
        }
    return None


def find_browse_open_installation(
    root: Path,
    *,
    mcp_config_path: Path | None = None,
    browse_open_dir: Path | None = None,
) -> dict[str, Any]:
    """Locate the mandatory `browse-open` skill (`https://github.com/ntai0404/browse-open`)."""
    cfg_path = mcp_config_path or (Path.home() / ".gemini" / "config" / "mcp_config.json")
    mcp_registered = False
    mcp_candidates: list[tuple[str, Path]] = []
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            bo_srv = (cfg.get("mcpServers") or {}).get("browse_open")
            if isinstance(bo_srv, dict):
                mcp_registered = True
                for arg in bo_srv.get("args") or []:
                    if isinstance(arg, str) and arg.lower().endswith("mcp-server.mjs"):
                        mcp_candidates.append(("mcp_config", Path(arg).expanduser().resolve().parents[1]))
        except Exception:
            pass

    candidates: list[tuple[str, Path]] = []
    if browse_open_dir is not None:
        # Explicit --browse-open-dir override must fail deterministically if invalid rather than falling back.
        candidates.append(("arg", Path(browse_open_dir)))
    else:
        env_dir = (os.environ.get("BROWSE_OPEN_SKILL_DIR") or "").strip()
        if env_dir:
            candidates.append(("env", Path(env_dir)))
        candidates.append(("workspace_skill", root / ".agents" / "skills" / "browse-open"))
        candidates.append(("global_skill", Path.home() / ".gemini" / "antigravity" / "skills" / "browse-open"))
        candidates.append(("global_skill", Path.home() / ".agents" / "skills" / "browse-open"))
        candidates.extend(mcp_candidates)

    found_source: str | None = None
    found_paths: dict[str, Path] | None = None
    for src, cand in candidates:
        valid = _validate_browse_open_dir(cand)
        if valid is not None:
            found_source = src
            found_paths = valid
            break

    node_exe = shutil.which("node")
    missing_reasons: list[str] = []
    if found_paths is None:
        missing_reasons.append(
            "Skill 'browse-open' (SKILL.md + scripts/browse-open.mjs + scripts/mcp-server.mjs) not found "
            "in .agents/skills/browse-open, ~/.gemini/antigravity/skills/browse-open, or mcp_config.json."
        )
    if not node_exe:
        missing_reasons.append("Node.js runtime (`node`, >=22) not found on PATH.")

    install_instructions = [
        f"git clone {BROWSE_OPEN_REPO_URL}.git .agents/skills/browse-open",
        'agy mcp add browse_open -- node "<absolute-skill-dir>/scripts/mcp-server.mjs"',
    ]
    return {
        "installed": found_paths is not None and bool(node_exe),
        "source": found_source,
        "skill_dir": str(found_paths["skill_dir"]) if found_paths else None,
        "skill_md": str(found_paths["skill_md"]) if found_paths else None,
        "cli_script": str(found_paths["cli_script"]) if found_paths else None,
        "mcp_server_script": str(found_paths["mcp_server_script"]) if found_paths else None,
        "mcp_registered": mcp_registered,
        "node_executable": node_exe,
        "missing_reasons": missing_reasons,
        "install_instructions": install_instructions,
    }


def require_browse_open_dependency(
    root: Path,
    *,
    mcp_config_path: Path | None = None,
    browse_open_dir: Path | None = None,
) -> dict[str, Any]:
    """Enforce mandatory `/browse-open` dependency; raise BrowseOpenDependencyError if absent."""
    info = find_browse_open_installation(
        root,
        mcp_config_path=mcp_config_path,
        browse_open_dir=browse_open_dir,
    )
    if not info["installed"]:
        reasons = "; ".join(info["missing_reasons"])
        cmds = "\n  ".join(info["install_instructions"])
        raise BrowseOpenDependencyError(
            f"MISSING_DEPENDENCY: browse-open is required to open Native Chrome for Webex onboarding "
            f"(no Playwright Chrome fallback is allowed).\n"
            f"Details: {reasons}\n"
            f"Install from {BROWSE_OPEN_REPO_URL}:\n"
            f"  {cmds}"
        )
    return info


def run_browse_open_cli(
    cli_script: str,
    cli_args: list[str],
    *,
    node_executable: str = "node",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Invoke `scripts/browse-open.mjs` and parse its single-JSON stdout contract."""
    proc = subprocess.run(
        [node_executable, cli_script, *cli_args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    raw = (proc.stdout or "").strip()
    if not raw:
        raise RuntimeError(
            f"browse-open CLI returned empty stdout (exit={proc.returncode}): {(proc.stderr or '').strip()[:300]}"
        )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"browse-open CLI returned non-JSON output (exit={proc.returncode}): {raw[:300]}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"browse-open CLI returned unexpected JSON payload: {raw[:200]}")
    parsed.setdefault("_returncode", proc.returncode)
    return parsed


def resolve_browse_open_cdp_endpoint(
    root: Path,
    *,
    cdp_url: str | None = None,
    mcp_config_path: Path | None = None,
    browse_open_dir: Path | None = None,
    target_url: str = "https://web.webex.com/spaces",
) -> dict[str, Any]:
    """Coordinate with `/browse-open` to reuse or open a Native Chrome CDP session.

    Never launches Chrome via Playwright and never silently chooses profiles/ports when
    `/browse-open` requires user selection.
    """
    bo = require_browse_open_dependency(
        root,
        mcp_config_path=mcp_config_path,
        browse_open_dir=browse_open_dir,
    )
    requested_cdp = (cdp_url or "").strip().rstrip("/")
    if requested_cdp and _is_cdp_available(requested_cdp):
        return {
            "cdp_url": requested_cdp,
            "reused_existing_cdp": True,
            "opened_via_browse_open": False,
            "browse_open": bo,
        }

    doctor = run_browse_open_cli(
        str(bo["cli_script"]),
        ["doctor"],
        node_executable=str(bo["node_executable"] or "node"),
        timeout=30.0,
    )
    doc_data = doctor.get("data") or {}

    # 1. Reuse any already-running Native Chrome CDP instance discovered by browse-open doctor
    for inst in doc_data.get("instances") or []:
        port = inst.get("port")
        if port and str(inst.get("kind") or "").lower() == "chrome":
            cand = f"http://127.0.0.1:{port}"
            if (not requested_cdp or requested_cdp == cand) and _is_cdp_available(cand):
                return {
                    "cdp_url": cand,
                    "reused_existing_cdp": True,
                    "opened_via_browse_open": False,
                    "browse_open": bo,
                    "instance": inst,
                }

    # 2. Follow browse-open doctor nextAction strictly
    next_act = doc_data.get("nextAction") or {}
    action = str(next_act.get("action") or "").upper()
    act_args = next_act.get("arguments") or {}

    if action == "OPEN" and act_args.get("userDataDir") and act_args.get("profileDirectory"):
        port_str = str(act_args.get("port") or DEFAULT_BROWSE_OPEN_PORT)
        browser_kind = str(act_args.get("browser") or "chrome")
        open_cli_args = [
            "open",
            "--browser",
            browser_kind,
            "--user-data-dir",
            str(act_args["userDataDir"]),
            "--profile-directory",
            str(act_args["profileDirectory"]),
            "--port",
            port_str,
            "--timeout",
            "45000",
            "--url",
            target_url,
        ]
        print(f"[3/5] Opening Native Chrome via /browse-open (port {port_str}) -> {target_url} ...")
        open_res = run_browse_open_cli(
            str(bo["cli_script"]),
            open_cli_args,
            node_executable=str(bo["node_executable"] or "node"),
            timeout=55.0,
        )
        if open_res.get("status") != "PASS":
            err = open_res.get("error") or {}
            raise BrowseOpenActionRequiredError(
                f"browse-open open did not succeed (status={open_res.get('status')}, "
                f"code={err.get('code')}, message={err.get('message')}). "
                f"Inside an isolated Agent terminal, invoke MCP `browse_open/open` (or run from a regular "
                f"host terminal) to open Native Chrome at {target_url}, then re-run `python setup.py` "
                f"(auto-reuses CDP) or `python setup.py --cdp-url http://127.0.0.1:<port>`."
            )
        open_data = open_res.get("data") or {}
        endpoint = str(open_data.get("endpoint") or f"http://127.0.0.1:{port_str}").rstrip("/")
        if not _is_cdp_available(endpoint):
            raise RuntimeError(f"browse-open reported PASS but CDP endpoint is unreachable: {endpoint}")
        return {
            "cdp_url": endpoint,
            "reused_existing_cdp": False,
            "opened_via_browse_open": True,
            "browse_open": bo,
            "open_result": open_res,
        }

    raise BrowseOpenActionRequiredError(
        f"BROWSE_OPEN_ACTION_REQUIRED ({action or 'UNKNOWN'}): Native Chrome requires interactive "
        f"profile/port selection through `/browse-open` before Webex onboarding can attach over CDP.\n"
        f"Next step: run `/browse-open` in your Agent to select your Chrome profile/port and open "
        f"{target_url}, then run `python setup.py --cdp-url http://127.0.0.1:<port>`."
    )


def install_dependencies(
    root: Path,
    *,
    skip_install: bool = False,
    mcp_config_path: Path | None = None,
    browse_open_dir: Path | None = None,
) -> dict[str, Any]:
    """Install Python dependencies from requirements-webex.txt and verify mandatory `/browse-open`."""
    missing_before = [pkg for pkg in REQUIRED_IMPORTS if importlib.util.find_spec(pkg) is None]
    req_file = root / "requirements-webex.txt"
    pip_ran = False

    if not skip_install and req_file.exists():
        print("[1/5] Installing Python dependencies from requirements-webex.txt ...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(req_file)], cwd=root)
        pip_ran = True
    else:
        print("[1/5] Dependency check (pip install skipped) ...")

    missing_after = [pkg for pkg in REQUIRED_IMPORTS if importlib.util.find_spec(pkg) is None]
    if missing_after:
        raise RuntimeError(f"Missing required Python packages: {missing_after}")

    browse_open_info = require_browse_open_dependency(
        root,
        mcp_config_path=mcp_config_path,
        browse_open_dir=browse_open_dir,
    )

    return {
        "ok": True,
        "pip_ran": pip_ran,
        "missing_before": missing_before,
        "browse_open": browse_open_info,
    }


def ensure_workspace_structure(
    root: Path,
    *,
    env_path: Path | None = None,
    profile_dir: Path | None = None,
) -> dict[str, Any]:
    """Create missing workspace directories and starter context/records templates without overwriting existing data."""
    print("[2/5] Ensuring local workspace directories and starter templates ...")
    runtime_profile = profile_dir or (root / ".local" / "webex_runtime_profile")
    dirs = [
        root / ".local" / "tmp",
        runtime_profile,
        root / "downloads" / "webex_mcp",
        root / "context" / "handoffs",
        root / "context" / "datasets",
        root / "records" / "transcripts",
        root / "records" / "reports",
        root / "records" / "evidence",
    ]
    created_dirs: list[str] = []
    for d in dirs:
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            created_dirs.append(str(d))

    created_files: list[str] = []
    target_env = env_path or (root / ".env")
    env_example = root / ".env.example"
    if not target_env.exists():
        if env_example.exists():
            shutil.copy2(env_example, target_env)
        else:
            target_env.write_text("WEBEX_ACCESS_TOKEN=\n", encoding="utf-8")
        created_files.append(str(target_env))

    now_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M +07:00")
    starters: dict[Path, str] = {
        root / "context" / "STATE.md": (
            f"{STARTER_MARKER}\n"
            "# Workspace Operational State\n\n"
            f"- **Last Updated:** `{now_vn}`\n"
            f"- **Workspace:** `{root}`\n"
            "- **Status:** Initialized via `python setup.py` (pending first Webex verification)\n\n"
            "## 1. Active Runtime & MCP Health\n\n"
            "- Primary transport: `official_oauth_rest` via `mcp/webex_web_mcp.py`.\n"
        ),
        root / "context" / "DECISIONS.md": (
            f"{STARTER_MARKER}\n"
            "# Architectural & Operational Decisions\n\n"
            f"- **{now_vn[:10]}:** Workspace initialized via `python setup.py`.\n"
        ),
        root / "context" / "PROFILE.md": (
            f"{STARTER_MARKER}\n"
            "# Operator Profile\n\n"
            "- **User:** *(populated after Webex sign-in)*\n"
            "- **Safety Gates:** Read-first checks; never send Webex messages without explicit approval.\n"
        ),
        root / "context" / "domain-overview.md": (
            f"{STARTER_MARKER}\n"
            "# Domain Overview\n\n"
            "Add your project/team environment details and room notes here.\n"
        ),
        root / "context" / "directory.md": (
            f"{STARTER_MARKER}\n"
            "# Webex Rooms & Contacts Directory\n\n"
            "Run `webex_list_spaces(refresh=true)` after login to populate your key rooms/DMs.\n"
        ),
        root / "records" / "decisions.tsv": "ts\tphase\tdecision\twhy\tevidence\tresult\n",
        root / "records" / "MANIFEST.json": json.dumps({"schema_version": 1, "entries": []}, indent=2) + "\n",
        root / "records" / "evidence" / "downloads_catalog.json": json.dumps({"schema_version": 1, "files": []}, indent=2) + "\n",
    }
    for path, content in starters.items():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            created_files.append(str(path))

    return {"created_dirs": created_dirs, "created_files": created_files}


def _update_starter_profile_and_state(
    root: Path,
    *,
    display_name: str | None = None,
    email: str | None = None,
    smoke_summary: str | None = None,
) -> None:
    """Update starter PROFILE.md / STATE.md ONLY when they still carry STARTER_MARKER."""
    profile_p = root / "context" / "PROFILE.md"
    if display_name and profile_p.exists():
        raw = profile_p.read_text(encoding="utf-8", errors="ignore")
        if raw.startswith(STARTER_MARKER):
            profile_p.write_text(
                f"{STARTER_MARKER}\n"
                "# Operator Profile\n\n"
                f"- **User:** `{display_name}` (`{email or 'unknown'}`)\n"
                "- **Safety Gates:** Read-first checks; never send Webex messages without explicit approval.\n",
                encoding="utf-8",
            )

    state_p = root / "context" / "STATE.md"
    if smoke_summary and state_p.exists():
        raw = state_p.read_text(encoding="utf-8", errors="ignore")
        if raw.startswith(STARTER_MARKER):
            now_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M +07:00")
            state_p.write_text(
                f"{STARTER_MARKER}\n"
                "# Workspace Operational State\n\n"
                f"- **Last Updated:** `{now_vn}`\n"
                f"- **Workspace:** `{root}`\n"
                f"- **Status:** {smoke_summary}\n",
                encoding="utf-8",
            )


def _start_oauth_callback_server(port: int) -> tuple[http.server.HTTPServer, threading.Event, dict[str, Any]]:
    result: dict[str, Any] = {"code": None, "state": None, "error": None}
    event = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            result["code"] = (qs.get("code") or [None])[0]
            result["state"] = (qs.get("state") or [None])[0]
            result["error"] = (qs.get("error") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><body><h3>Webex OAuth completed.</h3><p>You can close this tab.</p></body></html>")
            event.set()

        def log_message(self, *args: Any) -> None:
            return

    srv = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, event, result


def _extract_client_creds_from_detail_page(page: Any, app_responses: list[tuple[int, str, Any]], prefer_regen: bool = True) -> tuple[str | None, str | None, list[str]]:
    """Extract clientId, clientSecret, and redirectUrls from developer.webex.com Integration detail page."""
    client_id: str | None = None
    client_secret: str | None = None
    redirect_urls: list[str] = []

    for _, _, j in app_responses:
        if isinstance(j, dict) and j.get("clientId"):
            client_id = client_id or j.get("clientId")
            client_secret = client_secret or j.get("clientSecret")
            if isinstance(j.get("redirectUrls"), list):
                redirect_urls = list(j["redirectUrls"])

    if not redirect_urls:
        try:
            dom_redirs = page.evaluate(
                "() => [...document.querySelectorAll(\"input[id^='redirectUrls_']\")]"
                ".map(e => (e.value || '').trim()).filter(Boolean)"
            )
            if isinstance(dom_redirs, list):
                redirect_urls = [str(u) for u in dom_redirs if u]
        except Exception:
            pass

    if not client_id:
        try:
            cid_loc = page.locator("input#clientId").first
            if cid_loc.count() > 0:
                val = (cid_loc.input_value() or "").strip()
                if re.fullmatch(r"C[0-9a-f]{40,}", val):
                    client_id = val
        except Exception:
            pass

    if not client_id:
        dom_vals = page.evaluate(
            "() => [...document.querySelectorAll('input, textarea, code, pre, p, span, div')]"
            ".filter(e => e.children.length === 0).map(e => (e.value || e.innerText || '').trim()).filter(Boolean)"
        )
        for v in dom_vals:
            if re.fullmatch(r"C[0-9a-f]{40,}", v):
                client_id = v
                break

    if client_id and not client_secret and prefer_regen:
        regen = page.locator("#regenerate-client-secret-button").first
        if regen.count() > 0:
            regen.scroll_into_view_if_needed()
            regen.click(force=True)
            page.wait_for_timeout(1200)
            modal_btns = page.locator("div:not(#onetrust-pc-sdk) [role='dialog'] button, .md-modal button, [data-testid*='modal'] button")
            for i in range(modal_btns.count()):
                b = modal_btns.nth(i)
                if not b.is_visible():
                    continue
                txt = (b.inner_text() or "").strip().lower()
                if "cookie" not in txt and any(w in txt for w in ("regenerate", "confirm", "yes", "ok", "proceed")):
                    b.click(force=True)
                    break
            page.wait_for_timeout(3000)
            for _, _, j in app_responses:
                if isinstance(j, dict) and j.get("clientSecret"):
                    client_secret = j["clientSecret"]
            if not client_secret:
                dom_vals = page.evaluate(
                    "() => [...document.querySelectorAll('input, textarea, code, pre, p, span, div')]"
                    ".filter(e => e.children.length === 0).map(e => (e.value || e.innerText || '').trim()).filter(Boolean)"
                )
                for v in dom_vals:
                    if re.fullmatch(r"[0-9a-f]{40,}", v) and v != client_id:
                        client_secret = v
                        break

    return client_id, client_secret, redirect_urls


def _automate_developer_oauth(
    page: Any,
    root: Path,
    *,
    user_email: str = "",
    login_timeout: float = 120.0,
) -> dict[str, Any]:
    """Automate Integration creation/reuse + localhost OAuth2 code grant inside authenticated browser."""
    app_responses: list[tuple[int, str, Any]] = []

    def _on_resp(resp: Any) -> None:
        if "/api/my/applications" in resp.url:
            try:
                if "application/json" in (resp.headers.get("content-type") or ""):
                    app_responses.append((resp.status, resp.request.method, resp.json()))
            except Exception:
                pass

    page.on("response", _on_resp)
    page.goto("https://developer.webex.com/my-apps", wait_until="domcontentloaded", timeout=30000)

    # Wait for Developer Portal SSO (auto-fills email if prompted on idbroker; waits if user needs 2FA/click)
    email_filled = False
    deadline = time.monotonic() + login_timeout
    while time.monotonic() < deadline:
        cur_url = page.url.split("?")[0]
        if cur_url.startswith("https://developer.webex.com/my-apps"):
            break
        if "idbroker" in cur_url and user_email and not email_filled:
            try:
                inp = page.locator("input[type='email'], input[name='IDToken1'], input[id='IDToken1']").first
                if inp.count() > 0 and inp.is_visible() and not inp.input_value():
                    inp.fill(user_email)
                    btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Sign In'), button:has-text('Next')").first
                    if btn.count() > 0 and btn.is_visible():
                        btn.click()
                        email_filled = True
            except Exception:
                pass
        page.wait_for_timeout(1500)

    if not page.url.startswith("https://developer.webex.com/my-apps"):
        raise RuntimeError(f"Developer Portal sign-in did not complete in time ({page.url.split('?')[0]}).")

    page.wait_for_timeout(2000)
    try:
        acc_cookie = page.locator("#onetrust-accept-btn-handler").first
        if acc_cookie.count() > 0 and acc_cookie.is_visible():
            acc_cookie.click()
            page.wait_for_timeout(300)
    except Exception:
        pass

    client_id: str | None = None
    client_secret: str | None = None
    port = find_free_port(4449)
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    # 1. Reuse existing "Webex Agent MCP Local" app if already registered on this Webex account
    app_responses.clear()
    page.goto("https://developer.webex.com/my-apps/webex-agent-mcp-local", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(3500)
    if "/my-apps/webex-agent-mcp-local" in page.url and page.locator("#regenerate-client-secret-button").count() > 0:
        cid, csec, existing_redirs = _extract_client_creds_from_detail_page(page, app_responses, prefer_regen=True)
        local_cb = next((u for u in existing_redirs if u.startswith("http://127.0.0.1:") and u.endswith("/callback")), None)
        if cid and csec and local_cb:
            parsed_cb = urllib.parse.urlparse(local_cb)
            cb_port = parsed_cb.port or 4449
            try:
                port = find_free_port(cb_port)
                if port == cb_port:
                    client_id = cid
                    client_secret = csec
                    redirect_uri = local_cb
            except Exception:
                pass

    # 2. Otherwise create a fresh Webex OAuth Integration cleanly
    if not (client_id and client_secret):
        port = find_free_port(4449)
        redirect_uri = f"http://127.0.0.1:{port}/callback"
        icon_path = _ensure_512_png(root / ".local" / "tmp" / "app_icon_512.png")

        for attempt, app_name in enumerate(
            ("Webex Agent MCP Local", f"Webex Agent MCP {int(time.time()) % 100000}")
        ):
            app_responses.clear()
            page.goto("https://developer.webex.com/my-apps/new/integration", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(4000)
            if "/new/integration" not in page.url:
                raise RuntimeError(f"Developer Integration form unavailable ({page.url.split('?')[0]}).")

            try:
                acc_cookie = page.locator("#onetrust-accept-btn-handler").first
                if acc_cookie.count() > 0 and acc_cookie.is_visible():
                    acc_cookie.click()
                    page.wait_for_timeout(300)
            except Exception:
                pass

            page.locator("input[name='name']").fill(app_name)
            page.locator("input#logo").set_input_files(str(icon_path))
            page.wait_for_timeout(800)
            page.locator("textarea[name='description']").fill(
                "Local Chrome-independent Webex Agent OAuth2 integration"
            )
            page.locator("input[id='redirectUrls_0']").fill(redirect_uri)
            page.locator("input[id='redirectUrls_0']").press("Tab")

            for sc in OAUTH_SCOPES:
                cb = page.locator(f"input[id='scopes-{sc}']").first
                if cb.count() == 0:
                    raise RuntimeError(f"Expected OAuth scope checkbox not found: {sc}")
                cb.scroll_into_view_if_needed()
                if not cb.is_checked():
                    page.locator(f"label[for='scopes-{sc}']").first.click(force=True)
                    if not cb.is_checked():
                        cb.click(force=True)

            page.wait_for_timeout(600)
            add_btn = page.locator("#add-integration-submit-button").first
            add_btn.scroll_into_view_if_needed()
            if "disabled" in (add_btn.get_attribute("class") or "").split():
                if attempt == 0:
                    continue
                raise RuntimeError("Webex Developer Portal Integration submit button remained disabled.")
            add_btn.click()
            page.wait_for_timeout(5000)

            cid, csec, _ = _extract_client_creds_from_detail_page(page, app_responses, prefer_regen=False)
            if cid and csec:
                client_id, client_secret = cid, csec
                break

    if not (client_id and client_secret):
        raise RuntimeError("Could not retrieve Client ID / Client Secret from Webex Developer Portal.")

    # 3. Complete local OAuth2 authorization_code exchange
    srv, ev, cb_res = _start_oauth_callback_server(port)
    try:
        state = secrets.token_urlsafe(16)
        auth_qs = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(OAUTH_SCOPES),
                "state": state,
            }
        )
        page.goto(f"https://webexapis.com/v1/authorize?{auth_qs}", wait_until="domcontentloaded", timeout=30000)
        consent_deadline = time.monotonic() + 60.0
        while time.monotonic() < consent_deadline and not ev.is_set():
            body_low = (page.locator("body").inner_text() or "").lower()
            for sel in ("button:has-text('Accept')", "input[value='Accept']", "button:has-text('Allow')", "button[name='decision']"):
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible() and (
                    "authorize" in page.url.lower()
                    or "oauth2consent" in page.url.lower()
                    or "requesting" in body_low
                    or "permission" in body_low
                ):
                    loc.click()
                    break
            page.wait_for_timeout(1500)
        ev.wait(timeout=10)
    finally:
        srv.shutdown()
        srv.server_close()

    if cb_res.get("error") or not cb_res.get("code"):
        raise RuntimeError(f"OAuth2 authorization failed: {cb_res.get('error') or 'no code returned'}")
    if cb_res.get("state") != state:
        raise RuntimeError("OAuth2 state mismatch during callback.")

    tok_resp = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": cb_res["code"],
            "redirect_uri": redirect_uri,
        },
        timeout=20,
    )
    tok_resp.raise_for_status()
    tj = tok_resp.json()
    if not tj.get("access_token") or not tj.get("refresh_token"):
        raise RuntimeError("Webex OAuth token endpoint did not return access_token and refresh_token.")

    now = int(time.time())
    expires_in = int(tj.get("expires_in") or 1209600)
    r_expires_in = int(tj.get("refresh_token_expires_in") or 7776000)
    return {
        "provider": "webex_official_integration",
        "token_url": TOKEN_URL,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
        "scope": " ".join(OAUTH_SCOPES),
        "access_token": tj["access_token"],
        "refresh_token": tj["refresh_token"],
        "expires_in": expires_in,
        "expires_at": now + expires_in,
        "refresh_token_expires_in": r_expires_in,
        "refresh_token_expires_at": now + r_expires_in,
        "updated_at_epoch": now,
    }


def _provision_webex_web_native(
    page: Any,
    root: Path,
    *,
    mgr: Any,
    kms_store: Any,
    target_env: Path,
) -> dict[str, Any]:
    """Priority #1: Extract native self-refreshing Webex Web OAuth2 + KMS keys without Developer Portal UI."""
    from tools.webex_headless import extract_webex_native_from_page
    from tools.webex_oauth import update_env_access_token

    oauth_payload, kms_keys, uinfo = extract_webex_native_from_page(page, warm_rooms=8)
    mgr._save_oauth_file(oauth_payload)
    if kms_keys:
        kms_store.merge_keys(kms_keys)
    update_env_access_token(oauth_payload["access_token"], target_env)

    # Verify rolling refresh_token works purely in Python against cluster idbroker endpoint
    refreshed_tok = mgr.refresh_access_token()
    me_verify = requests.get(
        "https://webexapis.com/v1/people/me",
        headers={"Authorization": f"Bearer {refreshed_tok}"},
        timeout=12,
    )
    me_verify.raise_for_status()
    me_json = me_verify.json()
    display_name = me_json.get("displayName") or uinfo.get("displayName") or ""
    email = (me_json.get("emails") or [uinfo.get("email") or ""])[0]
    _update_starter_profile_and_state(
        root,
        display_name=display_name,
        email=email,
    )
    return {
        "status": "oauth_configured",
        "oauth_mode": "webex_web_native",
        "has_refresh_token": True,
        "kms_keys_cached": len(kms_keys),
        "user_name": display_name,
        "user_email": email,
    }


def setup_oauth_interactive(
    root: Path,
    *,
    oauth_path: Path | None = None,
    env_path: Path | None = None,
    profile_dir: Path | None = None,
    kms_path: Path | None = None,
    cdp_url: str | None = None,
    mcp_config_path: Path | None = None,
    browse_open_dir: Path | None = None,
    prefer_dev_oauth: bool = False,
    login_timeout: float = 300.0,
    force_reauth: bool = False,
    skip_login: bool = False,
) -> dict[str, Any]:
    """Sign into Webex once via `/browse-open` Native Chrome CDP and configure OAuth2 + KMS."""
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from tools.webex_kms import WebexKmsKeyStore
    from tools.webex_oauth import WebexOAuthManager, update_env_access_token

    target_oauth = oauth_path or (root / ".local" / "webex_oauth.json")
    target_env = env_path or (root / ".env")
    _ = profile_dir  # retained in signature for backward compatibility; onboarding never launches Playwright Chrome
    target_kms = kms_path or (
        (oauth_path.parent / "webex_kms_keys.json") if oauth_path is not None else (root / ".local" / "webex_kms_keys.json")
    )

    mgr = WebexOAuthManager(oauth_path=target_oauth, env_path=target_env)
    kms_store = WebexKmsKeyStore(path=target_kms)
    if not force_reauth and mgr.is_configured():
        try:
            tok = mgr.get_access_token(force_refresh=False)
            me_r = requests.get("https://webexapis.com/v1/people/me", headers={"Authorization": f"Bearer {tok}"}, timeout=10)
            if me_r.ok:
                me_json = me_r.json()
                health = mgr.get_health()
                if health.get("has_refresh_token"):
                    print("[3/5] Existing OAuth2 session with refresh_token is active; skipping Chrome login.")
                    return {
                        "status": "reused_existing_oauth",
                        "oauth_mode": health.get("provider"),
                        "has_refresh_token": True,
                        "user_name": me_json.get("displayName"),
                        "user_email": (me_json.get("emails") or [""])[0],
                    }
        except Exception:
            pass

    if skip_login:
        print("[3/5] Browser login skipped (--skip-login).")
        return {
            "status": "skipped_login",
            "oauth_mode": mgr.get_health().get("provider"),
            "has_refresh_token": bool(mgr.get_health().get("has_refresh_token")),
        }

    # Mandatory `/browse-open` Native Chrome CDP resolution (zero Playwright Chrome launch)
    cdp_info = resolve_browse_open_cdp_endpoint(
        root,
        cdp_url=cdp_url,
        mcp_config_path=mcp_config_path,
        browse_open_dir=browse_open_dir,
        target_url="https://web.webex.com/spaces",
    )
    resolved_cdp = cdp_info["cdp_url"]

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        print(f"[3/5] Attaching to Native Chrome CDP via /browse-open at {resolved_cdp} ...")
        browser = p.chromium.connect_over_cdp(resolved_cdp)
        created_tabs: list[Any] = []
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = next((pg for pg in ctx.pages if (pg.url or "").startswith("https://web.webex.com")), None)
        if page is None:
            page = ctx.new_page()
            created_tabs.append(page)
            page.goto("https://web.webex.com/spaces", wait_until="domcontentloaded", timeout=30000)

        try:
            print(
                f"[3/5] Waiting for Webex Web sign-in in Native Chrome ({resolved_cdp}, timeout: {int(login_timeout)}s)..."
            )
            deadline = time.monotonic() + float(login_timeout)
            logged_in = False
            while time.monotonic() < deadline:
                try:
                    ready = page.evaluate(
                        "() => Boolean(window.webex?.canAuthorize && window.webex?.credentials?.supertoken?.access_token)"
                    )
                    if ready:
                        logged_in = True
                        break
                except Exception:
                    pass
                page.wait_for_timeout(1500)

            if not logged_in:
                raise TimeoutError("Timed out waiting for Webex Web sign-in in Native Chrome.")

            me_info = page.evaluate(
                """async () => {
                    try {
                        const me = await window.webex?.people?.get?.('me');
                        return {
                            displayName: me?.displayName || null,
                            email: (me?.emails && me.emails[0]) || null
                        };
                    } catch (e) {
                        return {displayName: null, email: null};
                    }
                }"""
            )
            user_name = me_info.get("displayName") or ""
            user_email = me_info.get("email") or ""
            print(f"[3/5] Webex Web sign-in detected ({user_name or 'authenticated user'}). Configuring OAuth2...")

            native_error: str | None = None
            if not prefer_dev_oauth:
                try:
                    native_res = _provision_webex_web_native(
                        page,
                        root,
                        mgr=mgr,
                        kms_store=kms_store,
                        target_env=target_env,
                    )
                    native_res["attached_cdp"] = True
                    native_res["cdp_url"] = resolved_cdp
                    native_res["browser_launcher"] = "browse-open"
                    return native_res
                except Exception as exc:
                    native_error = str(exc)
                    print(f"[3/5] Native Webex Web OAuth unavailable ({native_error}); falling back to Developer Portal...")

            dev_page = ctx.new_page()
            created_tabs.append(dev_page)

            try:
                oauth_payload = _automate_developer_oauth(dev_page, root, user_email=user_email)
                mgr._save_oauth_file(oauth_payload)
                update_env_access_token(oauth_payload["access_token"], target_env)
                # Verify rolling refresh_token works purely in Python before disconnecting CDP
                refreshed_tok = mgr.refresh_access_token()
                me_verify = requests.get(
                    "https://webexapis.com/v1/people/me",
                    headers={"Authorization": f"Bearer {refreshed_tok}"},
                    timeout=12,
                )
                me_verify.raise_for_status()
                me_json = me_verify.json()
                _update_starter_profile_and_state(
                    root,
                    display_name=me_json.get("displayName") or user_name,
                    email=(me_json.get("emails") or [user_email])[0],
                )
                return {
                    "status": "oauth_configured",
                    "oauth_mode": "webex_official_integration",
                    "has_refresh_token": True,
                    "attached_cdp": True,
                    "cdp_url": resolved_cdp,
                    "browser_launcher": "browse-open",
                    **({"native_fallback_reason": native_error} if native_error else {}),
                    "user_name": me_json.get("displayName") or user_name,
                    "user_email": (me_json.get("emails") or [user_email])[0],
                }
            except Exception as dev_exc:
                if user_name:
                    _update_starter_profile_and_state(
                        root,
                        display_name=user_name,
                        email=user_email or None,
                    )
                return {
                    "status": "developer_oauth_blocked",
                    "oauth_mode": "cdp_session_only",
                    "has_refresh_token": False,
                    "attached_cdp": True,
                    "cdp_url": resolved_cdp,
                    "browser_launcher": "browse-open",
                    "user_name": user_name or None,
                    "user_email": user_email or None,
                    "warning": str(dev_exc),
                }
        finally:
            for tab in reversed(created_tabs):
                try:
                    tab.close()
                except Exception:
                    pass
            try:
                browser.close()
            except Exception:
                pass


def configure_mcp_client(
    root: Path,
    *,
    mcp_config_path: Path | None = None,
    python_executable: str | None = None,
) -> dict[str, Any]:
    """Register or update `webex_web` inside IDE `mcp_config.json` dynamically for this repo path."""
    target_cfg = mcp_config_path or (Path.home() / ".gemini" / "config" / "mcp_config.json")
    target_cfg.parent.mkdir(parents=True, exist_ok=True)
    mcp_script = (root / "mcp" / "webex_web_mcp.py").resolve()
    py_exe = str(Path(python_executable or sys.executable).resolve())

    data: dict[str, Any] = {}
    if target_cfg.exists():
        try:
            loaded = json.loads(target_cfg.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    prev_env = {}
    if isinstance(servers.get("webex_web"), dict) and isinstance(servers["webex_web"].get("env"), dict):
        prev_env = dict(servers["webex_web"]["env"])
    prev_env.setdefault("WEBEX_CDP_URL", "http://127.0.0.1:4444")

    servers["webex_web"] = {
        "command": py_exe,
        "args": [str(mcp_script)],
        "env": prev_env,
    }
    tmp = target_cfg.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target_cfg)
    print(f"[4/5] Configured MCP server 'webex_web' -> {target_cfg}")
    return {"mcp_config_path": str(target_cfg), "command": py_exe, "script": str(mcp_script)}


async def _run_stdio_smoke_async(
    root: Path,
    *,
    oauth_path: Path | None = None,
    env_path: Path | None = None,
    profile_dir: Path | None = None,
    read_messages: bool = True,
) -> dict[str, Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = dict(os.environ)
    # Force an unreachable CDP port to prove Chrome-independent execution works cleanly
    env["WEBEX_CDP_URL"] = "http://127.0.0.1:4444"
    env.pop("WEBEX_MCP_BACKEND", None)
    if oauth_path is not None:
        env["WEBEX_OAUTH_PATH"] = str(oauth_path)
    if env_path is not None:
        env["WEBEX_ENV_PATH"] = str(env_path)
    if profile_dir is not None:
        env["WEBEX_HEADLESS_PROFILE_DIR"] = str(profile_dir)

    params = StdioServerParameters(
        command=sys.executable,
        args=[str((root / "mcp" / "webex_web_mcp.py").resolve())],
        env=env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools_resp = await session.list_tools()
            tool_names = sorted(t.name for t in tools_resp.tools)

            st_res = json.loads((await session.call_tool("webex_status", {})).content[0].text)
            spaces_res = json.loads(
                (await session.call_tool("webex_list_spaces", {"refresh": True, "limit": 5})).content[0].text
            )
            sample_msg_check: dict[str, Any] | None = None
            items = spaces_res.get("items") or []
            if read_messages and items:
                first = items[0]
                msgs_res = json.loads(
                    (
                        await session.call_tool(
                            "webex_get_messages",
                            {"conversation_id": first["id"], "limit": 3, "max_pages": 1},
                        )
                    ).content[0].text
                )
                sample_msg_check = {
                    "room": first.get("displayName"),
                    "count": msgs_res.get("count"),
                    "verification_status": (msgs_res.get("freshness") or {}).get("verification_status"),
                }

            return {
                "tools_count": len(tool_names),
                "tools": tool_names,
                "status": {
                    "transport": st_res.get("transport"),
                    "rest_connected": st_res.get("rest_connected"),
                    "chrome_cdp_required": st_res.get("chrome_cdp_required"),
                    "me_displayName": (st_res.get("me") or {}).get("displayName"),
                },
                "spaces": {
                    "source": spaces_res.get("source"),
                    "total": spaces_res.get("total"),
                    "verification_status": spaces_res.get("verification_status"),
                },
                "sample_messages": sample_msg_check,
            }


def run_mcp_smoke_test(
    root: Path,
    *,
    oauth_path: Path | None = None,
    env_path: Path | None = None,
    profile_dir: Path | None = None,
) -> dict[str, Any]:
    """Run live read-only MCP stdio smoke test with Chrome closed."""
    print("[5/5] Running Chrome-independent Webex MCP read smoke test ...")
    res = asyncio.run(
        _run_stdio_smoke_async(
            root,
            oauth_path=oauth_path,
            env_path=env_path,
            profile_dir=profile_dir,
            read_messages=True,
        )
    )
    me_name = res["status"].get("me_displayName") or "authenticated user"
    total_spaces = res["spaces"].get("total")
    _update_starter_profile_and_state(
        root,
        smoke_summary=f"Setup & live smoke test PASS ({me_name}, {total_spaces} spaces, Chrome-free REST active)",
    )
    return res


def run_setup(
    root: Path | None = None,
    *,
    skip_install: bool = False,
    skip_login: bool = False,
    skip_smoke: bool = False,
    force_reauth: bool = False,
    login_timeout: float = 300.0,
    mcp_config_path: Path | None = None,
    oauth_path: Path | None = None,
    env_path: Path | None = None,
    profile_dir: Path | None = None,
    cdp_url: str | None = None,
    browse_open_dir: Path | None = None,
    prefer_dev_oauth: bool = False,
) -> dict[str, Any]:
    """Execute end-to-end onboarding pipeline and return structured non-secret report."""
    repo_root = (root or Path(__file__).resolve().parent.parent).resolve()
    deps_res = install_dependencies(
        repo_root,
        skip_install=skip_install,
        mcp_config_path=mcp_config_path,
        browse_open_dir=browse_open_dir,
    )
    ws_res = ensure_workspace_structure(repo_root, env_path=env_path, profile_dir=profile_dir)
    auth_res = setup_oauth_interactive(
        repo_root,
        oauth_path=oauth_path,
        env_path=env_path,
        profile_dir=profile_dir,
        cdp_url=cdp_url,
        mcp_config_path=mcp_config_path,
        browse_open_dir=browse_open_dir,
        prefer_dev_oauth=prefer_dev_oauth,
        login_timeout=login_timeout,
        force_reauth=force_reauth,
        skip_login=skip_login,
    )
    mcp_res = configure_mcp_client(repo_root, mcp_config_path=mcp_config_path)

    smoke_res: dict[str, Any] | None = None
    smoke_error: str | None = None
    if not skip_smoke:
        try:
            smoke_res = run_mcp_smoke_test(
                repo_root,
                oauth_path=oauth_path,
                env_path=env_path,
                profile_dir=profile_dir,
            )
        except Exception as exc:
            smoke_error = str(exc)

    report = {
        "repo_root": str(repo_root),
        "dependencies": deps_res,
        "workspace": ws_res,
        "auth": auth_res,
        "mcp_config": mcp_res,
        "smoke_test": smoke_res,
        "smoke_error": smoke_error,
    }
    print("\n=== Webex Agent Setup Summary ===")
    print("Auth status:", auth_res.get("status"), "| OAuth mode:", auth_res.get("oauth_mode"))
    print("MCP config:", mcp_res.get("mcp_config_path"))
    if smoke_res:
        print(
            "Smoke test: PASS |",
            f"tools={smoke_res['tools_count']} |",
            f"user={smoke_res['status'].get('me_displayName')} |",
            f"spaces={smoke_res['spaces'].get('total')}",
        )
    elif skip_smoke:
        print("Smoke test: SKIPPED")
    else:
        print("Smoke test: BLOCKED/FAIL ->", smoke_error)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Turnkey setup & OAuth onboarding for Webex Agent MCP (requires /browse-open)")
    parser.add_argument("--skip-install", action="store_true", help="Skip pip install (still verifies Python packages & /browse-open)")
    parser.add_argument("--skip-login", action="store_true", help="Skip Webex Chrome login if not configured")
    parser.add_argument("--skip-smoke", action="store_true", help="Skip post-setup MCP read smoke test")
    parser.add_argument("--reauth", action="store_true", help="Force re-authentication even if OAuth2 token is already active")
    parser.add_argument("--login-timeout", type=float, default=300.0, help="Seconds to wait for user Webex login in Native Chrome")
    parser.add_argument("--mcp-config", type=Path, default=None, help="Override target mcp_config.json path")
    parser.add_argument("--oauth-path", type=Path, default=None, help="Override target webex_oauth.json path")
    parser.add_argument("--env-path", type=Path, default=None, help="Override target .env path")
    parser.add_argument("--profile-dir", type=Path, default=None, help="Override local browser profile directory")
    parser.add_argument("--browse-open-dir", type=Path, default=None, help="Override path to installed browse-open skill directory")
    parser.add_argument("--cdp-url", default="", help="Reuse running Native Chrome CDP endpoint opened via /browse-open (e.g. http://127.0.0.1:4444)")
    parser.add_argument("--prefer-dev-oauth", action="store_true", help="Skip Priority #1 native Webex Web OAuth and use Developer Portal integration instead")
    args = parser.parse_args(argv)

    try:
        rep = run_setup(
            skip_install=args.skip_install,
            skip_login=args.skip_login,
            skip_smoke=args.skip_smoke,
            force_reauth=args.reauth,
            login_timeout=args.login_timeout,
            mcp_config_path=args.mcp_config,
            oauth_path=args.oauth_path,
            env_path=args.env_path,
            profile_dir=args.profile_dir,
            cdp_url=(args.cdp_url or None),
            browse_open_dir=args.browse_open_dir,
            prefer_dev_oauth=args.prefer_dev_oauth,
        )
    except BrowseOpenDependencyError as exc:
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        return 2
    except BrowseOpenActionRequiredError as exc:
        print(f"\n[ACTION REQUIRED] {exc}", file=sys.stderr)
        return 3

    if rep.get("smoke_error") and not args.skip_smoke:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
