# Webex Agent Companion (`webex-agent`)

Chrome-independent Specific Agent workspace & MCP server for Webex check-ins, message/thread search, multimodal attachment inspection, meeting/calendar audits, and safe support drafting.

## Directory Layout

```text
webex-agent/
├── AGENTS.md                        # Always-on contract, playbook router & safety gates
├── README.md                        # Setup, MCP configuration & troubleshooting guide
├── setup.py                         # One-command turnkey onboarding entrypoint (via /browse-open CDP)
├── requirements-webex.txt           # Lean Python runtime dependencies (6 packages)
├── .agents/
│   ├── skills/                      # Reusable skills (auto-discovered by Antigravity)
│   └── playbooks/                   # Step-by-step execution playbooks (incl. onboarding.md)
├── mcp/                             # 9-tool Webex MCP server (REST/native primary + headless/CDP fallback)
├── tools/
│   ├── webex_oauth.py               # OAuth2 store (.local/webex_oauth.json), Basic/form refresh & scope reduction
│   ├── webex_kms.py                 # Pure-Python KMS ECDHE/Mercury key retriever, JWE/SCR crypto & key cache
│   ├── webex_rest.py                # Chrome-independent REST client (native E2EE + webexapis.com/v1 + retry dedupe)
│   ├── webex_headless.py            # Isolated headless Playwright fallback (Call History / secondary KMS / re-auth)
│   ├── webex_onboarding.py          # Mandatory /browse-open Native Chrome CDP onboarding -> OAuth/KMS/MCP
│   ├── cli/                         # Reusable Webex REST API CLI utilities
│   └── legacy/                      # Archived historical scripts + MANIFEST.md
├── context/                         # Local operational state, profile, directory (gitignored)
├── records/                         # Local transcripts, reports, evidence (gitignored)
├── downloads/                       # Local downloaded attachments (gitignored)
├── tests/                           # Unit & workspace contract tests (`pytest`)
├── docs/                            # Architecture & workspace structure documentation
└── .local/                          # Gitignored OAuth credentials, KMS key cache & local state
```

---

## Prerequisites

