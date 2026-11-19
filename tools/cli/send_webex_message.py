"""Send a Markdown message to a Webex room by title or roomId (explicit CLI invocation required)."""

from __future__ import annotations

import argparse
import os

import requests
from dotenv import load_dotenv


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a message to a Webex space via Official REST API.")
    parser.add_argument("--room-id", default="", help="Exact Webex roomId.")
    parser.add_argument("--room-title", default="", help="Substring match on Webex room title.")
    parser.add_argument("--markdown", required=True, help="Markdown message content to send.")
    args = parser.parse_args()

    if not args.room_id and not args.room_title:
        raise ValueError("Provide either --room-id or --room-title.")

    load_dotenv(override=True)
    token = os.getenv("WEBEX_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("WEBEX_ACCESS_TOKEN is not set in environment or .env")
    headers = {"Authorization": f"Bearer {token}"}

    target_room_id = args.room_id.strip()
    target_title = args.room_title.strip()
    if not target_room_id:
        rooms = (
            requests.get("https://webexapis.com/v1/rooms", headers=headers, params={"max": 100}, timeout=20)
            .json()
            .get("items", [])
        )
        for r in rooms:
            title = r.get("title", "")
            if target_title.lower() in title.lower():
                target_room_id = r["id"]
                target_title = title
                break
        if not target_room_id:
            raise RuntimeError(f"Could not find room matching title: {args.room_title!r}")

    payload = {"roomId": target_room_id, "markdown": args.markdown}
    res = requests.post("https://webexapis.com/v1/messages", headers=headers, json=payload, timeout=20)
    print(f"Room: {target_title or target_room_id} | Status Code: {res.status_code}")
    print("Response:", res.text[:500])
    return 0 if res.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
