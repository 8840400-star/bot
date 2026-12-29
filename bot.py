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

# --- ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ (из Render) ---
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Ссылки на RSS-ленты (можно задать через запятую в env RSS_URLS)
DEFAULT_RSS = "https://www.tagesschau.de/infoservices/alle-meldungen-100~rss2.xml"
RSS_URLS = [u.strip() for u in os.getenv("RSS_URLS", DEFAULT_RSS).split(",") if u.strip()]

# Интервал публикаций: 2 часа (7200 секунд)
POST_INTERVAL_SECONDS = 2 * 60 * 60

# Модели для попытки перевода (по очереди)
GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash"]

# Память уже опубликованных ссылок (чтобы не дублировать)
posted_links = set()


# --- МИНИ-СЕРВЕР ДЛЯ RENDER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running")

    def log_message(self, format, *args):
        pass  # не засоряем логи


def run_health_server():
    port = int(os.getenv("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logging.info(f"HTTP-сервер запущен на порту {port}")
    server.serve_forever()


# --- ПАРСИНГ RSS ---
def fetch_latest_news():
    for url in RSS_URLS:
        try:
            resp = requests.get(url, timeout=15)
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


# --- ПОПЫТКА ПЕРЕВОДА ЧЕРЕЗ GEMINI ---
def try_translate_with_gemini(title, description):
    if not GEMINI_API_KEY:
        logging.warning("GEMINI_API_KEY не задан — публикуем оригинал.")
        return None

    prompt = (
        "Переведи на русский язык и сделай короткий, понятный новостной пост (заголовок + 2-3 предложения сути) "
        "без лишних вступлений.\n\n"
        f"Заголовок: {title}\n"
        f"Текст: {description}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}]
    }

    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(1, 3):
            try:
                logging.info(f"Запрос к Gemini ({model}, попытка {attempt}/2)...")
                resp = requests.post(url, json=payload, timeout=20)
                if resp.status_code == 200:
                    data = resp.json()
                    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if text:
                        logging.info("Перевод от Gemini успешно получен.")
                        return text
                else:
                    logging.warning(f"Gemini ({model}) вернул {resp.status_code}: {resp.text[:150]}")
            except Exception as e:
                logging.warning(f"Сбой Gemini ({model}, попытка {attempt}/2): {e}")
            time.sleep(5)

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
    logging.info("Бот запущен. Интервал публикаций: раз в 2 часа.")
    while True:
        try:
            news = fetch_latest_news()
            if not news:
                logging.info("Новых новостей пока нет.")
            else:
                title = news["title"]
                desc = news["description"]
                link = news["link"]

                translated = try_translate_with_gemini(title, desc)

                if translated:
                    message = f"{translated}\n\n🔗 {link}"
                else:
                    logging.warning(f"Публикуем оригинал без перевода: {title}")
                    if desc:
                        message = f"{title}\n\n{desc}\n\n🔗 {link}"
                    else:
                        message = f"{title}\n\n🔗 {link}"

                if send_to_telegram(message):
                    posted_links.add(link)
        except Exception as e:
            logging.error(f"Неожиданная ошибка в цикле: {e}")

        logging.info(f"Ждём {POST_INTERVAL_SECONDS // 3600} ч. до следующей публикации...")
        time.sleep(POST_INTERVAL_SECONDS)


if __name__ == "__main__":
    threading.Thread(target=run_health_server, daemon=True).start()
    main_loop()
    
