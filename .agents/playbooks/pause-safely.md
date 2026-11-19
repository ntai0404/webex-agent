# Pause Safely Playbook

Use when suspending in-flight work cleanly so another agent can resume cold-start.

1. Stop at an atomic, non-broken boundary; start nothing new and do not leave partial edits.
2. Perform no irreversible actions (no unrequested `webex_send_message`, no unrequested Git commits/pushes, no deleting unverified data).
3. Update [context/STATE.md](../../context/STATE.md) with current state, verified outputs, and open blockers.
4. Write a concise handoff note in `context/handoffs/<YYYY-MM-DD>_<slug>.md` naming: goal, completed steps with paths, pending steps, gotchas, and first action on resume.
5. Reply with where the loop stopped, what is persisted on disk, and the exact first resume command/check.
