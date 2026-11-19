# Workspace Structure & Architecture Guide (`webex-agent`)

- **Updated:** `2026-11-19 11:55 +07:00`
- **Root:** `<workspace-root>`
- **Template Reference:** [`docs/SPECIFIC_AGENT_TEMPLATE.md`](SPECIFIC_AGENT_TEMPLATE.md)

---

## 1. Orchestration Flow

```text
AGENTS.md (always-on rules, safety gates, playbook router)
  ├──► context/ (STATE, DECISIONS, PROFILE, domain-overview, directory, datasets, handoffs)
  ├──► .agents/skills/ (webex-checkin, webex-support-draft, verify-evidence)
  ├──► .agents/playbooks/ (checkin, investigation, verify-and-evidence, session-pickup, pause-safely)
  ├──► mcp/webex_web_mcp.py (9-tool MCP router) ──► tools/webex_oauth.py + webex_rest.py (REST primary) + webex_headless.py (calendar/calls fallback) + tools/cli/
  └──► records/ (decisions.tsv, transcripts/, reports/, evidence/, MANIFEST.json) + tests/
```

- **`.agents/agents/` intentionally omitted:** No active multi-agent workflow currently consumes file-backed custom subagent specs; per policy, no placeholder role files were created.

---

## 2. Before / After Mapping

| Before Refactor | After Refactor | Lifecycle / Action |
| :--- | :--- | :--- |
| `data/` (`7` files, `5.48 MB`) | `context/datasets/` | Moved — domain reference datasets |
| *(inline in `AGENTS.md` / session memory)* | `context/{STATE,DECISIONS,PROFILE,domain-overview,directory}.md`, `context/handoffs/` | Created from verified session/workspace evidence |
| `.agents/skills/webex-checkin/` | `.agents/skills/{webex-checkin,webex-support-draft,verify-evidence}/` | Updated & expanded |
| *(none)* | `.agents/playbooks/{checkin,investigation,verify-and-evidence,session-pickup,pause-safely}.md` | Created |
| `scripts/webex/` (`11` files) | `tools/cli/` (`11` files) | Moved — updated `find_support_requests.py` output path to `records/reports/` |
| `scripts/auth_legacy/` (`12` files) | `tools/legacy/auth/` (`12` files) | Moved + `MANIFEST.md` |
| `scripts/archive/` (`69` files) | `tools/legacy/archive/` (`69` files) | Moved + updated `auto_classify.py` & `update_to_trinh_md.py` paths |
| `logs/rooms/` (`17` files) | `records/transcripts/` (`17` files) | Moved — historical Webex room/DM transcripts |
| `logs/analysis/` (`15` files) | `records/reports/` (`15` files) | Moved — historical reports |
| `logs/legacy_evidence/` (`98` files, `7.93 MB`) | `records/evidence/legacy_2026Q3/` (`98` files) | Moved — preserved business evidence + `records/MANIFEST.json` |
| `LEGACY_CLEANUP_REPORT.md`, `SPECIFIC_AGENT_TEMPLATE.md` | `docs/` | Moved + added `docs/WORKSPACE_STRUCTURE.md` |
| `bot_profile/` (`949` files, `205.29 MB`) | `.local/bot_profile/` (`949` files) | Moved intact to gitignored local runtime area |
| `tmp/` (`0` files) | `.local/tmp/` | Moved |
| `mcp/` (`webex_web_mcp.py`, `README.md`) | **`mcp/` (kept in place)** | **Deferred move (`tools/mcp/`)** — see Section 3 |
| `downloads/` (`227` files, `969.19 MB`) | **`downloads/` (kept in place + cataloged)** | Preserved with lifecycle metadata in `records/evidence/downloads_catalog.json` |

---

## 3. Deferred Moves & Blockers (Safe Retention Policy)

1. **`mcp/webex_web_mcp.py` kept at `mcp/` (Blocker: IDE MCP hot-reload):**
   - Antigravity IDE (`agy.exe`) spawns the MCP host process at startup pointing to `mcp/webex_web_mcp.py` and does not support programmatic hot-reload from CLI (`agy.exe mcp disable/enable` edits JSON only).
   - Moving `mcp/webex_web_mcp.py` → `tools/mcp/webex_web_mcp.py` mid-session would break live 9-tool verification against the running host PID until a manual IDE restart.
   - **When ready to move `mcp/` → `tools/mcp/`:** move the folder, update `DEFAULT_DOWNLOAD_DIR`, update `~/.gemini/config/mcp_config.json`, update `tests/test_webex_web_mcp.py` & `tests/test_workspace_contract.py`, then restart IDE.
2. **`downloads/` kept at `downloads/` (gitignored local downloads & archives):**
   - Holds local attachment downloads (`downloads/webex_mcp/`) and any local archives (excluded from Git via `.gitignore`).
3. **Local gitignored state & parallel directories untouched:**
   - Sibling/reference workspaces outside `<workspace-root>` are read-only and never modified.
   - `.local/` (OAuth store, KMS key cache, local browser profile) and `tools/legacy/` (`auth/` and `archive/`) remain gitignored on local disk.

---

## 4. Handoff Guide for Next Agent

1. Read [`../AGENTS.md`](../AGENTS.md), [`../context/STATE.md`](../context/STATE.md), and any latest notes under [`../context/handoffs/`](../context/handoffs/).
2. Verify live MCP session with `webex_status` (runs via Official OAuth2 REST without requiring Chrome CDP).
3. Follow `.agents/playbooks/checkin.md` for Webex check-ins or `.agents/playbooks/verify-and-evidence.md` before reporting any completion.
