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
# чтобы убедиться, что бот заходит на сайты и публикует в канал.
# После проверки поменяй на False, чтобы работал фильтр по ключевым словам.
TEST_MODE = True

# Источники по теме похудения и здоровья
SOURCES = [
    {
        "name": "💪 Лайфхакер | Здоровье",
        "url": "https://lifehacker.ru/topics/health/feed/",
        "keywords": [
            "похуд", "вес", "диет", "калори", "питани", "жир", "метаболизм",
            "трениров", "спорт", "белок", "сахар", "здоров", "сон", "витамин",
            "фитнес", "кардио", "дефицит"
        ],
    },
    {
        "name": "🔬 N+1 | Медицина и здоровье",
        "url": "https://nplus1.ru/rss",
        "keywords": [
            "похуд", "ожирен", "вес", "диет", "калори", "метаболизм",
            "питани", "инсулин", "диабет", "холестерин", "микробиом", "здоров",
            "сон", "физическ"
        ],
    },
    {
        "name": "🩺 Harvard Health Blog",
        "url": "https://www.health.harvard.edu/blog/feed",
        "keywords": [
            "weight", "loss", "diet", "calorie", "nutrition", "fat",
            "metabolism", "exercise", "fitness", "protein", "sugar",
            "health", "sleep", "obesity", "gut"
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
print(f"HTTP-сервер запущен на порту {port}", flush=True)

seen_links = load_seen()

print(
    f"Бот запущен (Похудение и здоровье). Проверка каждые {CHECK_INTERVAL // 60} мин. TEST_MODE={TEST_MODE}",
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

            if TEST_MODE and items:
                item = items[0]
                title = item.find("title").text if item.find("title") is not None else "Без заголовка"
                link = item.find("link").text if item.find("link") is not None else source["url"]
                pub_date = item.find("pubDate").text if item.find("pubDate") is not None else ""

                message = (
                    f"🧪 <b>ТЕСТ | {source['name']}</b>\n\n"
                    f"<b>{title}</b>\n\n"
                    f"🕒 <i>{pub_date}</i>\n"
                    f'🔗 <a href="{link}">Читать статью</a>'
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

                if link in seen_links:
                    continue

                if matches_keywords(f"{title} {desc}", source["keywords"]):
                    seen_links.add(link)
                    new_found += 1

                    message = (
                        f"<b>{source['name']}</b>\n\n"
                        f"<b>{title}</b>\n\n"
                        f"🕒 <i>{pub_date}</i>\n"
                        f'🔗 <a href="{link}">Читать статью</a>'
                    )
                    send_telegram(message)
                    time.sleep(2)
                else:
                    seen_links.add(link)

        except Exception as error:
            print(f"Ошибка в {source['name']}:", type(error).__name__, error, flush=True)
            send_telegram(f"⚠️ Ошибка при проверке {source['name']}: {type(error).__name__}")

        time.sleep(5)

    save_seen(seen_links)
    print(f"Проверка завершена. Найдено новых: {new_found}. Следующая через 1 час.", flush=True)

    time.sleep(CHECK_INTERVAL)
    
