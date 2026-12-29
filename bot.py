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
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

# --- ОСНОВНЫЕ НАСТРОЙКИ ---
SEEN_FILE = "seen_links.json"
CHECK_INTERVAL = 3600  # 1 час (в секундах)
TIMEZONE = ZoneInfo("Europe/Berlin")
MAX_POSTS_PER_RUN = 1
TEST_MODE = False  # False = публикация только новых
# Своя картинка (прямая ссылка на jpg/png). Пусто = картинка из RSS
IMAGE_URL = os.getenv("IMAGE_URL", "").strip()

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


# --- РАБОТА С ПАМЯТЬЮ ССЫЛОК ---
def load_seen():
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception as e:
            logging.error(f"Ошибка чтения {SEEN_FILE}: {e}")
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
        logging.warning("GEMINI_API_KEY не задан.")
        return ""

    prompt = (
        "Ты редактор Telegram-канала про здоровье и похудение.\n"
        "Напиши пост на русском по заголовку и описанию статьи.\n"
        "Строго такой вид:\n"
        "цепляющая первая фраза с одним эмодзи\n"
        "(пустая строка)\n"
        "2–3 коротких пункта, каждый с новой строки и начинается с 🔹\n"
        "(пустая строка)\n"
        "короткий вопрос к читателю и 👇\n\n"
        "Не длиннее 600 знаков. Без markdown и ссылок.\n"
        "Не добавляй фактов, которых нет в описании.\n\n"
        f"Заголовок: {title}\n"
        f"Описание: {desc}"
    )

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "maxOutputTokens": 2000,
            "thinkingConfig": {"thinkingLevel": "low"},
        },
    }

    for attempt in range(1, 3):
        try:
            logging.info(f"Запрос к Gemini ({GEMINI_MODEL}), попытка {attempt}...")
            resp = requests.post(
                url,
                json=payload,
                headers={"x-goog-api-key": GEMINI_API_KEY},
                timeout=30,
            )
            if resp.status_code == 200:
                candidate = (resp.json().get("candidates") or [{}])[0]
                reason = candidate.get("finishReason")
                parts = candidate.get("content", {}).get("parts", [])
                text = "".join(
                    p.get("text", "") for p in parts if not p.get("thought")
                ).strip()
                # Берём только полностью законченный ответ
                if reason == "STOP" and text:
                    return text
                logging.warning(f"Gemini дал неполный ответ: {reason}")
            else:
                logging.warning(
                    f"Gemini вернул статус {resp.status_code}: {resp.text[:200]}"
                )
        except Exception as e:
            logging.warning(f"Ошибка запроса к Gemini: {e}")

        if attempt < 2:
            time.sleep(20)

    return ""


# --- ОТПРАВКА В TELEGRAM ---
def telegram_request(method, payload):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    try:
        resp = requests.post(url, json=payload, timeout=20)
        if resp.status_code == 200:
            logging.info("Пост успешно отправлен в Telegram.")
            return True
        logging.error(f"Ошибка Telegram ({resp.status_code}): {resp.text}")
    except Exception as e:
        # Прячем токен, чтобы он не попал в логи
        safe_error = str(e).replace(TELEGRAM_TOKEN, "***")
        logging.error(f"Сбой при отправке в Telegram: {safe_error}")
    return False


def send_post(text, image):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logging.error("Не заданы TELEGRAM_TOKEN или CHAT_ID!")
        return False

    # Картинка сверху, текст под ней (подпись максимум 1024 знака)
    if image and len(text) <= 1024:
        payload = {
            "chat_id": CHAT_ID,
            "photo": image,
            "caption": text,
            "parse_mode": "HTML",
        }
        if telegram_request("sendPhoto", payload):
            return True

    # Запасной вариант: только текст, без развёрнутого превью
    return telegram_request("sendMessage", {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    })


def find_image(item):
    if IMAGE_URL:
        return IMAGE_URL
    for el in item:
        tag = el.tag.split("}")[-1]
        url = el.get("url", "")
        kind = el.get("type", "") or el.get("medium", "")
        if tag in ("enclosure", "content", "thumbnail") and url:
            if tag == "thumbnail" or kind.startswith("image"):
                return url
    match = re.search(
        r'<img[^>]+src="([^"]+)"', item.findtext("description") or ""
    )
    return match.group(1) if match else ""


def format_post(summary_ru, link):
    return (
        f"{html.escape(summary_ru)}\n\n"
        f'<a href="{html.escape(link)}">Читать статью</a>'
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
        logging.info(f"Проверяю {name}...")

        try:
            resp = requests.get(source["url"], headers=HEADERS, timeout=20)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except Exception as e:
            logging.error(f"Ошибка в {name}: {e}")
            continue

        for item in root.findall(".//item"):
            if posts_sent >= MAX_POSTS_PER_RUN:
                break

            title = clean_html(item.findtext("title"))
            link = (item.findtext("link") or "").strip()
            desc = clean_html(item.findtext("description"))

            if not link or (not TEST_MODE and link in seen):
                continue

            if not matches_keywords(title, desc):
                continue

            logging.info(f"Найдена подходящая новость: {title}")
            summary_ru = summarize_with_gemini(title, desc)
            if not summary_ru:
                logging.warning("Нет перевода, попробую в следующий раз.")
                break

            message = format_post(summary_ru, link)

            if send_post(message, find_image(item)):
                seen.add(link)
                save_seen(seen)
                posts_sent += 1
            else:
                logging.error("Не удалось отправить сообщение в Telegram.")
                break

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
    
