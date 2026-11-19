# `webex_web` MCP Server

[`webex_web_mcp.py`](webex_web_mcp.py) exposes Webex spaces, messages, threads, meetings, and attachments over MCP stdio **independently of Chrome CDP by default**:

- **Primary Transport (Official OAuth2 + Webex REST API):** Uses auto-refreshing OAuth2 credentials (`.local/webex_oauth.json` synced to `.env` `WEBEX_ACCESS_TOKEN`) via [`../tools/webex_oauth.py`](../tools/webex_oauth.py) and [`../tools/webex_rest.py`](../tools/webex_rest.py) to run `webex_status`, `webex_list_spaces`, `webex_recent_updates`, `webex_search_messages`, `webex_get_messages`, `webex_get_thread`, `webex_download_attachment`, and `webex_send_message` with Chrome closed.
- **Automated Fallback (`webex_check_meetings` + OAuth Re-consent):** For E2EE calendar events (`store.calendar.events`) and call history (`store.calls.sessions`) not exposed by `webexapis.com/v1`, [`../tools/webex_headless.py`](../tools/webex_headless.py) merges official `/v1/meetings` with an isolated headless Playwright runtime (`.local/webex_runtime_profile`) or an open Chrome CDP tab (`WEBEX_CDP_URL`, default `http://127.0.0.1:4444`) if available.
- **Optional CDP Override:** Set `WEBEX_MCP_BACKEND=cdp` to force direct Chrome CDP transport.

## Tools

| Tool | Purpose |
| :--- | :--- |
| `webex_status` | Verify OAuth2/REST health, headless runtime readiness, current user identity, and optional Chrome CDP status |
| `webex_list_spaces` | List rooms and 1:1 DMs sorted by `lastReadableVN` (`Asia/Saigon`) |
| `webex_check_meetings` | Merge official `/v1/meetings` with automated headless Webex runtime (or open CDP) for calendar events, hosts, call history, and alerts |
| `webex_recent_updates` | Parallel scan of all rooms/DMs with messages since `since_date_vn` |
| `webex_search_messages` | Keyword search across text, sender, and attachment filenames |
| `webex_get_messages` | Paginated plaintext message & attachment metadata retrieval for a room/DM |
| `webex_get_thread` | Fetch all replies for a `parent_id` thread (accepts Hydra ID or UUID) |
| `webex_download_attachment` | Download attachment bytes cleanly to `downloads/webex_mcp/` with SHA-256 verification |
| `webex_send_message` | Send message or thread reply (only use when explicitly requested) |
