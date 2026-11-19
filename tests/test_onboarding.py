"""Unit and clean-clone isolation tests for setup.py and tools/webex_onboarding.py."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import setup as root_setup  # noqa: E402
from tools import webex_onboarding as onb  # noqa: E402


def _make_minimal_clean_repo(repo_dir: Path) -> None:
    (repo_dir / "mcp").mkdir(parents=True, exist_ok=True)
    (repo_dir / "mcp" / "webex_web_mcp.py").write_text("# stub mcp\n", encoding="utf-8")
    (repo_dir / ".env.example").write_text("WEBEX_ACCESS_TOKEN=\nWEBEX_EMAIL=\n", encoding="utf-8")
    (repo_dir / "requirements-webex.txt").write_text("requests>=2.31\n", encoding="utf-8")


def _make_fake_browse_open_skill(skill_dir: Path) -> Path:
    (skill_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("---\nname: browse-open\n---\n", encoding="utf-8")
    (skill_dir / "scripts" / "browse-open.mjs").write_text("// stub cli\n", encoding="utf-8")
    (skill_dir / "scripts" / "mcp-server.mjs").write_text("// stub mcp\n", encoding="utf-8")
    return skill_dir


class _FakeCdpPage:
    def __init__(self, display_name: str, email: str, url: str = "https://web.webex.com/spaces"):
        self.url = url
        self._display_name = display_name
        self._email = email
        self.closed = False

    def goto(self, url, **kw):
        self.url = url

    def evaluate(self, script):
        if "canAuthorize" in script:
            return True
        return {"displayName": self._display_name, "email": self._email}

    def wait_for_timeout(self, ms):
        return None

    def close(self):
        self.closed = True


class _FakeCdpBrowser:
    def __init__(self, page: _FakeCdpPage):
        self.page = page
        self.created_tabs: list[_FakeCdpPage] = []
        self.disconnected = False

        class _Ctx:
            def __init__(self, outer):
                self.pages = [outer.page]
                self._outer = outer

            def new_page(self):
                pg = _FakeCdpPage(self._outer.page._display_name, self._outer.page._email, url="about:blank")
                self._outer.created_tabs.append(pg)
                return pg

        self.contexts = [_Ctx(self)]

    def close(self):
        self.disconnected = True


class _FakeCdpPlaywright:
    def __init__(self, browser: _FakeCdpBrowser):
        self.browser = browser
        self.connected_urls: list[str] = []

        class _Chromium:
            def __init__(self, outer):
                self._outer = outer

            def connect_over_cdp(self, url: str):
                self._outer.connected_urls.append(url)
                return self._outer.browser

            def launch_persistent_context(self, *a, **kw):
                raise AssertionError("Onboarding MUST NOT launch Chrome via Playwright!")

        self.chromium = _Chromium(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_ensure_workspace_structure_creates_missing_and_preserves_existing(tmp_path: Path):
    repo = tmp_path / "clean_repo"
    _make_minimal_clean_repo(repo)
    existing_state = repo / "context" / "STATE.md"
    existing_state.parent.mkdir(parents=True, exist_ok=True)
    existing_state.write_text("# Custom User State\nKeep me intact.\n", encoding="utf-8")

    res = onb.ensure_workspace_structure(repo)
    assert (repo / "context" / "DECISIONS.md").exists()
    assert (repo / "context" / "PROFILE.md").exists()
    assert (repo / "context" / "domain-overview.md").exists()
    assert (repo / "context" / "directory.md").exists()
    assert (repo / "context" / "handoffs").is_dir()
    assert (repo / "records" / "decisions.tsv").exists()
    assert (repo / "records" / "MANIFEST.json").exists()
    assert (repo / "records" / "evidence" / "downloads_catalog.json").exists()
    assert (repo / "downloads" / "webex_mcp").is_dir()
    assert (repo / ".local" / "webex_runtime_profile").is_dir()
    assert (repo / ".env").exists()
    assert "Keep me intact." in existing_state.read_text(encoding="utf-8")
    assert res["created_files"]


def test_configure_mcp_client_merges_existing_servers_with_repo_paths(tmp_path: Path):
    repo = tmp_path / "cloned_webex_agent"
    _make_minimal_clean_repo(repo)
    cfg_path = tmp_path / "home" / ".gemini" / "config" / "mcp_config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({"mcpServers": {"other_tool": {"command": "node", "args": ["other.js"]}}}),
        encoding="utf-8",
    )

    out = onb.configure_mcp_client(repo, mcp_config_path=cfg_path, python_executable=sys.executable)
    parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "other_tool" in parsed["mcpServers"]
    srv = parsed["mcpServers"]["webex_web"]
    assert Path(srv["args"][0]).resolve() == (repo / "mcp" / "webex_web_mcp.py").resolve()
    assert Path(out["script"]).resolve() == (repo / "mcp" / "webex_web_mcp.py").resolve()


def test_setup_oauth_interactive_reuses_valid_oauth_and_handles_blocked_dev_portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = tmp_path / "clean_repo"
    _make_minimal_clean_repo(repo)
    onb.ensure_workspace_structure(repo)
    oauth_path = repo / ".local" / "webex_oauth.json"
    env_path = repo / ".env"
    oauth_path.write_text(
        json.dumps(
            {
                "provider": "webex_official_integration",
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "tok_ok",
                "refresh_token": "ref_ok",
                "expires_at": int(time.time()) + 3600,
                "refresh_token_expires_at": int(time.time()) + 86400,
            }
        ),
        encoding="utf-8",
    )

    class _FakeResp:
        ok = True
        status_code = 200

        def json(self):
            return {"displayName": "New User", "emails": ["newuser@example.org"]}

    monkeypatch.setattr("tools.webex_onboarding.requests.get", lambda *a, **kw: _FakeResp())
    reused = onb.setup_oauth_interactive(
        repo,
        oauth_path=oauth_path,
        env_path=env_path,
        profile_dir=repo / ".local" / "webex_runtime_profile",
    )
    assert reused["status"] == "reused_existing_oauth"
    assert reused["has_refresh_token"] is True
    assert reused["user_name"] == "New User"

    # Also verify graceful fallback when enterprise Developer Portal blocks OAuth integration creation
    skill_dir = _make_fake_browse_open_skill(repo / ".agents" / "skills" / "browse-open")
    fake_browser = _FakeCdpBrowser(_FakeCdpPage("Org User", "orguser@example.com"))
    fake_pw = _FakeCdpPlaywright(fake_browser)
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: fake_pw)
    monkeypatch.setattr("tools.webex_onboarding._is_cdp_available", lambda url: url == "http://127.0.0.1:4444")
    monkeypatch.setattr(
        "tools.webex_onboarding._provision_webex_web_native",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("native unavailable")),
    )
    monkeypatch.setattr(
        "tools.webex_onboarding._automate_developer_oauth",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Developer portal disabled by org")),
    )
    fallback = onb.setup_oauth_interactive(
        repo,
        oauth_path=repo / ".local" / "missing_oauth.json",
        env_path=env_path,
        cdp_url="http://127.0.0.1:4444",
        browse_open_dir=skill_dir,
        force_reauth=True,
    )
    assert fallback["status"] == "developer_oauth_blocked"
    assert fallback["oauth_mode"] == "cdp_session_only"
    assert fallback["browser_launcher"] == "browse-open"
    assert fallback["has_refresh_token"] is False
    assert fallback["user_name"] == "Org User"
    assert fake_pw.connected_urls == ["http://127.0.0.1:4444"]
    assert fake_browser.disconnected is True
    assert all(tab.closed for tab in fake_browser.created_tabs)


def test_oauth_callback_server_and_interactive_token_provisioning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import urllib.request

    repo = tmp_path / "clean_repo"
    _make_minimal_clean_repo(repo)
    onb.ensure_workspace_structure(repo)
    (repo / ".env").write_text("WEBEX_ACCESS_TOKEN=old_tok\nCUSTOM_KEEP=preserved_val\n", encoding="utf-8")

    port = onb.find_free_port(0)
    srv, ev, cb_res = onb._start_oauth_callback_server(port)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?code=auth_code_123&state=st_abc", timeout=5) as resp:
            assert resp.status == 200
            assert b"Webex OAuth completed" in resp.read()
        assert ev.wait(timeout=3)
        assert cb_res["code"] == "auth_code_123"
        assert cb_res["state"] == "st_abc"
    finally:
        srv.shutdown()
        srv.server_close()

    skill_dir = _make_fake_browse_open_skill(repo / ".agents" / "skills" / "browse-open")
    fake_browser = _FakeCdpBrowser(_FakeCdpPage("Clean User", "clean@example.org"))
    fake_pw = _FakeCdpPlaywright(fake_browser)
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: fake_pw)
    monkeypatch.setattr("tools.webex_onboarding._is_cdp_available", lambda url: url == "http://127.0.0.1:4444")
    monkeypatch.setattr(
        "tools.webex_onboarding._provision_webex_web_native",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("native unavailable")),
    )
    now = int(time.time())
    monkeypatch.setattr(
        "tools.webex_onboarding._automate_developer_oauth",
        lambda *a, **kw: {
            "provider": "webex_official_integration",
            "token_url": onb.TOKEN_URL,
            "redirect_uri": "http://127.0.0.1:4449/callback",
            "client_id": "cid_clean",
            "client_secret": "csec_clean",
            "scope": " ".join(onb.OAUTH_SCOPES),
            "access_token": "tok_initial",
            "refresh_token": "ref_initial",
            "expires_in": 1209600,
            "expires_at": now + 1209600,
            "refresh_token_expires_in": 7776000,
            "refresh_token_expires_at": now + 7776000,
            "updated_at_epoch": now,
        },
    )

    class _RefreshResp:
        ok = True
        status_code = 200
        text = "{}"

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "access_token": "tok_refreshed",
                "refresh_token": "ref_rotated",
                "expires_in": 1209600,
                "refresh_token_expires_in": 7776000,
            }

    class _MeResp:
        ok = True
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"displayName": "Clean User", "emails": ["clean@example.org"]}

    monkeypatch.setattr("tools.webex_oauth.requests.post", lambda *a, **kw: _RefreshResp())
    monkeypatch.setattr("tools.webex_onboarding.requests.get", lambda *a, **kw: _MeResp())

    oauth_path = repo / ".local" / "webex_oauth.json"
    env_path = repo / ".env"
    res = onb.setup_oauth_interactive(
        repo,
        oauth_path=oauth_path,
        env_path=env_path,
        cdp_url="http://127.0.0.1:4444",
        browse_open_dir=skill_dir,
    )
    assert res["status"] == "oauth_configured"
    assert res["browser_launcher"] == "browse-open"
    assert res["has_refresh_token"] is True
    assert res["user_name"] == "Clean User"
    assert fake_browser.disconnected is True

    saved_oauth = json.loads(oauth_path.read_text(encoding="utf-8"))
    assert saved_oauth["access_token"] == "tok_refreshed"
    assert saved_oauth["refresh_token"] == "ref_rotated"
    env_txt = env_path.read_text(encoding="utf-8")
    assert "WEBEX_ACCESS_TOKEN=tok_refreshed" in env_txt
    assert "CUSTOM_KEEP=preserved_val" in env_txt
    assert "Clean User" in (repo / "context" / "PROFILE.md").read_text(encoding="utf-8")


def test_setup_py_entrypoint_has_no_side_effects_on_import(monkeypatch: pytest.MonkeyPatch):
    called = {}
    monkeypatch.setattr("tools.webex_onboarding.main", lambda argv=None: (called.update({"argv": argv}) or 0))
    assert root_setup.main(["--skip-install", "--skip-login", "--skip-smoke"]) == 0
    assert called["argv"] == ["--skip-install", "--skip-login", "--skip-smoke"]


def test_clean_clone_has_no_author_personal_dependency_in_onboarding():
    raw_onb = (ROOT / "tools" / "webex_onboarding.py").read_text(encoding="utf-8")
    raw_setup = (ROOT / "setup.py").read_text(encoding="utf-8")
    # Build author-specific markers dynamically so this test file itself stays generic
    markers = (
        "ntai" + "04042004",
        "Nguyễn " + "Xuân",
        "AAA " + "TAI",
        "SINH" + "VIEN",
        "sea" + "bank.com.vn",
        "sea" + "uat.com.vn",
    )
    for forbidden in markers:
        assert forbidden not in raw_onb, f"Found author-specific marker in onboarding: {forbidden}"
        assert forbidden not in raw_setup, f"Found author-specific marker in setup.py: {forbidden}"


def test_missing_browse_open_reports_dependency_error_without_playwright_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    repo = tmp_path / "clean_repo_no_browse_open"
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir(parents=True, exist_ok=True)
    _make_minimal_clean_repo(repo)
    onb.ensure_workspace_structure(repo)

    monkeypatch.delenv("BROWSE_OPEN_SKILL_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(
        "tools.webex_headless.launch_persistent_context",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Must NEVER fall back to Playwright Chrome!")),
    )

    with pytest.raises(onb.BrowseOpenDependencyError, match="MISSING_DEPENDENCY: browse-open"):
        onb.install_dependencies(repo, skip_install=True, mcp_config_path=fake_home / "mcp_config.json")

    with pytest.raises(onb.BrowseOpenDependencyError, match="MISSING_DEPENDENCY: browse-open"):
        onb.setup_oauth_interactive(
            repo,
            oauth_path=repo / ".local" / "webex_oauth.json",
            env_path=repo / ".env",
            mcp_config_path=fake_home / "mcp_config.json",
        )

    with pytest.raises(onb.BrowseOpenDependencyError, match="MISSING_DEPENDENCY: browse-open"):
        onb.run_setup(
            root=repo,
            skip_install=True,
            skip_smoke=True,
            mcp_config_path=fake_home / "mcp_config.json",
        )

    rc = onb.main(
        [
            "--skip-install",
            "--skip-smoke",
            "--browse-open-dir",
            str(tmp_path / "nonexistent_browse_open"),
            "--mcp-config",
            str(fake_home / "mcp_config.json"),
            "--oauth-path",
            str(repo / ".local" / "webex_oauth.json"),
            "--env-path",
            str(repo / ".env"),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "MISSING_DEPENDENCY: browse-open" in captured.err
    assert onb.BROWSE_OPEN_REPO_URL in captured.err


def test_browse_open_doctor_open_action_launches_native_chrome_via_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = tmp_path / "repo_with_bo"
    _make_minimal_clean_repo(repo)
    skill_dir = _make_fake_browse_open_skill(repo / ".agents" / "skills" / "browse-open")

    cli_calls: list[list[str]] = []
    cdp_ready = {"open": False}

    def _fake_cli(cli_script: str, cli_args: list[str], **kw):
        cli_calls.append(list(cli_args))
        if cli_args == ["doctor"]:
            return {
                "schemaVersion": 1,
                "status": "PASS",
                "command": "doctor",
                "data": {
                    "instances": [],
                    "nextAction": {
                        "action": "OPEN",
                        "tool": "open",
                        "arguments": {
                            "browser": "chrome",
                            "userDataDir": str(tmp_path / "Profile-agis"),
                            "profileDirectory": "Profile 1",
                            "port": "4444",
                            "url": "about:blank",
                        },
                    },
                },
            }
        assert cli_args[0] == "open"
        assert "https://web.webex.com/spaces" in cli_args
        cdp_ready["open"] = True
        return {
            "schemaVersion": 1,
            "status": "PASS",
            "command": "open",
            "data": {"endpoint": "http://127.0.0.1:4444"},
        }

    monkeypatch.setattr("tools.webex_onboarding.shutil.which", lambda name: "node" if name == "node" else None)
    monkeypatch.setattr("tools.webex_onboarding.run_browse_open_cli", _fake_cli)
    monkeypatch.setattr("tools.webex_onboarding._is_cdp_available", lambda url: cdp_ready["open"] and url == "http://127.0.0.1:4444")

    res = onb.resolve_browse_open_cdp_endpoint(repo, browse_open_dir=skill_dir)
    assert res["cdp_url"] == "http://127.0.0.1:4444"
    assert res["opened_via_browse_open"] is True
    assert res["reused_existing_cdp"] is False
    assert cli_calls[0] == ["doctor"]
    assert cli_calls[1][0] == "open"


def test_browse_open_doctor_ask_profile_raises_action_required_without_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = tmp_path / "repo_ask_profile"
    _make_minimal_clean_repo(repo)
    skill_dir = _make_fake_browse_open_skill(repo / ".agents" / "skills" / "browse-open")

    monkeypatch.setattr("tools.webex_onboarding.shutil.which", lambda name: "node" if name == "node" else None)
    monkeypatch.setattr("tools.webex_onboarding._is_cdp_available", lambda url: False)
    monkeypatch.setattr(
        "tools.webex_onboarding.run_browse_open_cli",
        lambda *a, **kw: {
            "schemaVersion": 1,
            "status": "PASS",
            "command": "doctor",
            "data": {
                "instances": [],
                "nextAction": {"action": "ASK_SOURCE_PROFILE", "tool": "copy-profile", "arguments": {}},
            },
        },
    )

    with pytest.raises(onb.BrowseOpenActionRequiredError, match="ASK_SOURCE_PROFILE"):
        onb.resolve_browse_open_cdp_endpoint(repo, browse_open_dir=skill_dir)
