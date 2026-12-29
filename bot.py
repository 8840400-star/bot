import html
import json
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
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
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()

# --- ОСНОВНЫЕ НАСТРОЙКИ ---
SEEN_FILE = "seen_links.json"
CHECK_INTERVAL = 8600  # 1 час (в секундах)
TIMEZONE = ZoneInfo("Europe/Berlin")
MAX_POSTS_PER_RUN = 1
TEST_MODE = False  # False = публикация только новых

# --- ИСТОЧНИКИ RSS ---
SOURCES = [
    {
        "name": "FOCUS Gesundheit",
        "url": "https://rss.focus.de/gesundheit/",
    },
    # {
    #     "name": "BR Gesundheit",
    #     "url": "https://www.br.de/nachrichten/wissen/gesundheit-rss-100.xml",
    # },
]

# --- КЛЮЧЕВЫЕ СЛОВА ПО ПОХУДЕНИЮ ---
WEIGHT_LOSS_KEYWORDS = [
    "abnehmen",
    "gewichtsverlust",
    "gewicht verlieren",
    "gewicht reduzieren",
    "diät",
    "kaloriendefizit",
    "kalorien",
    "adipositas",
    "fettverbrennung",
    "bauchfett",
    "stoffwechsel",
    "jo-jo-effekt",
    "übergewicht",
    "abnehmspritze",
    "wegovy",
    "ozempic",
    "fasten",
    "intervallfasten",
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

    do_HEAD = do_GET

    def log_message(self, format, *args):
        return


def run_ping_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), PingHandler)
    logging.info(f"Пинг-сервер запущен на порту {port}")
    server.serve_forever()


# --- РАБОТА С ПАМЯТЬЮ ССЫЛОК ---
def load_seen():
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_seen(seen):
    try:
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(list(seen), f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error(f"Ошибка сохранения {SEEN_FILE}: {e}")


# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
def clean_html(text):
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def matches_keywords(title, desc):
    combined = f"{title} {desc}".lower()
    return any(kw in combined for kw in WEIGHT_LOSS_KEYWORDS)


# --- ЗАПРОС К GEMINI ---
def summarize_with_gemini(title, desc):
    if not GEMINI_API_KEY:
        logging.warning("GEMINI_API_KEY не задан — отправляю без перевода.")
        return ""

    clean_desc = clean_html(desc)
    prompt = (
        "Ты редактор Telegram-канала про здоровье и похудение.\n"
        "На основе заголовка и описания статьи напиши краткую, законченную выжимку на русском языке (2–3 предложения).\n"
        "Не используй markdown-разметку, не обрезай предложения на полуслове.\n"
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

    for attempt in range(1, 3):
        try:
            logging.info(f"Запрос к Gemini ({GEMINI_MODEL}), попытка {attempt}...")
            resp = requests.post(url, json=payload, timeout=30)
            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates", [])
                if candidates:
                    text = candidates[0]["content"]["parts"][0]["text"].strip()
                    if text:
                        return text
            else:
                logging.warning(f"Gemini вернул статус {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            logging.warning(f"Ошибка запроса к Gemini: {e}")

        if attempt < 2:
            time.sleep(20)

    return ""


# --- ОТПРАВКА В TELEGRAM ---
def send_telegram_message(text):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logging.error("Не заданы TELEGRAM_TOKEN или CHAT_ID!")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        resp = requests.post(url, json=payload, timeout=20)
        if resp.status_code == 200:
            logging.info("Пост успешно отправлен в Telegram.")
            return True
        logging.error(f"Ошибка Telegram ({resp.status_code}): {resp.text}")
        return False
    except Exception as e:
        logging.error(f"Сбой при отправке в Telegram: {e}")
        return False


def format_post(source_name, title, pub_date, link, summary_ru):
    safe_source = html.escape(source_name)
    safe_title = html.escape(title)
    safe_date = html.escape(pub_date)
    safe_summary = html.escape(summary_ru)

    if safe_summary:
        return (
            f"<b>{safe_source}</b>\n\n"
            f"{safe_summary}\n\n"
            f"<i>{safe_title}</i>\n"
            f"{safe_date}\n"
            f'<a href="{link}">Читать статью</a>'
        )
    return (
        f"<b>{safe_source}</b>\n\n"
        f"<i>{safe_title}</i>\n"
        f"{safe_date}\n"
        f'<a href="{link}">Читать статью</a>'
    )


# --- ОСНОВНОЙ ЦИКЛ ПРОВЕРКИ ---
def fetch_and_process():
    seen = load_seen()
    posts_sent = 0
    now_str = datetime.now(TIMEZONE).strftime("%d.%m.%Y %H:%M")
    logging.info(f"Проверка новостей ({now_str})...")

    for source in SOURCES:
        if posts_sent >= MAX_POSTS_PER_RUN:
            break

        name = source["name"]
        url = source["url"]
        logging.info(f"Проверяю {name}...")

        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except Exception as e:
            logging.error(f"Ошибка в {name}: {e}")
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
            pub_date = date_el.text.strip() if date_el is not None and date_el.text else ""

            if not link or (not TEST_MODE and link in seen):
                continue

            if not matches_keywords(title, desc):
                continue

            logging.info(f"Найдена подходящая новость: {title}")
            summary_ru = summarize_with_gemini(title, desc)
            message = format_post(name, title, pub_date, link, summary_ru)

            if send_telegram_message(message):
                seen.add(link)
                save_seen(seen)
                posts_sent += 1
            else:
                logging.error("Не удалось отправить сообщение в Telegram.")

    logging.info(f"Проверка завершена. Опубликовано постов: {posts_sent}")


def main():
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logging.error("Проверь переменные TELEGRAM_TOKEN и CHAT_ID в Render!")

    threading.Thread(target=run_ping_server, daemon=True).start()

    while True:
        try:
            fetch_and_process()
        except Exception as e:
            logging.error(f"Непредвиденная ошибка: {e}")

        logging.info(f"Пауза {CHECK_INTERVAL} сек. до следующей проверки...")
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
    
