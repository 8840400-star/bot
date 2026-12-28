import json
import os
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import requests

# Переменные окружения из Render
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

# Файл для хранения уже отправленных ссылок (защита от дублей)
SEEN_FILE = "seen_links.json"

# Интервал проверки в секундах (3600 = 1 час)
CHECK_INTERVAL = 3600
TIMEZONE = ZoneInfo("Europe/Berlin")

# ВРЕМЕННЫЙ ТЕСТ:
# True = прислать по 1 свежей статье с каждого сайта БЕЗ фильтра слов (для проверки в личке).
# False = рабочий режим, публикация только статей с нужными ключевыми словами.
TEST_MODE = False

# Немецкие источники по теме здоровья, питания и похудения
SOURCES = [
    {
        "name": "🥗 NDR Ratgeber Gesundheit",
        "url": "https://www.ndr.de/ratgeber/gesundheit/index-rss.xml",
        "keywords": [
            "abnehmen", "diät", "kalorien", "ernährung", "gewicht",
            "übergewicht", "fett", "stoffwechsel", "zucker", "bewegung",
            "fitness", "gesund", "protein", "fasten", "darm", "muskel",
        ],
    },
    {
        "name": "🩺 FOCUS Gesundheit",
        "url": "https://rss.focus.de/gesundheit/",
        "keywords": [
            "abnehmen", "diät", "kalorien", "ernährung", "gewicht",
            "übergewicht", "adipositas", "fett", "stoffwechsel", "zucker",
            "bewegung", "fitness", "gesund", "protein", "fasten", "muskel",
        ],
    },
    {
        "name": "🌿 BR Gesundheit",
        "url": "https://www.br.de/nachrichten/feed/rss/gesundheit/",
        "keywords": [
            "abnehmen", "diät", "kalorien", "ernährung", "gewicht",
            "übergewicht", "fett", "stoffwechsel", "zucker", "bewegung",
            "fitness", "gesund", "protein", "fasten", "darm", "muskel",
        ],
    },
]

# Заголовки обычного браузера, чтобы сайты не блокировали запросы (ошибка 403)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}


class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    do_HEAD = do_GET

    def log_message(self, format, *args):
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
    try:
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(list(seen_set)[-500:], f, ensure_ascii=False)
    except Exception as e:
        print(f"Ошибка сохранения {SEEN_FILE}: {e}", flush=True)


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


def main():
    port = int(os.environ.get("PORT", 10000))
    server = ThreadingHTTPServer(("0.0.0.0", port), PingHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"HTTP-сервер запущен на порту {port}", flush=True)

    seen_links = load_seen()
    print(
        f"Бот запущен. Проверка каждые {CHECK_INTERVAL // 60} мин. TEST_MODE={TEST_MODE}",
        flush=True,
    )

    while True:
        now = datetime.now(TIMEZONE)
        new_found = 0
        print(f"[{now.strftime('%d.%m.%Y %H:%M')}] Начинаю проверку...", flush=True)

        for source in SOURCES:
            try:
                print(f"Проверяю {source['name']}...", flush=True)
                r = requests.get(source["url"], headers=HEADERS, timeout=20)
                r.raise_for_status()

                root = ET.fromstring(r.content)
                items = root.findall("./channel/item")

                if not items:
                    print(f"Нет записей в {source['name']}", flush=True)
                    continue

                if TEST_MODE:
                    item = items[0]
                    title_el = item.find("title")
                    link_el = item.find("link")
                    date_el = item.find("pubDate")

                    title = title_el.text if title_el is not None and title_el.text else "Ohne Titel"
                    link = link_el.text if link_el is not None and link_el.text else source["url"]
                    pub_date = date_el.text if date_el is not None and date_el.text else ""

                    message = (
                        f"🧪 <b>TEST | {source['name']}</b>\n\n"
                        f"<b>{title}</b>\n\n"
                        f"🕒 <i>{pub_date}</i>\n"
                        f'🔗 <a href="{link}">Artikel lesen</a>'
                    )
                    send_telegram(message)
                    new_found += 1
                    time.sleep(2)
                    continue

                for item in items[:25]:
                    title_el = item.find("title")
                    link_el = item.find("link")
                    desc_el = item.find("description")
                    date_el = item.find("pubDate")

                    if title_el is None or link_el is None:
                        continue

                    title = title_el.text or ""
                    link = link_el.text or ""
                    desc = desc_el.text or "" if desc_el is not None else ""
                    pub_date = date_el.text or "" if date_el is not None else ""

                    if not link or link in seen_links:
                        continue

                    if matches_keywords(f"{title} {desc}", source["keywords"]):
                        seen_links.add(link)
                        new_found += 1

                        message = (
                            f"<b>{source['name']}</b>\n\n"
                            f"<b>{title}</b>\n\n"
                            f"🕒 <i>{pub_date}</i>\n"
                            f'🔗 <a href="{link}">Artikel lesen</a>'
                        )
                        send_telegram(message)
                        time.sleep(2)
                    else:
                        seen_links.add(link)

            except Exception as error:
                print(
                    f"Ошибка в {source['name']}: {type(error).__name__} {error}",
                    flush=True,
                )

            time.sleep(3)

        save_seen(seen_links)
        print(
            f"Проверка завершена. Отправлено: {new_found}. Следующая через 1 час.",
            flush=True,
        )
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
    
