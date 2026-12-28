import json
import os
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

# Файл для хранения уже отправленных ссылок (чтобы не было дубликатов)
SEEN_FILE = "seen_links.json"

# Настройки расписания (18:40 по времени Германии)
TARGET_HOUR = 18
TARGET_MINUTE = 40
TIMEZONE = ZoneInfo("Europe/Berlin")

# ВРЕМЕННЫЙ ТЕСТ: True = прислать по 1 самой свежей новости с каждого сайта БЕЗ фильтра слов,
# чтобы убедиться, что бот реально заходит на сайты и видит контент.
# После проверки поменяй на False, чтобы работал фильтр по ключевым словам.
TEST_MODE = True

# Настройка источников: название, ссылка на RSS, ключевые слова (в нижнем регистре)
SOURCES = [
    {
        "name": "🇺🇦 Кабінет Міністрів України",
        "url": "https://www.kmu.gov.ua/api/rss",
        "keywords": [
            "за кордон", "консуль", "паспорт", "військов", "кордон",
            "німеччин", "громадян", "резерв", "тимчасов", "захист", "документ"
        ],
    },
    {
        "name": "🇩🇪 BMI (МВД Германии)",
        "url": "https://www.bmi.bund.de/SiteGlobals/Functions/RSSFeed/DE/RSSNewsfeed/RSSNewsfeed.xml",
        "keywords": [
            "ukraine", "ukrainisch", "geflüchtet", "§ 24", "§24",
            "aufenthg", "aufenthaltserlaubnis", "vorübergehend", "schutz",
            "bürgergeld", "fortgeltung", "übergangsverordnung"
        ],
    },
    {
        "name": "🇩🇪 Tagesschau (Новости Германии)",
        "url": "https://www.tagesschau.de/xml/rss2/",
        "keywords": [
            "ukraine", "ukrainisch", "flüchtling", "§ 24", "§24",
            "bürgergeld", "aufenthalt", "migrati"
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

    do_HEAD = do_GET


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
    requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        },
        timeout=20,
    )


def matches_keywords(text, keywords):
    text_lower = text.lower()
    return any(kw in text_lower for kw in keywords)


# Запуск пинг-сервера для хостинга
port = int(os.environ.get("PORT", 10000))
server = HTTPServer(("0.0.0.0", port), Ping)
threading.Thread(target=server.serve_forever, daemon=True).start()

seen_links = load_seen()
last_run_date = None

print(
    f"Бот запущен. Ежедневная проверка в {TARGET_HOUR:02d}:{TARGET_MINUTE:02d} (Europe/Berlin). TEST_MODE={TEST_MODE}",
    flush=True,
)

while True:
    now = datetime.now(TIMEZONE)

    # Проверяем, наступило ли 18:40 и не запускался ли бот уже сегодня
    if now.hour == TARGET_HOUR and now.minute == TARGET_MINUTE and last_run_date != now.date():
        last_run_date = now.date()
        new_found = 0
        print(f"[{now.strftime('%d.%m.%Y %H:%M')}] Начинаю ежедневную проверку...", flush=True)

        for source in SOURCES:
            try:
                print(f"Проверяю {source['name']}...", flush=True)
                r = requests.get(source["url"], headers=HEADERS, timeout=20)
                r.raise_for_status()

                root = ET.fromstring(r.content)
                items = root.findall("./channel/item")

                if TEST_MODE and items:
                    # В тестовом режиме берём самую первую (свежую) новость без фильтра слов
                    item = items[0]
                    title = item.find("title").text if item.find("title") is not None else "Без заголовка"
                    link = item.find("link").text if item.find("link") is not None else source["url"]
                    pub_date = item.find("pubDate").text if item.find("pubDate") is not None else ""

                    message = (
                        f"🧪 <b>ТЕСТ | {source['name']}</b>\n\n"
                        f"<b>{title}</b>\n\n"
                        f"🕒 <i>{pub_date}</i>\n"
                        f'🔗 <a href="{link}">Читать на официальном сайте</a>'
                    )
                    send_telegram(message)
                    new_found += 1
                    time.sleep(2)
                    continue

                for item in items[:25]:  # Проверяем последние 25 записей в ленте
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
                            f'🔗 <a href="{link}">Читать на официальном сайте</a>'
                        )
                        send_telegram(message)
                        time.sleep(2)  # Пауза между сообщениями в Telegram
                    else:
                        # Запоминаем просмотренную новость, даже если она не подошла по словам
                        seen_links.add(link)

            except Exception as error:
                print(f"Ошибка в {source['name']}:", type(error).__name__, error, flush=True)
                send_telegram(f"⚠️ Ошибка при проверке {source['name']}: {type(error).__name__}")

            time.sleep(5)  # Вежливая пауза между разными сайтами

        save_seen(seen_links)
        print(f"Проверка завершена. Найдено новых: {new_found}.", flush=True)

    # Проверяем время каждые 20 секунд, чтобы не пропустить 18:40
    time.sleep(20)
    
