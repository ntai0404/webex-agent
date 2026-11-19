# Onboarding & Re-auth Playbook (`/browse-open` Native Chrome)

Use when the user asks to set up Webex Agent on a new device, re-authenticate (`--reauth`), or refresh an expired Webex session.

1. **Verify Mandatory `/browse-open` Dependency First:**
   - Check that the `browse-open` skill (`https://github.com/ntai0404/browse-open`) is installed (`.agents/skills/browse-open/SKILL.md` + `scripts/browse-open.mjs` or registered `browse_open` MCP server) and Node.js `>=22` is available.
   - If `/browse-open` is missing: **STOP immediately** and report `MISSING_DEPENDENCY: browse-open` with the install commands:
     ```powershell
     git clone https://github.com/ntai0404/browse-open.git .agents/skills/browse-open
     agy mcp add browse_open -- node "<absolute-skill-dir>/scripts/mcp-server.mjs"
     ```
   - **NEVER** fall back to launching Chrome via Playwright.
2. **Coordinate Native Chrome via `/browse-open`:**
   - Call MCP `browse_open/doctor` (or `node <skill-dir>/scripts/browse-open.mjs doctor`).
   - If a verified Native Chrome CDP instance is already running, reuse its `http://127.0.0.1:<port>` endpoint.
   - Otherwise follow `doctor.data.nextAction` strictly:
     - `ASK_SOURCE_PROFILE` / `ASK_AGIS_PROFILE` / `ASK_PORT`: present the numbered choices to the user and **wait** — never silently pick a profile or port.
     - `OPEN`: invoke `browse_open/open` with `url: "https://web.webex.com/spaces"` on the verified port (default `4444`).
3. **One-Time Webex Sign-In:**
   - Ask the user to sign in to Webex once inside the Native Chrome window opened by `/browse-open` (including SSO/MFA if required).
4. **Complete OAuth / KMS / MCP Automatically:**
   - Run `python setup.py --cdp-url http://127.0.0.1:<port>` (add `--reauth` when refreshing an existing session).
   - `setup.py` attaches over CDP to that Native Chrome session, extracts `webex_web_native` OAuth2 (`refresh_token` ~90d) + KMS keys into `.local/`, syncs `WEBEX_ACCESS_TOKEN` in `.env`, writes `~/.gemini/config/mcp_config.json`, and runs the Chrome-free MCP smoke test (`webex_status`, `webex_list_spaces`, `webex_get_messages`).
5. **Finish Cleanly:**
   - Remind the user to reload/restart IDE MCP if the IDE was already open. Chrome does **not** need to stay open afterward for daily Webex operations.
