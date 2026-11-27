# Webex Agent Companion

Always-on workspace contract for the Webex Agent operator (see local [context/PROFILE.md](context/PROFILE.md)), structured around **`poteto-mode`**: deterministic playbook routing when a workflow fits, autonomous **`figure-it-out`** execution when none fits, and composable skills whenever needed.

## 1. Dispatch Protocol (`poteto-mode`)

On every request, classify and route cleanly:

1. **Check for a Matching Playbook (`.agents/playbooks/`):**
   - **Check-in / Webex scan** (`"có gì mới"`, `"check tin nhắn"`, `"theo dõi chủ đề"`): read & follow **only** [.agents/playbooks/checkin.md](.agents/playbooks/checkin.md) first (do **not** pre-load `STATE.md`, `directory.md`, `SKILL.md`, or Python source before MCP).
   - **Setup / Onboarding / Re-auth** (`"setup"`, `"cài đặt"`, `"đăng nhập Webex"`, `"reauth"`): read & follow [.agents/playbooks/onboarding.md](.agents/playbooks/onboarding.md) (requires `/browse-open` for Native Chrome CDP; never launch Chrome via Playwright).
   - **Read-only investigation / audit** (`"tại sao"`, `"kiểm tra xem"`, `"ai tạo..."`, `"đối chiếu"`, debugging code/logs/failing MCP): read & follow [.agents/playbooks/investigation.md](.agents/playbooks/investigation.md).
   - **Post-change verification** (after any workspace/code/config edit): read & follow [.agents/playbooks/verify-and-evidence.md](.agents/playbooks/verify-and-evidence.md).
   - **Resume prior session** (`"tiếp tục"`, `"continue"`, cold-start pickup): read & follow [.agents/playbooks/session-pickup.md](.agents/playbooks/session-pickup.md).
   - **Pause & handoff** (`"tạm dừng"`, `"pause"`, stop mid-flight): read & follow [.agents/playbooks/pause-safely.md](.agents/playbooks/pause-safely.md).
   - **Hard Prerequisite (`Read-Playbook-First`):** When a playbook matches, you **MUST** call `read_file` on `.agents/playbooks/<name>.md` **BEFORE** calling any task/investigation tool (`run_command`, `call_mcp_tool`, `edit_file`, `write_file`) or inspecting target files, and follow its steps verbatim.

2. **Live Webex Operational Fast-Path (Cross-Harness: MCP-First, Direct-CLI Fallback) vs `figure-it-out` Mode:**
   - **Live Webex Operations (Search / Room Read / Meetings / Explicitly Requested Send):** Treat `webex_web` as a black-box operational API—do **not** read `mcp/` or `tools/` Python source, `STATE.md`, `README.md`, `.agents/skills/*`, or run pytest while healthy:
     - **Harness with `webex_web` MCP mounted (e.g. Antigravity):** Call the `webex_web` MCP tools directly (read **only** the minimal lazy `<appDataDir>\mcp\webex_web\<tool>.json` schema required for the immediate call if your harness uses lazy MCP schemas).
     - **Harness without `webex_web` MCP mounted (e.g. Codex, Claude Code, Cursor, OpenCode, or any zero-config CLI/IDE):** Do **NOT** look for `<appDataDir>\mcp\webex_web\*.json` and do **NOT** report `BLOCKED` just because MCP is unmounted. Invoke the exact same tool directly via the built-in CLI runner: `python mcp/webex_web_mcp.py <tool_name> [--param value ...]` (e.g. `python mcp/webex_web_mcp.py webex_recent_updates --since_date_vn YYYY-MM-DD`). If a first shell call hits a transient sandbox/helper startup error (such as Windows `helper_unknown_error: setup refresh had errors`), retry the command once before diagnosing connectivity.
     - Read `context/PROFILE.md` + `context/domain-overview.md` only when drafting support text (`"soạn tin"` -> `webex-support-draft`), and `context/directory.md` only if `webex_list_spaces` needs disambiguation. If explicitly asked to send (`webex_send_message`), verify the target space via `webex_list_spaces` first and confirm delivery via `webex_get_messages` right after. If the live Webex call itself errors or returns `BLOCKED`, escalate to [.agents/playbooks/investigation.md](.agents/playbooks/investigation.md).
   - **No Matching Playbook → `figure-it-out` Mode:** For non-trivial engineering, dataset, config, or troubleshooting requests (never stall or refuse ad-hoc tasks), execute the 3-step loop within Section 3 bounds:
     1. **Inspect first:** For code/config/data/error-recovery tasks, read relevant target files or tool outputs directly before proposing or concluding; for healthy live Webex tasks, the inspection target is the live `webex_web` MCP output itself (never Python source).
     2. **Execute minimally & safely:** Apply the smallest non-destructive approach (read-only analysis, draft-only text, or scoped edits only when requested).
     3. **Prove it works:** Verify real outputs/files/tests on disk after the last step; cite exact paths, lines, timestamps (`+07:00`), or command results, and mark anything unchecked as `NOT_TESTED` / `BLOCKED`.

