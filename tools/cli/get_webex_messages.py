import requests
import sys
import os
import re

# Thử import thư viện python-dotenv
try:
    from dotenv import load_dotenv
except ImportError:
    print("Vui lòng cài đặt thư viện python-dotenv bằng lệnh: pip install python-dotenv")
    sys.exit(1)

# Load file .env
load_dotenv()

def get_rooms(token):
    url = "https://webexapis.com/v1/rooms"
    headers = {
        "Authorization": f"Bearer {token}"
    }
    params = {
        "sortBy": "lastactivity",
        "max": 10
    }
    response = requests.get(url, headers=headers, params=params)
    if response.status_code == 200:
        return response.json().get('items', [])
    else:
        print(f"Lỗi khi lấy danh sách phòng: {response.status_code}")
        print(response.text)
        return []

def get_messages(token, room_id, limit=100):
    url = "https://webexapis.com/v1/messages"
    headers = {
        "Authorization": f"Bearer {token}"
    }
    params = {
        "roomId": room_id,
        "max": limit
    }
    response = requests.get(url, headers=headers, params=params)
    if response.status_code == 200:
        return response.json().get('items', [])
    else:
        print(f"Lỗi khi lấy tin nhắn: {response.status_code}")
        print(response.text)
        return []

def sanitize_filename(title):
    """Xóa các ký tự không hợp lệ trong tên file của Windows"""
    return re.sub(r'[\\/*?:"<>|]', "", title)

if __name__ == "__main__":
    token = os.environ.get("WEBEX_ACCESS_TOKEN")
    
    if not token:
        print("Lỗi: Không tìm thấy WEBEX_ACCESS_TOKEN trong file .env.")
        print("Vui lòng mở file .env và dán token của bạn vào sau dấu =")
        sys.exit(1)
        
    print("Đang lấy danh sách các nhóm chat gần đây của bạn...")
    rooms = get_rooms(token)
    
    if not rooms:
        print("Không tìm thấy nhóm chat nào hoặc Token không hợp lệ/đã hết hạn.")
        sys.exit(1)
        
    print("\n--- CÁC NHÓM CHAT GẦN ĐÂY ---")
    print("[-1] Tải TẤT CẢ các cuộc trò chuyện trong danh sách này")
    for i, room in enumerate(rooms):
        print(f"[{i}] {room.get('title')}")
        
    try:
        print("\nTự động tải tất cả các cuộc trò chuyện...")
        choice_str = "-1"
        choice = int(choice_str)
        
        rooms_to_download = []
        if choice == -1:
            rooms_to_download = rooms
        elif 0 <= choice < len(rooms):
            rooms_to_download = [rooms[choice]]
        else:
            print("Lựa chọn không hợp lệ.")
            sys.exit(1)
            
        for room in rooms_to_download:
            title = room.get('title', 'Unknown')
            print(f"\nĐang tải tin nhắn từ nhóm: {title} ...")
            
            messages = get_messages(token, room.get('id'), limit=100)
            messages.reverse() # Hiển thị từ cũ đến mới
            
            safe_title = sanitize_filename(title)
            filename = f"log_{safe_title.replace(' ', '_')}.md"
            
            with open(filename, "w", encoding="utf-8") as f:
                f.write(f"# Lịch sử tin nhắn từ: {title}\n\n")
                for msg in messages:
                    sender = msg.get('personEmail')
                    text = msg.get('text', '[Không có nội dung văn bản]')
                    f.write(f"**{sender}**: {text}\n\n")
                    
            print(f"✅ Đã lưu {len(messages)} tin nhắn vào file: {filename}")
            
    except ValueError:
        print("Vui lòng nhập một số.")
