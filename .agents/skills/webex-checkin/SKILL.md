---
name: webex-checkin
description: >-
  Run a fast, evidence-backed Webex check-in, meeting audit, or multimodal
  attachment review using the webex_web MCP server. Use when asked to check new
  Webex messages, inspect meetings/calls, search topics across rooms, or
  download and read Webex images/documents.
---

# Webex Check-in & Multimodal Audit

Follow this procedure when performing deep multimodal attachment audits, meeting checks, or troubleshooting verification tiers. For routine check-ins, [the Check-in Playbook](../../playbooks/checkin.md) alone is sufficient—do **not** pre-read this skill, `context/STATE.md`, [context directory](../../../context/directory.md) (use only on demand if room resolution needs UUID disambiguation), or Python source before calling `webex_web` (via MCP tool if mounted, or `python mcp/webex_web_mcp.py <tool_name> ...` on any harness where MCP is not registered).

## 1. Verify Session & Freshness Baseline

1. For routine check-ins, call `webex_recent_updates(since_date_vn=...)` directly (its `freshness` + per-room `source` already verify live `official_oauth_rest` / `webex_web_native` connectivity). Call `webex_status` only when debugging connectivity/transport or when `webex_recent_updates` errors or falls back to `chrome_cdp` (`mercury.connected` / `mercury.socketState`).
2. Only call `webex_list_spaces(refresh=True)` if searching spaces manually or if `truncated_candidates` is non-empty; inspect `source` + `verification_status` (`CONVERSATION_METADATA_ONLY` vs `REDUX_CACHE_ONLY`). Never claim full activity/body verification from conversation metadata alone, and never assume unrefreshed cache means "no new messages".

## 2. Check Meetings / Calls (if asked)

- Run `webex_check_meetings` to get scheduled/active meetings, host/organizer names, `is_joined`, calendar events, recent call sessions, and reminder toasts in `Asia/Saigon` time. Notice `freshness.source` indicates whether data came from `official_rest+headless_webex_runtime` (`VERIFIED`), `official_rest+cdp_store` (`VERIFIED`), `redux_cache`, or `official_rest_only_calendar_calls_blocked` (`PARTIAL`).

## 3. Check Messages & Threads

- **Cross-room check-in:** Run `webex_recent_updates(since_date_vn="YYYY-MM-DD")`. Distinguish `freshness.verified_rooms` (`VERIFIED` / `activity_decrypted`), `freshness.activity_metadata_only_rooms` (`ACTIVITY_METADATA_ONLY`), `freshness.conversation_metadata_only_rooms_count` (`CONVERSATION_METADATA_ONLY` for `skipped_older_rooms_count`), `freshness.partial_rooms`, `freshness.blocked_rooms`, and `freshness.truncated_candidates`.
- **Deep room history:** Run `webex_get_messages(room_name=..., since_date_vn=..., until_date_vn=..., max_pages=5)`. Inspect `freshness.verification_status` (`VERIFIED`, `ACTIVITY_METADATA_ONLY`, `PARTIAL`, `BLOCKED`) and `freshness.verification_level` (`activity_decrypted` vs `activity_metadata_only`).
- **Thread replies:** Whenever `parent_id` or context indicates a thread, run `webex_get_thread(parent_id=..., room_name=...)`. Child reply IDs resolve to root `resolved_parent_id`; `parent_verified: true` + `VERIFIED_EMPTY_THREAD` means the root activity exists in the room with `0` replies, whereas `NOT_FOUND_OR_INVALID_PARENT_ID` (`parent_verified: false`) means the parent UUID was not found.
- **Topic search:** Run `webex_search_messages(query=..., room_name=...)` and inspect `freshness.verified_rooms`, `freshness.activity_metadata_only_rooms`, `freshness.partial_rooms`, and `freshness.blocked_rooms`.

## 4. Multimodal Attachment Audit (Explicit Request Only)

1. During routine check-ins, report attachment metadata (`displayName`, `mimeType`, `fileSize`) without auto-downloading. Only when the user explicitly asks to inspect/read attachments (or during a targeted attachment audit), call `webex_download_attachment(activity_id=..., room_name=..., file_index=0)`.
2. Inspect the saved file in `downloads/webex_mcp/`:
   - Images (`.png`, `.jpg`): read directly via multimodal file reader.
   - Office/PDF (`.docx`, `.xlsx`, `.pdf`): parse text and embedded images before summarizing.
3. For long-term retained evidence, copy or index metadata under `records/evidence/`.

## 5. Reporting Guardrails

- Report exact sender, `Asia/Saigon` timestamp, room name, confirmed facts vs unverified requests/claims, and explicit room/tool verification tier (`VERIFIED` (`activity_decrypted`), `ACTIVITY_METADATA_ONLY`, `CONVERSATION_METADATA_ONLY`, `PARTIAL`, `BLOCKED`, `redux_cache`).
- **Never** call `webex_send_message` unless the user explicitly asks to send a message.
