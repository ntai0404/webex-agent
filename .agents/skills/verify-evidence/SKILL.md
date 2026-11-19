---
name: verify-evidence
description: >-
  Verify claims, workspace changes, test outputs, and downloaded files directly
  against real artifacts before declaring completion. Adapted from pstack's
  prove-it-works and show-me-your-work principles.
---

# Verify & Evidence Standard

Never infer success from proxies, file mtimes, self-reports, or *"it compiles"*.

## 1. Direct Artifact Verification

- **Code / MCP changes:** Run `pytest` and deterministic contract/smoke checks **after** the final edit and report exact observed pass counts and timings.
- **Downloaded attachments:** Verify the file exists on disk with expected byte size and actually open/parse it before summarizing its contents.
- **Webex status claims:** Separate `"đã update"` messages from verified UAT test passes.

## 2. Decision & Evidence Trail

- For multi-step refactors or long audits, append milestone decisions to [records/decisions.tsv](../../../records/decisions.tsv) (`ts`, `phase`, `decision`, `why`, `evidence`, `result`).
- Link concrete paths or command outputs for every claim; mark any unchecked scope explicitly as `NOT_TESTED` or `BLOCKED`.
