# Verify & Evidence Playbook

Use after any workspace edit, tool update, refactor, or cleanup before reporting done.

1. Follow [.agents/skills/verify-evidence/SKILL.md](../skills/verify-evidence/SKILL.md).
2. Run syntax/compile checks (`python -m py_compile ...`) across touched Python modules.
3. Run unit and workspace contract tests (`python -m pytest tests/ -q`).
4. Verify live MCP tools directly via `call_mcp_tool` for all safe read/download tools (`webex_status`, `webex_list_spaces`, `webex_check_meetings`, `webex_recent_updates`, `webex_search_messages`, `webex_get_messages`, `webex_get_thread`, `webex_download_attachment`).
5. Keep `webex_send_message` strictly `NOT_TESTED` unless explicitly asked to send; verify its contract via schema/test inspection instead.
6. Update [context/STATE.md](../../context/STATE.md) and append milestone verification rows to [records/decisions.tsv](../../records/decisions.tsv).
