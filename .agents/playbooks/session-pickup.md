# Session Pickup Playbook

Use when resuming or taking over work from an earlier session or agent.

1. Read [AGENTS.md](../../AGENTS.md), [context/STATE.md](../../context/STATE.md), and [context/DECISIONS.md](../../context/DECISIONS.md).
2. Read the latest handoff file in [context/handoffs/](../../context/handoffs/) and the tail of [records/decisions.tsv](../../records/decisions.tsv).
3. If finer detail is needed, read only the active conversation's transcript under `<appDataDir>\brain\<conversation-id>\.system_generated\logs\transcript.jsonl` (never cross into unrelated project transcripts).
4. Reconcile completed vs pending items without redoing verified work unnecessarily, then run `webex_status` to confirm live MCP health before proceeding.
5. Report where the prior session stopped, what was verified vs inherited, and the immediate next action.
