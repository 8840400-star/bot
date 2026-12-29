import html
import json
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import requests

# --- НАСТРОЙКИ ЛОГОВ ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)

# --- ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ (точно как в Render) ---
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

# --- ОСНОВНЫЕ НАСТРОЙКИ ---
SEEN_FILE = "seen_links.json"
CHECK_INTERVAL = 3600  # 1 час (в секундах)
TIMEZONE = ZoneInfo("Europe/Berlin")
MAX_AGE_DAYS = 3  # берём только то, что вышло за последние 3 дня
PER_SOURCE = 3  # сколько свежих материалов брать с каждого источника
# Своя картинка для статей (не для видео). Пусто = картинка из RSS
IMAGE_URL = os.getenv("IMAGE_URL", "").strip()

# --- НОВОСТНЫЕ ЛЕНТЫ (официальные и правовые сайты Германии) ---
NEWS_SOURCES = [
    (
        "Bundesregierung",
        "https://www.bundesregierung.de/service/rss/breg-de/1151242/feed.xml",
    ),
    (
        "BAMF",
        "https://www.bamf.de/SiteGlobals/Functions/RSS/DE/Feed/RSSNewsfeed_Meldungen.xml",
    ),
    (
        "Legal Tribune Online",
        "https://www.lto.de/nachrichten-rss/rss/feed.xml",
    ),
    (
        "Finanztip",
        "https://www.finanztip.de/rss-feed-full/",
    ),
    (
        "Google News DE",
        "https://news.google.com/rss/search?q=neue+Gesetze+OR+B%C3%BCrgergeld+OR+Aufenthaltstitel+OR+F%C3%BChrerschein+Deutschland&hl=de&gl=DE&ceid=DE:de",
    ),
]

# --- РУССКОЯЗЫЧНЫЕ YOUTUBE-КАНАЛЫ (юристы, законы, документы в Германии) ---
YOUTUBE_CHANNELS = [
    "https://www.youtube.com/channel/UCH8peWxXe059YOnBljHSidA",  # Юрист Германии
    "https://www.youtube.com/channel/UCJCpsz75tvTSiqY-CWF9B4g",  # Реалии Германии: советы адвоката
    "https://www.youtube.com/channel/UCa-ZSqP7cXtE33UqeIA6qog",  # Адвокат Сергей Баранов
    "https://www.youtube.com/@eugenschmidtru",  # Евгений Шмидт — законы и реформы ФРГ
    "https://www.youtube.com/channel/UCQ2v5Wgyo96OHgF7aJoCKFg",  # Страхование в Германии
    "https://www.youtube.com/channel/UCnvuecuTIga4fF4EUlBY3aQ",  # Артём Шевцов | Переезд в Германию
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}


# --- МИНИ-СЕРВЕР ДЛЯ RENDER ---
class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        return


def run_ping_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), PingHandler)
    logging.info(f"Пинг-сервер запущен на порту {port}")
    server.serve_forever()


# --- ПАМЯТЬ ОПУБЛИКОВАННОГО ---
def load_seen():
    """Список [ссылка, заголовок] в порядке публикации."""
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return [x for x in json.load(f) if isinstance(x, list)]
        except Exception as e:
            logging.error(f"Ошибка чтения {SEEN_FILE}: {e}")
    return []


def save_seen(seen):
    try:
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(seen[-1000:], f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error(f"Ошибка сохранения {SEEN_FILE}: {e}")


# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
def clean_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


# --- ЧТЕНИЕ ИСТОЧНИКОВ ---
def local(el):
    return el.tag.split("}")[-1]


def parse_date(value):
    for parser in (parsedate_to_datetime, datetime.fromisoformat):
        try:
            date = parser(value.strip().replace("Z", "+00:00"))
            return date if date.tzinfo else date.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            pass
    return None


def read_feed(name, url, is_video=False):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
    except Exception as e:
        logging.error(f"Ошибка в {name}: {e}")
        return []

    border = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    result = []
    for item in root.iter():
        if local(item) not in ("item", "entry"):
            continue
        fields = {}
        image = ""
        for el in item.iter():
            tag = local(el)
            text = (el.text or "").strip()
            kind = el.get("type", "") or el.get("medium", "")
            if tag == "link":
                text = text or el.get("href", "")
            if tag == "thumbnail" or (
                tag in ("enclosure", "content") and kind.startswith("image")
            ):
                image = image or el.get("url", "")
            if text:
                fields.setdefault(tag, text)

        raw_desc = fields.get("description") or fields.get("summary", "")
        if not image:
            match = re.search(r'<img[^>]+src="([^"]+)"', raw_desc)
            image = match.group(1) if match else ""

        date = parse_date(
            fields.get("published") or fields.get("pubDate") or fields.get("date", "")
        )
        if date and date < border:
            continue

        title = clean_html(fields.get("title", ""))
        link = fields.get("link", "")
        if title and link:
            result.append({
                "source": fields.get("name
                                     
