import json
import os
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

# Файл для хранения уже отправленных ссылок (чтобы не было дубликатов)
SEEN_FILE = "seen_links.json"

# Интервал проверки в секундах (3600 секунд = 1 час)
CHECK_INTERVAL = 3600
TIMEZONE = ZoneInfo("Europe/Berlin")

# ВРЕМЕННЫЙ ТЕСТ: True = прислать по 1 самой свежей статье с каждого сайта БЕЗ фильтра слов,
# чтобы убедиться, что бот заходит на сайты и публикует в личку/канал.
# После проверки поменяй на False, чтобы работал фильтр по ключевым словам.
TEST_MODE = True

# Немецкие источники по теме похудения и здоровья
SOURCES = [
    {
        "name": "💊 Apotheken Umschau",
        "url": "https://www.apotheken-umschau.de/rss/",
        "keywords": [
            "abnehmen", "diät", "kalorien", "ernährung", "gewicht",
            "übergewicht", "fett", "stoffwechsel", "zucker", "bewegung",
            "fitness", "gesund", "protein", "muskel", "fasten"
        ],
    },
    {
        "name": "🥗 NDR Ratgeber Gesundheit",
        "url": "https://www.ndr.de/ratgeber/gesundheit/index-rss.xml",
        "keywords": [
            "abnehmen", "diät", "kalorien", "ernährung", "gewicht",
            "übergewicht", "fett", "stoffwechsel", "zucker", "bewegung",
            "fitness", "gesund", "protein", "fasten", "darm"
        ],
    },
    {
        "name": "🩺 FOCUS Gesundheit",
        "url": "https://rss.focus.de/gesundheit/",
        "keywords": [
            "abnehmen", "diät", "kalorien", "ernährung", "gewicht",
            "übergewicht", "adipositas", "fett", "stoffwechsel", "zucker",
            "bewegung", "fitness", "gesund", "protein", "fasten"
        ],
    },
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


class Ping(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    do_HEAD = do_GET

    def log_message(self, format, *args):
        # Не засоряем логи частыми пингами от Render
        return


def load_seen():
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_seen(seen_set):
    # Храним последние 500 ссылок, чтобы файл не разрастался
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(list(seen_set)[-500:], f, ensure_ascii=False)


def send_telegram(text):
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            },
            timeout=20,
        )
        if not resp.ok:
            print(f"Ошибка Telegram API ({resp.status_code}): {resp.text}", flush=True)
    except Exception as e:
        print(f"Не удалось отправить сообщение в Telegram: {e}", flush=True)


def matches_keywords(text, keywords):
    text_lower = text.lower()
    return any(kw in text_lower for kw in keywords)


# Запуск пинг-сервера для Render в отдельном потоке
port = int(os.environ.get("PORT", 10000))
server = ThreadingHTTPServer(("0.0.0.0", port), Ping)
threading.Thread(target=server.serve_forever, daemon=True).start()
print(f"HTTP-сервер запущен на порту {port}", flush
      
