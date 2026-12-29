import os
import time
import threading
import logging
import xml.etree.ElementTree as ET
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests

# --- НАСТРОЙКИ ЛОГОВ ---
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)

# --- ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ (из настроек Render) ---
TELEGRAM_BOT_TOKEN = (
    os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN", "")
).strip()
TELEGRAM_CHAT_ID = (
    os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID", "")
).strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

DEFAULT_RSS = "https://www.tagesschau.de/infoservices/alle-meldungen-100~rss2.xml"
RSS_URLS = [
    u.strip()
    for u in os.getenv("RSS_URLS", DEFAULT_RSS).split(",")
    if u.strip()
]

# Интервал публикаций в секундах (по умолчанию 2 часа = 7200 сек)
POST_INTERVAL_SECONDS = int(os.getenv("POST_INTERVAL_SECONDS", 2 * 60 * 60))

# Модель Gemini
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()

# Хранилище уже отправленных ссылок (в памяти)
posted_links = set()


# --- МИНИ-СЕРВЕР ДЛЯ RENDER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Bot is running")

    def log_message(self, format, *args):
        pass  # не засоряем логи


def run_health_server():
    port = int(os.getenv("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logging.info(f"HTTP-сервер запущен на порту {port}")
    server.serve_forever()


# --- ПОЛУЧЕНИЕ НОВОСТИ ИЗ RSS ---
def fetch_latest_news():
    headers = {"User-Agent": "Mozilla/5.0"}
    for url in RSS_URLS:
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                desc = (item.findtext("description") or "").strip()
                if link and link not in posted_links:
                    return {"title": title, "description": desc, "link": link}
        except Exception as e:
            logging.error(f"Ошибка загрузки RSS ({url}): {e}")
    return None


# --- ПОПЫТКА ПЕРЕВОДА ЧЕРЕЗ GEMINI (1 ПОПЫТКА, БЕЗ СПАМА) ---
def try_translate_with_gemini(title, description):
    if not GEMINI_API_KEY:
        logging.info("GEMINI_API_KEY не задан — отправляем оригинал.")
        return None

    prompt = (
        "Переведи на русский язык и сделай короткий новостной пост "
        "(заголовок + 2-3 предложения сути) без лишних вступлений.\n\n"
        f"Заголовок: {title}\n"
        f"Текст: {description}"
    )

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    payload = {"contents": [{"parts": [{"text": prompt}]}]}

    try:
        logging.info(f"Запрос к Gemini ({GEMINI_MODEL})...")
        resp = requests.post(url, json=payload, timeout=20)
        if resp.status_code == 200:
            data = resp.json()
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts and parts[0].get("text"):
                    logging.info("Перевод успешно получен.")
                    return parts[0]["text"].strip()
        logging.warning(
            f"Gemini вернул {resp.status_code} — публикуем оригинал."
        )
    except Exception as e:
        logging.warning(f"Сбой запроса к Gemini ({e}) — публикуем оригинал.")

    return None


# --- ОТПРАВКА В TELEGRAM ---
def send_to_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logging.error("Не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID!")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "disable_web_page_preview": False,
    }

    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            logging.info("Пост успешно отправлен в Telegram.")
            return True
        logging.error(f"Ошибка Telegram ({resp.status_code}): {resp.text}")
    except Exception as e:
        logging.error(f"Сбой при отправке в Telegram: {e}")

    return False


# --- ОСНОВНОЙ ЦИКЛ ---
def main_loop():
    logging.info(
        f"Бот запущен. Интервал: {POST_INTERVAL_SECONDS} сек. "
        f"Модель: {GEMINI_MODEL}"
    )
    while True:
        try:
            news = fetch_latest_news()
            if not news:
                logging.info("Новых новостей пока нет.")
            else:
                title = news["title"]
                desc = news["description"]
                link = news["link"]

                # Пробуем перевести; если не вышло — берём оригинал
                translated = try_translate_with_gemini(title, desc)
                if translated:
                    message = f"{translated}\n\n🔗 {link}"
                elif desc:
                    message = f"{title}\n\n{desc}\n\n🔗 {link}"
                else:
                    message = f"{title}\n\n🔗 {link}"

                # Отправка в Telegram сработает в любом случае
                if send_to_telegram(message):
                    posted_links.add(link)

        except Exception as e:
            logging.error(f"Неожиданная ошибка в цикле: {e}")

        logging.info(f"Пауза {POST_INTERVAL_SECONDS} сек. до следующей проверки...")
        time.sleep(POST_INTERVAL_SECONDS)


if __name__ == "__main__":
    threading.Thread(target=run_health_server, daemon=True).start()
    main_loop()
    