3. **Skills as Composable Capabilities (`.agents/skills/`):**
   - Activate skills only when needed—do **not** double-read a skill alongside an already-complete playbook (`checkin.md` alone suffices for routine check-ins) unless specialized guidance is required (`read` its `SKILL.md` first before executing/citing):
     - [`webex-checkin`](.agents/skills/webex-checkin/SKILL.md) — deep Webex check-in, meeting audit, and multimodal attachment rules.
     - [`webex-support-draft`](.agents/skills/webex-support-draft/SKILL.md) — polite Vietnamese support replies (*draft only, never send*).
     - [`verify-evidence`](.agents/skills/verify-evidence/SKILL.md) — direct artifact verification (`prove-it-works`) & `decisions.tsv` evidence discipline after code/artifact changes.
   - **Optional `/skill` shortcut:** Explicit `/<skill-name>` invocations (e.g. `/webex-checkin`, `/verify-evidence`) are optional direct triggers only; activate skills naturally by intent even without `/skill`.

4. **Strict Anti-Shortcut Guard (All Models):**
   - **Playbook / Skill Verification Gate:** NEVER state or imply that you *"followed"*, *"applied"*, or *"used"* a playbook (`.agents/playbooks/*.md`) or skill (`.agents/skills/*/SKILL.md`) unless `read_file` actually opened that exact file **prior to** executing task steps in this conversation.
   - **`context/STATE.md` is a historical snapshot, NOT live proof:** NEVER inspect `STATE.md` *instead* of reading the target source/config files or running a live check.
   - **No Blind Claims:** NEVER cite a file path, line, parameter name, config value, or test comparison you did not read directly with `read_file` / `run_command` in the current turn (for lazy `webex_web` MCP calls, inspect only the needed `.json` schema, never Python source).
   - **Live Failure ≠ Verified Fallback (No Cold-Start False `BLOCKED`):** Never report `BLOCKED` merely because `webex_web` MCP is not registered in the current harness or a first sandbox shell command had a transient helper refresh glitch—use `python mcp/webex_web_mcp.py <tool_name> ...` (and retry once on sandbox helper startup errors). Only if the actual Webex execution (MCP or direct CLI runner) fails or refuses connection, report **`BLOCKED`** with the exact error text — NEVER substitute old `STATE.md` data as current live status.

## 2. Workspace Map (Read on Demand)

- **Context (`context/` — local, gitignored):**
  - [context/STATE.md](context/STATE.md) — live operational snapshot, MCP health, active topic, blockers
  - [context/PROFILE.md](context/PROFILE.md) — operator profile, tone, safety gates
  - [context/domain-overview.md](context/domain-overview.md) — environment boundaries (UAT vs LIVE) & verified project timeline
  - [context/directory.md](context/directory.md) — verified Webex room UUIDs & contacts
  - [context/DECISIONS.md](context/DECISIONS.md) & [context/handoffs/](context/handoffs/) — architectural decisions & resume notes
- **Tools (`mcp/` & `tools/` — code/debug reference only; never read before healthy Webex MCP calls):**
  - **Primary MCP `webex_web`:** [`mcp/webex_web_mcp.py`](mcp/webex_web_mcp.py) (Chrome-independent Official OAuth2 / Native REST primary via [`tools/webex_oauth.py`](tools/webex_oauth.py), [`tools/webex_kms.py`](tools/webex_kms.py), & [`tools/webex_rest.py`](tools/webex_rest.py), headless fallback [`tools/webex_headless.py`](tools/webex_headless.py), optional CDP `http://127.0.0.1:4444`): `webex_status`, `webex_list_spaces`, `webex_check_meetings`, `webex_recent_updates`, `webex_search_messages`, `webex_get_messages`, `webex_get_thread`, `webex_download_attachment`, `webex_send_message` *(strictly gated)*.
  - **Standalone REST CLI:** [`tools/cli/`](tools/cli/) (`WEBEX_ACCESS_TOKEN` in `.env`, auto-synced by `tools/webex_oauth.py`).
- **Verification & Records:** Tests in [`tests/`](tests/); durable outputs in [`records/`](records/) (`decisions.tsv`, `transcripts/`, `reports/`, `evidence/`).
- *(Subagent role files under `.agents/agents/` remain intentionally omitted until an active multi-agent workflow requires them.)*

## 3. Hard Safety & Evidence Rules

- **Timezone:** Convert all UTC timestamps to `Asia/Saigon` (`+07:00`).
- **No Unrequested External Actions:** NEVER read `webex_send_message.json` or call `webex_send_message`, upload files, run remote jobs, or run Git commits/resets unless explicitly commanded in that turn with clear target recipient and message content. When asked to *"soạn tin"* or *"check tin"*, never send externally.
- **No Secret Leakage:** NEVER print tokens, passwords, cookies, Authorization headers, KMS key material, or `.env` values. When updating `.env`, change only `WEBEX_ACCESS_TOKEN`.
- **Evidence Discipline:** Separate client/stakeholder statements from partner/internal replies; never treat *"đã update"* or metadata-only responses as proof of working features or decrypted message bodies; never claim a file was read without verifying it on disk; distinguish **UAT** vs **LIVE** environments and core services vs integrated portals (as configured in local [context/domain-overview.md](context/domain-overview.md)).
- **Check-in Discipline:** When only asked to check in, do not generate extra report files or edit source code.
- **Workspace Boundary:** Do NOT modify or delete sibling or parent directories outside the active workspace root (or any read-only reference paths listed in [context/PROFILE.md](context/PROFILE.md)).
