import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv


API_BASE = "https://webexapis.com/v1"
LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
TODAY = datetime.now(LOCAL_TZ).date()


def get_json(session, path, **params):
    response = session.get(f"{API_BASE}{path}", params=params, timeout=30)
    response.raise_for_status()
    return response.json()


def local_datetime(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(LOCAL_TZ)


def main():
    load_dotenv(override=True)
    token = os.getenv("WEBEX_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("WEBEX_ACCESS_TOKEN is missing")

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"
    me = get_json(session, "/people/me")
    my_id = me["id"]
    my_emails = {email.casefold() for email in me.get("emails", [])}
    print(f"DATE={TODAY} ME={me.get('displayName')!r} EMAILS={sorted(my_emails)!r}")

    rooms = get_json(session, "/rooms", sortBy="lastactivity", max=100).get("items", [])
    active_rooms = []
    for room in rooms:
        last_activity = room.get("lastActivity", "")
        if not last_activity or local_datetime(last_activity).date() < TODAY:
            continue
        messages = get_json(session, "/messages", roomId=room["id"], max=100).get("items", [])
        today_messages = sorted(
            [message for message in messages if local_datetime(message["created"]).date() == TODAY],
            key=lambda message: message["created"],
        )
        if today_messages:
            active_rooms.append((room, today_messages))

    print(f"ACTIVE_ROOMS={len(active_rooms)}")
    for room, messages in active_rooms:
        print("\n" + "=" * 100)
        print(f"ROOM={room.get('title')!r} TYPE={room.get('type')} MESSAGES={len(messages)}")
        for message in messages:
            created = local_datetime(message["created"]).strftime("%Y-%m-%d %H:%M:%S")
            sender = message.get("personEmail", "")
            files = message.get("files", [])
            mentions = message.get("mentionedPeople", [])
            is_me = sender.casefold() in my_emails
            mentions_me = my_id in mentions
            body = message.get("text") or message.get("markdown") or ""
            print(
                f"[{created}] sender={sender!r} IS_ME={is_me} "
                f"MENTIONS_ME={mentions_me} FILES={len(files)}"
            )
            print(body.replace("\n", " ")[:5000])


if __name__ == "__main__":
    main()
