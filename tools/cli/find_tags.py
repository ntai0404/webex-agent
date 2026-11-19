"""Scan recent Webex rooms for messages mentioning or tagging the authenticated user."""

from __future__ import annotations

import argparse
import os

import requests
from dotenv import load_dotenv


def main() -> int:
    parser = argparse.ArgumentParser(description="Find recent Webex messages mentioning or tagging the current user.")
    parser.add_argument("--since", default="2026-08-01", help="ISO date prefix filter (YYYY-MM-DD).")
    parser.add_argument(
        "--keyword",
        action="append",
        dest="keywords",
        default=[],
        help="Additional mention keyword to match (auto-includes your displayName and email local-part).",
    )
    args = parser.parse_args()

    load_dotenv(override=True)
    token = os.getenv("WEBEX_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("WEBEX_ACCESS_TOKEN is not set in environment or .env")
    headers = {"Authorization": f"Bearer {token}"}

    me = requests.get("https://webexapis.com/v1/people/me", headers=headers, timeout=20).json()
    my_id = me.get("id", "")
    my_emails = {e.lower() for e in (me.get("emails") or []) if e}
    my_name = (me.get("displayName") or "").strip().lower()
    email_prefixes = {e.split("@", 1)[0].lower() for e in my_emails}
    tag_keywords = [k for k in [my_name, *email_prefixes, *(x.lower() for x in args.keywords)] if k]

    rooms = (
        requests.get(
            "https://webexapis.com/v1/rooms",
            headers=headers,
            params={"sortBy": "lastactivity", "max": 50},
            timeout=20,
        )
        .json()
        .get("items", [])
    )

    print("=== QUET TAT CA PHONG - TIM TAG / NHAC DEN BAN ===\n")
    print(f"Cutoff: tu {args.since} den nay\n")

    found_any = False
    for room in rooms:
        room_id = room["id"]
        room_title = room.get("title", "Unknown")
        last_activity = room.get("lastActivity", "")[:10]
        if last_activity < args.since:
            continue

        msgs = (
            requests.get(
                "https://webexapis.com/v1/messages",
                headers=headers,
                params={"roomId": room_id, "max": 100},
                timeout=20,
            )
            .json()
            .get("items", [])
        )
        msgs.reverse()
        recent = [m for m in msgs if m.get("created", "")[:10] >= args.since]
        if not recent:
            continue

        tagged = []
        for m in recent:
            text = (m.get("text") or "").lower()
            sender = (m.get("personEmail") or "").lower()
            if sender in my_emails:
                continue
            mentioned_ids = m.get("mentionedPeople") or []
            if (my_id and my_id in mentioned_ids) or any(k in text for k in tag_keywords):
                tagged.append(m)

        if tagged:
            found_any = True
            print(f"\n{'=' * 60}")
            print(f"PHONG: {room_title}")
            print(f"{'=' * 60}")
            for m in tagged:
                t = m.get("created", "")[5:16].replace("T", " ")
                sender = m.get("personEmail", "")
                text = m.get("text", "")
                files = m.get("files", [])
                f_note = f" [+{len(files)} file]" if files else ""
                print(f"[{t}] {sender}{f_note}:")
                print(f"  {text}\n")

    if not found_any:
        print("Khong tim thay tin nhan nao tag ban tu", args.since)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
