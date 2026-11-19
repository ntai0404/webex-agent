import os
import requests
import datetime
from dotenv import load_dotenv

load_dotenv(override=True)

token = os.getenv("WEBEX_ACCESS_TOKEN")
headers = {'Authorization': f'Bearer {token}'}

me_res = requests.get('https://webexapis.com/v1/people/me', headers=headers).json()
my_email = (me_res.get('emails') or [''])[0]

# Get all rooms sorted by lastactivity
rooms_res = requests.get('https://webexapis.com/v1/rooms', headers=headers, params={'sortBy': 'lastactivity', 'max': 100}).json()
rooms = rooms_res.get('items', [])

print(f"Total rooms found: {len(rooms)}\n")

print("="*80)
print("📌 CÁC PHÒNG CHAT SẮP XẾP THEO HOẠT ĐỘNG MỚI NHẤT:")
print("="*80)

for idx, r in enumerate(rooms, 1):
    created = r.get('created', '')
    last_act = r.get('lastActivity', '')
    title = r.get('title', 'Direct Chat')
    r_type = r.get('type', '')
    print(f"{idx}. [{r_type.upper()}] '{title}' | Last Activity: {last_act} | Created: {created}")

print("\n" + "="*80)
print("📩 CHI TIẾT TIN NHẮN TRONG CÁC PHÒNG MỚI / HOẠT ĐỘNG GẦN ĐÂY:")
print("="*80)

# Check top 5 active rooms for recent messages
for r in rooms[:5]:
    title = r.get('title', 'Direct Chat')
    print(f"\n🏠 --- PHÒNG: '{title}' (ID: {r['id']}) ---")
    msgs_res = requests.get('https://webexapis.com/v1/messages', headers=headers, params={'roomId': r['id'], 'max': 15}).json()
    msgs = msgs_res.get('items', [])
    for m in msgs:
        sender = m.get('personEmail', '')
        created = m.get('created', '')
        text = m.get('text', '')
        is_me = "[BẠN]" if sender == my_email else f"[{sender}]"
        print(f"  • [{created}] {is_me}: {text}")
