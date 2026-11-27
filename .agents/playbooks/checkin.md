# Check-in Playbook

Use for Webex check-ins across rooms and DMs (`"có gì mới"`, `"check tin nhắn"`, `"theo dõi chủ đề X"`).

1. **Go straight to live Webex (MCP-first, Direct-CLI fallback, zero pre-read bloat):** After reading this playbook, do **NOT** read `context/STATE.md`, `context/directory.md`, `context/PROFILE.md`, `.agents/skills/*`, or Python source files (`mcp/*.py`, `tools/*.py`).
   - **If `webex_web` MCP is mounted in your harness (e.g. Antigravity):** Read **only** `<appDataDir>\mcp\webex_web\webex_recent_updates.json` (or `webex_get_messages.json` if targeting one named room; skip unused tool schemas) and call the MCP tool directly.
   - **If `webex_web` MCP is NOT mounted in your harness (e.g. Codex, Claude Code, Cursor, OpenCode, or any zero-config environment):** Do **NOT** look for `<appDataDir>\mcp\webex_web\*.json` and do **NOT** report `BLOCKED`. Run the exact same tool directly via the workspace CLI runner:
     ```powershell
     python mcp/webex_web_mcp.py webex_recent_updates --since_date_vn YYYY-MM-DD
     ```
     *(If the first shell call in a new session hits a transient sandbox startup glitch such as `helper_unknown_error: setup refresh had errors`, retry the command once before concluding anything failed.)*
2. **Single live scan first:** Execute `webex_recent_updates(since_date_vn="YYYY-MM-DD")` (via MCP or `python mcp/webex_web_mcp.py webex_recent_updates --since_date_vn YYYY-MM-DD`) using the requested date or current local date (`+07:00`) from metadata (or `webex_get_messages` if the user named one specific room).
   - Do **NOT** call `webex_status` upfront when `webex_recent_updates` succeeds (its `freshness` + per-room `source` already verify live transport).
   - If `webex_recent_updates` itself raises a Webex/runtime error, returns `BLOCKED`, or falls back to `chrome_cdp` / `redux_cache`, **only then** call `webex_status` (via MCP or `python mcp/webex_web_mcp.py webex_status`) and switch to [investigation.md](investigation.md) to diagnose or report `BLOCKED` honestly without substituting `STATE.md`.
3. Inspect `freshness` / `source` / `verification_level` returned by `webex_recent_updates` (only call `webex_list_spaces(refresh=True)` if `truncated_candidates` is non-empty or room lookup needs fallback; do **NOT** re-fetch `webex_get_messages` on rooms already `VERIFIED` unless truncated `count >= limit_per_room`; do **NOT** call `webex_check_meetings` unless the user asked about meetings/calls):
   - `VERIFIED` (`verification_level: "activity_decrypted"`, `source: "official_rest_api"`, `"webex_web_native"`, or `"live_sdk_decrypted"`): live messages/activities + plaintext bodies confirmed (`undecrypted_count == 0`).
   - `ACTIVITY_METADATA_ONLY` (`verification_level: "activity_metadata_only"`, `source: "live_sdk_metadata_only"`): live `/activities` metadata checked (`0` matching activities in range), without running SDK body decryption. Never report this as full body verification.
   - `CONVERSATION_METADATA_ONLY` (`verification_level: "conversation_metadata_only"`): only `conversation.list()` `lastReadableActivityDate` was checked (e.g., `skipped_older_rooms_count` in `webex_recent_updates`, or `webex_list_spaces(refresh=True)`); `/activities` was not fetched.
   - `PARTIAL` (`verification_level: "activity_metadata_only"`, `undecrypted_count > 0`): activities exist on server, but body decryption failed/missing KMS keys; report timestamps/actor/metadata as `PARTIAL`, never invent content.
   - `BLOCKED` / `redux_cache`: do **not** assume "no new messages" from unrefreshed Redux cache alone.
4. **Threads (strictly on-demand):** `webex_recent_updates` already returns messages and replies within `since_date_vn`. Only read `webex_get_thread.json` & call `webex_get_thread` if a reply references a **missing/older root message** needed to understand the reply (`parent_verified: true` + `VERIFIED_EMPTY_THREAD` = 0 replies; `NOT_FOUND_OR_INVALID_PARENT_ID` = missing/wrong conversation).
5. **Attachments (NO auto-download on routine check-in):** During a broad routine check-in (`"check tin nhắn hôm nay"`, `"có gì mới"`), do **NOT** call `webex_download_attachment`, read images, or run scripts to parse `.docx`/`.pdf` unless the user **explicitly asks** to download/read/inspect attachments. Instead, list each attachment's verified metadata (`displayName`, `mimeType`, `fileSize`, sender, timestamp) and note that the file has not been downloaded yet (never guess or fabricate file contents without reading on disk). Read [context/directory.md](../../context/directory.md) only if room resolution fails.
6. Reply concisely in Vietnamese with:
   - Exact sender, `Asia/Saigon` timestamp, room name, message summary, and attachment metadata (`displayName`, `fileSize`) if any.
   - Confirmed deployments/facts vs unverified requests/reports.
   - Explicit breakdown of `VERIFIED` (`activity_decrypted`) vs `ACTIVITY_METADATA_ONLY` vs `CONVERSATION_METADATA_ONLY` vs `PARTIAL` vs `BLOCKED` (plus `truncated_candidates` if any).
7. **Hard read-only gate:** NEVER read `webex_send_message.json`, NEVER call `webex_send_message`, and do **not** create extra report files or edit source code during a check-in.
