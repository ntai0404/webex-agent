import os
import requests
import datetime
from dotenv import load_dotenv

load_dotenv(override=True)

token = os.getenv("WEBEX_ACCESS_TOKEN")
if not token:
    print("No token in .env")
    exit(1)

headers = {'Authorization': f'Bearer {token}'}

# Check Meetings API endpoint
print("🔍 Checking Webex Meetings API...")

# 1. Get Meetings
now = datetime.datetime.now(datetime.timezone.utc)
from_date = (now - datetime.timedelta(days=60)).strftime('%Y-%m-%dT%H:%M:%SZ')
to_date = now.strftime('%Y-%m-%dT%H:%M:%SZ')

res_meetings = requests.get('https://webexapis.com/v1/meetings', headers=headers, params={'from': from_date, 'to': to_date, 'max': 50})

print(f"Status Code /meetings: {res_meetings.status_code}")
if res_meetings.status_code == 200:
    meetings = res_meetings.json().get('items', [])
    print(f"✅ Tìm thấy {len(meetings)} cuộc họp trong 60 ngày qua!")
    for idx, m in enumerate(meetings, 1):
        print(f"{idx}. [{m.get('start')}] Title: {m.get('title')} | Host: {m.get('hostEmail')} | State: {m.get('state')}")
else:
    print(f"Response: {res_meetings.text}")

# 2. Check Recordings API endpoint (Recordings of meetings)
res_recs = requests.get('https://webexapis.com/v1/recordings', headers=headers, params={'from': from_date, 'to': to_date, 'max': 50})
print(f"\nStatus Code /recordings: {res_recs.status_code}")
if res_recs.status_code == 200:
    recs = res_recs.json().get('items', [])
    print(f"✅ Tìm thấy {len(recs)} bản ghi âm cuộc họp (recordings)!")
    for idx, r in enumerate(recs, 1):
        print(f"{idx}. [{r.get('createTime')}] Title: {r.get('topic')} | Download: {r.get('downloadUrl')}")
else:
    print(f"Response: {res_recs.text}")
