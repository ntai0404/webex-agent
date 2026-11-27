"""Contract and structural tests for the refactored Specific Agent workspace."""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp"))

import webex_web_mcp as mcp_mod  # noqa: E402


EXPECTED_TOOLS = {
    "webex_status": {"cdp_url"},
    "webex_list_spaces": {"search", "limit", "refresh", "cdp_url"},
    "webex_check_meetings": {"include_calls", "include_calendar", "cdp_url"},
    "webex_recent_updates": {
        "since_date_vn",
        "room_filter",
        "max_rooms",
        "limit_per_room",
        "include_reactions",
        "cdp_url",
    },
    "webex_search_messages": {
        "query",
        "room_name",
        "conversation_id",
        "max_rooms",
        "limit_per_room",
        "max_pages",
        "cdp_url",
    },
    "webex_get_messages": {
        "room_name",
        "conversation_id",
        "limit",
        "max_pages",
        "since_date_vn",
        "until_date_vn",
        "include_reactions",
        "cdp_url",
    },
    "webex_get_thread": {
        "parent_id",
        "room_name",
        "conversation_id",
        "include_reactions",
        "cdp_url",
    },
    "webex_download_attachment": {
        "activity_id",
        "room_name",
        "conversation_id",
        "file_index",
        "output_dir",
        "max_pages",
        "cdp_url",
    },
    "webex_send_message": {
        "text",
        "room_name",
        "conversation_id",
        "parent_id",
        "cdp_url",
    },
}


def test_mcp_tool_contracts():
    tools = {t.name: t for t in mcp_mod.mcp._tool_manager.list_tools()}
    assert set(tools.keys()) == set(EXPECTED_TOOLS.keys())
    for name, expected_params in EXPECTED_TOOLS.items():
        props = set(tools[name].parameters.get("properties", {}).keys())
        assert props == expected_params, f"{name} params mismatch: {props}"


def test_global_mcp_config_matches_live_script():
    cfg_path = Path.home() / ".gemini" / "config" / "mcp_config.json"
    if not cfg_path.exists():
        return
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    srv = (cfg.get("mcpServers") or {}).get("webex_web")
    if not srv:
        return
    configured = Path(srv["args"][0]).resolve()
    # Machine-specific global config: only meaningful when it points at this checkout.
    if configured.parent.parent != ROOT.resolve():
        return
    assert configured == (ROOT / "mcp" / "webex_web_mcp.py").resolve()
    assert configured.exists()


def test_required_workspace_structure_and_no_fake_agents():
    required_paths = [
        "AGENTS.md",
        "README.md",
        "setup.py",
        "requirements-webex.txt",
        ".agents/skills/webex-checkin/SKILL.md",
        ".agents/skills/webex-support-draft/SKILL.md",
        ".agents/skills/verify-evidence/SKILL.md",
        ".agents/playbooks/checkin.md",
        ".agents/playbooks/onboarding.md",
        ".agents/playbooks/investigation.md",
        ".agents/playbooks/verify-and-evidence.md",
        ".agents/playbooks/session-pickup.md",
        ".agents/playbooks/pause-safely.md",
        "tools/README.md",
        "tools/legacy/MANIFEST.md",
        "docs/WORKSPACE_STRUCTURE.md",
    ]
    for rel in required_paths:
        assert (ROOT / rel).exists(), f"Missing required path: {rel}"

    # Rule: do not create fake subagent placeholder files
    assert not (ROOT / ".agents" / "agents").exists()


def test_markdown_relative_links_resolve():
    external_skill_dir = (ROOT / ".agents" / "skills" / "browse-open").resolve()
    md_files = [
        ROOT / "AGENTS.md",
        ROOT / "README.md",
        ROOT / "tools" / "README.md",
        ROOT / "docs" / "WORKSPACE_STRUCTURE.md",
        *(
            p
            for p in (ROOT / ".agents").rglob("*.md")
            if external_skill_dir not in p.resolve().parents and p.resolve() != external_skill_dir
        ),
    ]
    broken = []
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        for m in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
            target = m.group(1)
            if target.startswith(("http://", "https://", "#")):
                continue
            resolved = (md.parent / target).resolve()
            try:
                top = resolved.relative_to(ROOT.resolve()).parts[0]
            except ValueError:
                top = ""
            # context/ and records/ are local-only (gitignored, created by setup.py)
            if top in ("context", "records"):
                continue
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT)} -> {target}")
    assert not broken, f"Broken markdown links: {broken}"


def test_agents_md_poteto_mode_dispatch_and_budget():
    agents_path = ROOT / "AGENTS.md"
    raw = agents_path.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) <= 12000

    for required in (
        "poteto-mode",
        "figure-it-out",
        "Read-Playbook-First",
        "Playbook / Skill Verification Gate",
        ".agents/playbooks/checkin.md",
        ".agents/playbooks/onboarding.md",
        ".agents/playbooks/investigation.md",
        ".agents/playbooks/verify-and-evidence.md",
        ".agents/playbooks/session-pickup.md",
        ".agents/playbooks/pause-safely.md",
        ".agents/skills/webex-checkin/SKILL.md",
        ".agents/skills/webex-support-draft/SKILL.md",
        ".agents/skills/verify-evidence/SKILL.md",
        "python mcp/webex_web_mcp.py",
        "/skill",
        "BLOCKED",
    ):
        assert required in raw, f"AGENTS.md missing poteto-mode requirement: {required}"