- **Python `3.10+`** (verified on Python `3.11`) and **Git**
- **Node.js `>=22`** and **Native Google Chrome** (Windows)
- **Mandatory skill dependency — [`browse-open`](https://github.com/ntai0404/browse-open):** required as the sole mechanism for opening Native Chrome during one-time Webex onboarding. `setup.py` **never** launches Chrome via Playwright and fails loudly with `MISSING_DEPENDENCY: browse-open` if it is not installed.
- **Antigravity IDE** (auto-configured by `setup.py`) or another MCP-compatible client (Cursor, Claude Desktop, etc.)

---

## Quick Start (`Clone -> Install /browse-open -> Login Once -> Use`)

### 1. Clone `webex-agent` and install mandatory `/browse-open`

```powershell
git clone https://github.com/ntai0404/webex-agent.git
cd webex-agent

# Optional but recommended to isolate Python packages:
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install mandatory browse-open skill (for Native Chrome CDP)
git clone https://github.com/ntai0404/browse-open.git .agents/skills/browse-open
agy mcp add browse_open -- node "$((Resolve-Path .agents/skills/browse-open/scripts/mcp-server.mjs).Path)"
```

*(If `browse-open` is already installed globally in `~/.gemini/antigravity/skills/browse-open` or registered under `mcpServers.browse_open` in `~/.gemini/config/mcp_config.json`, `setup.py` automatically detects and reuses it.)*

### 2. Run one-command setup (coordinating with `/browse-open`)

```powershell
python setup.py
```

`setup.py` runs 5 automated steps:
1. Installs Python packages from [`requirements-webex.txt`](requirements-webex.txt) (`python-dotenv`, `requests`, `websocket-client`, `mcp`, `playwright`, `cryptography`) and verifies `/browse-open` + `node` are installed (exits with code `2` and `MISSING_DEPENDENCY: browse-open` if missing — **no silent Playwright fallback**).
2. Initializes gitignored local folders (`.local/`, `context/`, `records/`, `downloads/`).
3. Coordinates with `/browse-open` to reuse an existing Native Chrome CDP session or open Native Chrome at `https://web.webex.com/spaces` (`nextAction=OPEN`).
   - If this is your first time using `/browse-open` (no `-agis` profile yet, multiple `-agis` profiles, or port `4444` occupied), `setup.py` exits with code `3` (`BROWSE_OPEN_ACTION_REQUIRED`): run `/browse-open` in your Agent to select your Chrome profile/port and open `https://web.webex.com/spaces`, sign in to Webex once, then run:
     ```powershell
     python setup.py --cdp-url http://127.0.0.1:4444
     ```
4. Attaches over CDP to your Native Chrome session (never launching Playwright Chrome), extracts your self-refreshing `webex_web_native` OAuth2 session (`refresh_token` ~90 days) and initial KMS cache into `.local/webex_oauth.json` and `.local/webex_kms_keys.json` — **no Developer Portal bot/integration required** (falling back to Developer Portal OAuth2 only if needed) — and writes `webex_web` into `~/.gemini/config/mcp_config.json`.
5. Runs a live **Chrome-free** MCP stdio smoke test (`webex_status`, `webex_list_spaces`, `webex_get_messages`).

### 3. Open workspace in any AI Agent Framework (Zero-Config or MCP)

- **Zero-Config on any AI Agent Framework (Codex, Claude Code, OpenCode, Cursor, CLI agents):** Open this folder directly as your workspace. Even without registering an MCP server in your client, agents following [`AGENTS.md`](AGENTS.md) and [`.agents/playbooks/checkin.md`](.agents/playbooks/checkin.md) automatically invoke the built-in CLI runner (`python mcp/webex_web_mcp.py <tool_name> [--param value ...]`) on the first turn using `.local/` credentials.
- **Antigravity IDE:** Automatically configured by `setup.py` (`~/.gemini/config/mcp_config.json`); reload/restart the IDE if it was already open so the `webex_web` MCP server starts.
- **Optional MCP registration for Cursor / Claude Desktop / other MCP clients:** Either pass `--mcp-config <path-to-client-config.json>` to `setup.py`, or add this server entry manually:
  ```json
  {
    "mcpServers": {
      "webex_web": {
        "command": "/absolute/path/to/python",
        "args": ["/absolute/path/to/webex-agent/mcp/webex_web_mcp.py"],
        "env": {
          "WEBEX_CDP_URL": "http://127.0.0.1:4444"
        }
      }
    }
  }
  ```

### 4. Daily usage (Chrome does NOT need to stay open)

Ask your agent directly in chat, for example:
- `"Check tin nhắn Webex hôm nay"` (uses the Fast-Path check-in playbook)
- `"Tìm tin nhắn về <chủ đề> trong phòng <tên phòng>"`
- `"Kiểm tra lịch họp Webex hôm nay"`

When encountering a space/DM whose E2EE key is not yet in `.local/webex_kms_keys.json`, [`tools/webex_kms.py`](tools/webex_kms.py) automatically fetches the missing `kms://` key purely in Python via Webex KMS + Mercury WebSocket (`fetch_kms_keys_native()`, zero browser required) and caches it locally. Sending messages (`webex_send_message`) is strictly gated on explicit user approval and protected against duplicate sends on retry via `clientTempId`.

---

## Optional Setup Flags

| Command | Purpose |
| :--- | :--- |
| `python setup.py --reauth` | Re-login via `/browse-open` Native Chrome CDP and refresh `.local/webex_oauth.json` / `.local/webex_kms_keys.json` |
| `python setup.py --cdp-url http://127.0.0.1:4444 --reauth` | Reuse an already running Native Chrome CDP session opened by `/browse-open` |
| `python setup.py --browse-open-dir <path>` | Explicitly point to an installed `browse-open` skill directory |
| `python setup.py --mcp-config <path>` | Write the `webex_web` MCP entry to a custom `mcp_config.json` path |
| `python setup.py --prefer-dev-oauth` | Use Official Developer Portal OAuth2 Integration (Priority #2) instead of Webex Web native OAuth (Priority #1) |
| `python setup.py --skip-install --skip-login` | Re-write MCP config and re-run the Chrome-free smoke test using existing credentials |

---

## Verification & Tests

Install `pytest` if not already present, then run the unit and workspace contract suite:

```powershell
pip install pytest
python -m pytest tests/ -q
```

---

## Security, Architecture Notes & Troubleshooting

- **Never commit local secrets:** `.env`, `.local/`, `context/`, `records/`, and `downloads/` are all gitignored. Do not share `.local/webex_oauth.json` or `.local/webex_kms_keys.json`.
- **Internal vs Official API note:** Priority #1 (`webex_web_native`) uses Webex Web's internal `*.wbx2.com` Conversation/Calendar/KMS/Mercury endpoints (implementing Cisco's open-source `webex-js-sdk` protocol purely in Python) alongside `https://webexapis.com/v1/*` (`rooms`, `memberships`, `people`, `meetings`). If Cisco changes internal Webex Web endpoints or you prefer strictly public APIs, run `python setup.py --prefer-dev-oauth --reauth`.
- **Missing `/browse-open` dependency (exit code `2`):** Clone `https://github.com/ntai0404/browse-open.git` into `.agents/skills/browse-open` (or pass `--browse-open-dir <path>`) and register its MCP server; `setup.py` intentionally refuses to fall back to launching Chrome via Playwright.
- **After `git pull`:** Always reload/restart the MCP server in your IDE so the long-lived `mcp/webex_web_mcp.py` process picks up updated Python modules.
- **If tokens expire (~90 days inactive) or auth fails:** Run `python setup.py --reauth` (or ask your Agent to follow [`.agents/playbooks/onboarding.md`](.agents/playbooks/onboarding.md)).
- **Call History (`webex_check_meetings(include_calls=True)`):** Uses the isolated headless Playwright profile (`.local/webex_runtime_profile`). Scheduled meetings & E2EE Calendar events (`include_calls=False`) run purely in Python without Playwright.

See [`docs/WORKSPACE_STRUCTURE.md`](docs/WORKSPACE_STRUCTURE.md) and [`tools/README.md`](tools/README.md) for the full component breakdown.
