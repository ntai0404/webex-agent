import os
import re
import time
from pathlib import Path
from urllib.parse import unquote_plus

import requests
from dotenv import load_dotenv


API_BASE = "https://webexapis.com/v1"
TARGET_TERMS = ("report", "spec", "dataset", "archive")
ARCHIVE_SUFFIXES = (".zip", ".rar", ".7z")


def get_json(session, path, **params):
    response = session.get(f"{API_BASE}{path}", params=params, timeout=60)
    response.raise_for_status()
    return response.json()


def attachment_name(response, fallback):
    disposition = response.headers.get("Content-Disposition", "")
    match = re.search(r"filename\*?=(?:UTF-8''|\")?([^\";]+)", disposition, re.IGNORECASE)
    return unquote_plus(match.group(1).strip()) if match else fallback


def get_file(session, url):
    for attempt in range(6):
        response = session.get(url, timeout=120, stream=True)
        if response.status_code != 429:
            response.raise_for_status()
            return response
        wait_seconds = int(response.headers.get("Retry-After", "10")) + attempt * 2
        response.close()
        print(f"RATE_LIMIT wait={wait_seconds}s", flush=True)
        time.sleep(wait_seconds)
    raise RuntimeError("Webex rate limit did not clear")


def main():
    load_dotenv(override=True)
    token = os.getenv("WEBEX_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("WEBEX_ACCESS_TOKEN is missing")

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"
    rooms = get_json(session, "/rooms", sortBy="lastactivity", max=1000).get("items", [])
    archive_dir = Path("downloads/webex_archive_scan")
    archive_dir.mkdir(parents=True, exist_ok=True)

    attachment_count = 0
    archive_count = 0
    hit_count = 0
    print(f"ROOMS={len(rooms)}", flush=True)
    for room_index, room in enumerate(rooms, 1):
        title = room.get("title", "Unknown")
        messages = get_json(session, "/messages", roomId=room["id"], max=1000).get("items", [])
        for message in messages:
            body = message.get("text") or message.get("markdown") or ""
            body_lower = body.casefold()
            if any(term in body_lower for term in TARGET_TERMS):
                hit_count += 1
                print(
                    f"TEXT_HIT room={title!r} created={message.get('created')} "
                    f"sender={message.get('personEmail')} text={body[:1000]!r}"
                )

            for file_index, url in enumerate(message.get("files", []), 1):
                attachment_count += 1
                try:
                    response = get_file(session, url)
                except Exception as error:
                    print(
                        f"FILE_ERROR room={title!r} created={message.get('created')} "
                        f"error={error!r}",
                        flush=True,
                    )
                    continue
                name = attachment_name(response, f"attachment_{file_index}")
                name_lower = name.casefold()
                content_type = response.headers.get("Content-Type", "")
                if any(term in name_lower for term in TARGET_TERMS):
                    hit_count += 1
                    print(
                        f"FILE_HIT room={title!r} created={message.get('created')} "
                        f"sender={message.get('personEmail')} name={name!r} type={content_type!r}"
                    , flush=True)

                if not name_lower.endswith(ARCHIVE_SUFFIXES):
                    response.close()
                    continue

                content = response.content
                archive_count += 1
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
                timestamp = message.get("created", "").replace(":", "").replace(".", "_")
                path = archive_dir / f"{timestamp}_{safe_name}"
                if not path.exists() or path.stat().st_size != len(content):
                    path.write_bytes(content)
                print(
                    f"ARCHIVE room={title!r} created={message.get('created')} "
                    f"sender={message.get('personEmail')} name={name!r} bytes={len(content)} saved={path}"
                , flush=True)

                time.sleep(0.25)

        if room_index % 10 == 0:
            print(
                f"PROGRESS rooms={room_index}/{len(rooms)} attachments={attachment_count}",
                flush=True,
            )

    print(
        f"SUMMARY rooms={len(rooms)} attachments={attachment_count} "
        f"archives={archive_count} direct_hits={hit_count}"
    , flush=True)


if __name__ == "__main__":
    main()
