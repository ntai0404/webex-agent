import os, requests
from dotenv import load_dotenv
from datetime import datetime, timezone, timedelta

load_dotenv()
token = os.getenv('WEBEX_ACCESS_TOKEN')
if not token:
    raise RuntimeError('WEBEX_ACCESS_TOKEN is not configured in the environment or .env file')


headers = {'Authorization': f'Bearer {token}'}

# Verify token
me = requests.get('https://webexapis.com/v1/people/me', headers=headers).json()
print(f"Token OK: {me.get('displayName')} | {me.get('emails')}")
print()

# Get ALL rooms sorted by last activity
rooms = requests.get('https://webexapis.com/v1/rooms', headers=headers,
                     params={'sortBy': 'lastactivity', 'max': 50}).json().get('items', [])

print(f"Total rooms: {len(rooms)}")
print()

# Cutoff: messages from last 3 days
cutoff = '2026-08-07'

print("=== TIN NHAN MOI (tu 07/08 den nay) THEO TUNG PHONG ===\n")

for room in rooms:
    room_id = room['id']
    room_title = room.get('title', 'Unknown')
    last_activity = room.get('lastActivity', '')[:10]

    # Only check rooms with recent activity
    if last_activity < cutoff:
        continue

    msgs = requests.get('https://webexapis.com/v1/messages', headers=headers,
                        params={'roomId': room_id, 'max': 50}).json().get('items', [])
    msgs.reverse()  # oldest first

    recent = [m for m in msgs if m.get('created','')[:10] >= cutoff]
    if not recent:
        continue

    print(f"\n{'='*60}")
    print(f"ðŸ“Œ PHONG: {room_title}")
    print(f"{'='*60}")
    for m in recent:
        t = m.get('created','')[5:16].replace('T',' ')
        sender = m.get('personEmail','')
        text = m.get('text','')
        files = m.get('files',[])
        f_note = f' [+{len(files)} file]' if files else ''
        print(f"[{t}] {sender}{f_note}:")
        print(f"  {text}")
        print()
