---
name: webex-support-draft
description: >-
  Draft polite, accurate Vietnamese support messages or escalation replies
  without sending them externally. Use when asked to "soạn tin", reply to
  teammates or partners, or summarize test findings for chat.
---

# Webex Support Message Drafting

Use this skill whenever the user asks to *"soạn tin"*, *"nhắn giúp"*, or prepare a response for Webex.

## 1. Ground the Draft in Evidence

1. Read local [context/PROFILE.md](../../../context/PROFILE.md) and [context/domain-overview.md](../../../context/domain-overview.md) (if populated) for operator identity, tone conventions, and project environment boundaries.
2. Check the latest related thread/messages via `webex_get_messages` / `webex_get_thread` so the draft cites exact URLs, Job IDs, hosts, timestamps, or error texts actually observed.
3. Explicitly separate **UAT / staging** vs **LIVE / production** environments (using the URLs defined in `context/domain-overview.md`), and never claim a feature is fixed without test proof.

## 2. Tone & Structure

- Polite, natural Vietnamese suited for teammates and project stakeholders:
  - Opening: *"Anh/chị ơi, hiện em…"* or *"Dạ anh/chị ơi,…"*
  - Context: concise observed symptom + environment (`UAT` / `LIVE`) + exact time/ID.
  - Ask: *"Nhờ anh/chị kiểm tra giúp em… ạ."*
- Keep drafts copy-ready in a clean block.

## 3. Hard Safety Gate

- **Default:** Return draft text **only** for the user to review and copy.
- **Never** invoke `webex_send_message` or `tools/cli/send_webex_message.py` unless the user explicitly orders sending in that turn.
