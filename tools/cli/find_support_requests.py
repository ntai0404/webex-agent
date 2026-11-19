"""Scan Webex rooms for support/technical request messages sent by the authenticated user."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import requests
from dotenv import load_dotenv

DEFAULT_KEYWORDS = (
    "hỗ trợ",
    "lỗi",
    "không truy cập",
    "không kết nối",
    "server",
    "tài khoản",
    "acc",
    "vpn",
    "password",
    "passcode",
    "cấu hình",
    "reset",
    "sso",
    "firewall",
    "timeout",
    "quota",
    "model",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Find support/configuration request messages sent by the current user.")
    parser.add_argument(
        "--keyword",
        action="append",
        dest="keywords",
        default=[],
        help="Additional keyword to match (can be passed multiple times).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "records" / "reports" / "support_requests_summary.md",
        help="Output Markdown summary path.",
    )
    args = parser.parse_args()

    load_dotenv(override=True)
    token = os.getenv("WEBEX_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("WEBEX_ACCESS_TOKEN is not set in environment or .env")
    headers = {"Authorization": f"Bearer {token}"}

    me_res = requests.get("https://webexapis.com/v1/people/me", headers=headers, timeout=20).json()
    my_email = (me_res.get("emails") or [""])[0]
    print(f"Me: {me_res.get('displayName')} ({my_email})")

    keywords = tuple(dict.fromkeys([*DEFAULT_KEYWORDS, *(k.lower() for k in args.keywords if k.strip())]))
    rooms_res = requests.get("https://webexapis.com/v1/rooms", headers=headers, params={"max": 100}, timeout=20).json()
    rooms = rooms_res.get("items", [])

    user_support_requests = []
    for r in rooms:
        room_id = r["id"]
        room_title = r.get("title", "Direct")
        url = f"https://webexapis.com/v1/messages?roomId={room_id}&max=100"
        while url:
            res = requests.get(url, headers=headers, timeout=20)
            if res.status_code != 200:
                break
            items = res.json().get("items", [])
            if not items:
                break
            for m in items:
                created = m.get("created", "")
                sender = m.get("personEmail", "")
                text = m.get("text", "")
                if sender == my_email and any(kw in text.lower() for kw in keywords):
                    user_support_requests.append({"created": created, "room": room_title, "text": text})
            link_hdr = res.headers.get("Link", "")
            next_url = None
            if link_hdr:
                for part in link_hdr.split(","):
                    if 'rel="next"' in part:
                        next_url = part.split(";")[0].strip("<> ")
            url = next_url

    user_support_requests.sort(key=lambda x: x["created"])
    print(f"\nFound {len(user_support_requests)} support/configuration request messages:\n")
    doc = [
        "# TỔNG HỢP CÁC LẦN GỬI YÊU CẦU HỖ TRỢ / CẤU HÌNH",
        f"**Tài khoản:** `{my_email}`\n",
        f"**Tổng số tin nhắn khớp:** **{len(user_support_requests)}**\n",
        "---",
    ]
    for idx, m in enumerate(user_support_requests, 1):
        time_str = m["created"][:19].replace("T", " ")
        doc.append(f"\n### {idx}. `[{time_str} UTC]` Phòng: **{m['room']}**")
        doc.append(f"> {m['text']}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(doc), encoding="utf-8")
    print(f"Generated report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