def test_cross_harness_cli_runner_and_checkin_fallback_contract(monkeypatch, capsys):
    checkin_raw = (ROOT / ".agents" / "playbooks" / "checkin.md").read_text(encoding="utf-8")
    assert "python mcp/webex_web_mcp.py webex_recent_updates --since_date_vn" in checkin_raw
    assert "helper_unknown_error" in checkin_raw

    captured_kwargs = {}

    def _fake_recent_updates(
        since_date_vn: str = "",
        room_filter: str = "",
        max_rooms: int = 15,
        limit_per_room: int = 20,
        include_reactions: bool = False,
        cdp_url: str = "http://127.0.0.1:4444",
    ):
        captured_kwargs.update(
            {
                "since_date_vn": since_date_vn,
                "room_filter": room_filter,
                "max_rooms": max_rooms,
                "limit_per_room": limit_per_room,
                "include_reactions": include_reactions,
                "cdp_url": cdp_url,
            }
        )
        return {"since_date_vn": since_date_vn, "rooms_matched": 4, "status": "VERIFIED"}

    monkeypatch.setattr(mcp_mod, "webex_recent_updates", _fake_recent_updates)
    rc = mcp_mod._run_cli(
        [
            "webex_recent_updates",
            "--since-date-vn",
            "2026-11-27",
            "--max_rooms",
            "8",
            "--include-reactions",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["since_date_vn"] == "2026-11-27"
    assert out["status"] == "VERIFIED"
    assert captured_kwargs["since_date_vn"] == "2026-11-27"
    assert captured_kwargs["max_rooms"] == 8
    assert captured_kwargs["include_reactions"] is True


def _unwrap_arg_path(raw_val: object) -> str:
    s = str(raw_val or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            s = str(json.loads(s))
        except Exception:
            s = s.strip('"')
    return s.replace("\\", "/").lower()


def audit_playbook_read_before_execution(
    transcript_events: list[dict], expected_playbook: str
) -> tuple[bool, str]:
    """Verify a conversation transcript read `.agents/playbooks/<name>` before executing task tools."""
    target_suffix = f".agents/playbooks/{expected_playbook}".lower()
    playbook_read_step: int | None = None
    first_exec_step: tuple[int, str] | None = None

    for idx, ev in enumerate(transcript_events):
        step = int(ev.get("step_index", idx))
        for tc in ev.get("tool_calls") or []:
            tname = tc.get("name", "")
            args = tc.get("args") or {}
            if tname == "read_file":
                norm_path = _unwrap_arg_path(args.get("Path"))
                if norm_path.endswith(target_suffix):
                    if playbook_read_step is None:
                        playbook_read_step = step
                    continue
                if "/.agents/" not in norm_path and not norm_path.endswith("/agents.md"):
                    if first_exec_step is None:
                        first_exec_step = (step, f"read_file:{norm_path}")
            elif tname in {"run_command", "call_mcp_tool", "edit_file", "write_file", "send_message"}:
                if first_exec_step is None:
                    first_exec_step = (step, tname)

    if playbook_read_step is None:
        return False, f"UNREAD_CLAIMED_PLAYBOOK: {expected_playbook} was never opened via read_file"
    if first_exec_step is not None and playbook_read_step > first_exec_step[0]:
        return (
            False,
            f"READ_AFTER_EXECUTION: {expected_playbook} read at step {playbook_read_step} after {first_exec_step[1]} at step {first_exec_step[0]}",
        )
    return True, f"PASS: {expected_playbook} read at step {playbook_read_step} before execution"


def test_transcript_playbook_read_before_execution_audit():
    # Regression 1: agent cites investigation.md after reading target files / running pytest without opening playbook.
    unread_events = [
        {"step_index": 1, "tool_calls": [{"name": "read_file", "args": {"Path": '"c:\\\\repo\\\\AGENTS.md"'}}]},
        {"step_index": 3, "tool_calls": [{"name": "read_file", "args": {"Path": '"c:\\\\repo\\\\tests\\\\test_workspace_contract.py"'}}]},
        {"step_index": 5, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest"}}]},
        {"step_index": 7, "tool_calls": [{"name": "send_message", "args": {"Message": "Applied investigation.md"}}]},
    ]
    ok_unread, msg_unread = audit_playbook_read_before_execution(unread_events, "investigation.md")
    assert not ok_unread and "UNREAD_CLAIMED_PLAYBOOK" in msg_unread

    # Regression 2: agent executes run_command / target read before reading playbook.
    late_events = [
        {"step_index": 1, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "dir"}}]},
        {"step_index": 3, "tool_calls": [{"name": "read_file", "args": {"Path": "c:/repo/.agents/playbooks/checkin.md"}}]},
    ]
    ok_late, msg_late = audit_playbook_read_before_execution(late_events, "checkin.md")
    assert not ok_late and "READ_AFTER_EXECUTION" in msg_late

    # Positive case: agent opens playbook BEFORE first target read or command execution.
    valid_events = [
        {"step_index": 1, "tool_calls": [{"name": "read_file", "args": {"Path": '"c:\\\\repo\\\\AGENTS.md"'}}]},
        {"step_index": 3, "tool_calls": [{"name": "read_file", "args": {"Path": '"c:\\\\repo\\\\.agents\\\\playbooks\\\\investigation.md"'}}]},
        {"step_index": 5, "tool_calls": [{"name": "read_file", "args": {"Path": '"c:\\\\repo\\\\tests\\\\test_workspace_contract.py"'}}]},
        {"step_index": 7, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest"}}]},
    ]
    ok_valid, msg_valid = audit_playbook_read_before_execution(valid_events, "investigation.md")
    assert ok_valid and msg_valid.startswith("PASS:")
