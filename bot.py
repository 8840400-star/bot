import html
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import requests

# Переменные окружения из Render
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

# Модель Gemini для суммаризации
GEMINI_MODEL = "gemini-3.8-flash"

# Файл для хранения уже отправленных ссылок
SEEN_FILE = "seen_links.json"

# Интервал проверки в секундах (3600 = 1 час)
CHECK_INTERVAL = 3600
TIMEZONE = ZoneInfo("Europe/Berlin")

# Лимит публикаций за одну проверку
MAX_POSTS_PER_RUN = 1

# Рабочий режим (False = публикация только по ключевым словам)
TEST_MODE = False

# Список ключевых слов про похудение
WEIGHT_LOSS_KEYWORDS = [
    "abnehmen",
    "gewichtsverlust",
    "gewicht verlieren",
    "gewicht reduzieren",
    "diät",
    "kaloriendefizit",
    "kalorien",
    "übergewicht",
    "adipositas",
    "fettverbrennung",
    "bauchfett",
    "intervallfasten",
    "fasten",
    "jo-jo-effekt",
    "stoffwechsel",
    "abnehmspritze",
]

# Немецкие источники
SOURCES = [
    {
        "name": "🥗 NDR Ratgeber Gesundheit",
        "url": "https://www.ndr.de/ratgeber/gesundheit/index-rss.xml",
    },
    {
        "name": "🔥 FOCUS Gesundheit",
        "url": "https://rss.focus.de/gesundheit/",
    },
    # BR Gesundheit закомментирован, так как ссылка возвращает 404
    # {
    #     "name": "🌿 BR Gesundheit",
    #     "url": "https://www.br.de/nachrichten/feed/rss",
    # },
]

# Заголовки обычного браузера
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}


class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    do_HEAD = do_GET

    def log_message(self, format, *args):
        return


def run_ping_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), PingHandler)
    print(f"Пинг-сервер запущен на порту {port}")
    server.serve_forever()


def load_seen():
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_seen(seen_set):
    try:
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(list(seen_set)[-500:], f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Ошибка сохранения {SEEN_FILE}: {e}")


def clean_html(text):
    """Убирает HTML-теги из RSS-описания."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def matches_keywords(title, desc):
    if TEST_MODE:
        return True
    combined = f"{title} {desc}".lower()
    return any(kw in combined for kw in WEIGHT_LOSS_KEYWORDS)


def summarize_with_gemini(title, desc):
    """Делает полную и связную выжимку статьи на русском языке без обрезки слов."""
    if not GEMINI_API_KEY:
        print("GEMINI_API_KEY не задан, отправляем без перевода")
        return ""

    clean_desc = clean_html(desc)
    prompt = (
        "Ты редактор Telegram-канала про похудение и здоровье в Германии. "
        "На основе заголовка и описания немецкой статьи напиши понятную, "
        "законченную выжимку на русском языке (2-3 полных предложения, без обрыва слов и фраз). "
        "Не используй markdown-разметку, звездочки или лишние заголовки. "
        "Начинай сразу с сути.\n\n"
        f"Заголовок: {title}\n"
        f"Описание: {clean_desc}"
    )

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 400,
        },
    }

    try:
        resp = requests.post(url, json=payload, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
        return text
    except Exception as e:
        print(f"Ошибка Gemini: {e}")
        return ""


def send_telegram_message(text):
    if not TOKEN or not CHAT_ID:
        print("TELEGRAM_TOKEN или CHAT_ID не заданы")
        return False

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        resp = requests.post(url, json=payload, timeout=20)
        if not resp.ok:
            print(f"Ошибка Telegram API: {resp.text}")
            return False
        return True
    except Exception as e:
        print(f"Ошибка отправки в Telegram: {e}")
        return False


def format_post(source_name, title, pub_date, link, summary_ru):
    """Формирует сообщение: сначала русский перевод, ниже — немецкий оригинал и ссылка."""
    safe_source = html.escape(source_name)
    safe_title = html.escape(title)
    safe_date = html.escape(pub_date)
    safe_summary = html.escape(summary_ru) if summary_ru else "Не удалось получить перевод."

    return (
        f"<b>{safe_source}</b>\n\n"
        f"💡 {safe_summary}\n\n"
        f"<i>{safe_title}</i>\n"
        f"🕒 {safe_date}\n"
        f"🔗 <a href='{link}'>Читать статью</a>"
    )


def fetch_and_process():
    seen = load_seen()
    posts_sent = 0
    now_str = datetime.now(TIMEZONE).strftime("%d.%m.%Y %H:%M")
    print(f"\n=== Проверка новостей [{now_str}] ===")

    for source in SOURCES:
        if posts_sent >= MAX_POSTS_PER_RUN:
            break

        name = source["name"]
        url = source["url"]
        print(f"Проверяю {name}...")

        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except Exception as e:
            print(f"Ошибка в {name}: {e}")
            continue

        items = root.findall(".//item")
        for item in items:
            if posts_sent >= MAX_POSTS_PER_RUN:
                break

            title_el = item.find("title")
            link_el = item.find("link")
            desc_el = item.find("description")
            date_el = item.find("pubDate")

            title = title_el.text.strip() if title_el is not None and title_el.text else ""
            link = link_el.text.strip() if link_el is not None and link_el.text else ""
            desc = desc_el.text.strip() if desc_el is not None and desc_el.text else ""
            pub_date = date_el.text.strip() if date_el is not None and date_el.text else now_str

            if not link or link in seen:
                continue

            if not matches_keywords(title, desc):
                continue

            print(f"Найдена подходящая статья: {title}")
            summary_ru = summarize_with_gemini(title, desc)
            message = format_post(name, title, pub_date, link, summary_ru)

            if send_telegram_message(message):
                print("Сообщение успешно отправлено в Telegram.")
                seen.add(link)
                save_seen(seen)
                posts_sent += 1
            else:
                print("Не удалось отправить сообщение.")


def main():
    # Запускаем веб-сервер в отдельном потоке, чтобы Render не усыплял бота
    server_thread = threading.Thread(target=run_ping_server, daemon=True)
    server_thread.start()

    while True:
        try:
            fetch_and_process()
        except Exception as e:
            print(f"Непредвиденная ошибка в главном цикле: {e}")
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
    
