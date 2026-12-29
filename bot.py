import os
import json
import time
import logging
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests
import feedparser

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S"
)

# ================= НАСТРОЙКИ (из переменных окружения Render) =================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# Модель Gemini (при необходимости можно поменять на gemini-2.5-flash и т.п.)
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"

# Список RSS-лент (уберите или замените ссылки, которые выдают 404)
RSS_FEEDS = {
    "FOCUS Gesundheit": "https://rss.focus.de/gesundheit/",
    # "BR Gesundheit": "https://www.br.de/nachrichten/feed/rss/gesundheit/",  # Отключено, так как давало 404
}

# Ключевые слова для фильтрации (если список пуст — берутся все новости)
KEYWORDS = [
    "medikament", "abnehm", "wegovy", "mounjaro", "ozempic",
    "diabetes", "herz", "krebs", "impf", "studie", "therapie"
]

SEEN_LINKS_FILE = "seen_links.json"
CHECK_INTERVAL = 3600  # Пауза между проверками лент (1 час = 3600 сек)
MAX_POSTS_PER_CHECK = 5  # Максимум постов за один проход
# ============================================================================


# --- Простой веб-сервер для Render, чтобы сервис считался "live" ---
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running")

    def log_message(self, format, *args):
        return  # Не засоряем логи пингами


def run_web_server():
    port = int(os.getenv("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logging.info(f"Веб-сервер запущен на порту {port}")
    server.serve_forever()


# --- Работа с историей ссылок ---
def load_seen_links():
    if not os.path.exists(SEEN_LINKS_FILE):
        return set()
    try:
        with open(SEEN_LINKS_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except Exception as e:
        logging.error(f"Ошибка чтения {SEEN_LINKS_FILE}: {e}")
        return set()


def save_seen_links(seen_links):
    try:
        with open(SEEN_LINKS_FILE, "w", encoding="utf-8") as f:
            json.dump(list(seen_links), f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.error(f"Ошибка сохранения {SEEN_LINKS_FILE}: {e}")


# --- Фильтрация по ключевым словам ---
def matches_keywords(title, desc):
    if not KEYWORDS:
        return True
    combined = f"{title} {desc}".lower()
    return any(kw.lower() in combined for kw in KEYWORDS)


# --- Запрос к Gemini с 3 попытками и паузой 20 секунд ---
def summarize_with_gemini(title, desc, attempts=3, delay=20, timeout=90):
    if not GEMINI_API_KEY:
        logging.error("Не задан GEMINI_API_KEY!")
        return None

    prompt = (
        "На основе заголовка и описания сделай краткую, лаконичную выжимку "
        "на русском языке для Telegram-канала. Начинай сразу с сути, без вступительных фраз.\n\n"
        f"Заголовок: {title}\n"
        f"Описание: {desc}"
    )

    headers = {"Content-Type": "application/json"}
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 400
        }
    }

    for attempt in range(1, attempts + 1):
        try:
            logging.info(f"Запрос к Gemini (попытка {attempt}/{attempts})...")
            response = requests.post(
                GEMINI_URL,
                headers=headers,
                json=payload,
                timeout=timeout
            )
            response.raise_for_status()
            data = response.json()

            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts and "text" in parts[0]:
                    text = parts[0]["text"].strip()
                    if text:
                        return text

            logging.warning(f"Gemini вернул пустой ответ (попытка {attempt}/{attempts}).")

        except Exception as e:
            logging.error(f"Сбой запроса к Gemini на попытке {attempt}/{attempts}: {e}")

        if attempt < attempts:
            logging.info(f"Пауза {delay} сек. перед повторной попыткой...")
            time.sleep(delay)

    return None


# --- Отправка сообщения в Telegram ---
def send_telegram_message(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logging.error("Не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID!")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }
    try:
        resp = requests.post(url, json=payload, timeout=30)
        resp.raise_for_status()
        return True
    except Exception as e:
        logging.error(f"Ошибка отправки в Telegram: {e}")
        return False


# --- Основной цикл проверки новостей ---
def check_feeds():
    seen_links = load_seen_links()
    sent_count = 0

    for source_name, feed_url in RSS_FEEDS.items():
        if sent_count >= MAX_POSTS_PER_CHECK:
            break

        logging.info(f"Проверяю {source_name}...")
        try:
            resp = requests.get(feed_url, timeout=30)
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as e:
            logging.error(f"Ошибка загрузки {source_name} ({feed_url}): {e}")
            continue

        for entry in feed.entries:
            if sent_count >= MAX_POSTS_PER_CHECK:
                break

            link = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            desc = entry.get("summary", entry.get("description", "")).strip()

            if not link or link in seen_links:
                continue

            if not matches_keywords(title, desc):
                continue

            # Запрашиваем перевод у Gemini (до 3 попыток с паузой 20 сек)
            summary_ru = summarize_with_gemini(title, desc)

            # Если перевод НЕ получен — пропускаем новость, ничего не постим
            if not summary_ru:
                logging.warning(f"Пропускаем '{title}': не удалось получить перевод от Gemini.")
                continue

            message = (
                f"<b>{source_name}</b>\n\n"
                f"{summary_ru}\n\n"
                f"🔗 <a href='{link}'>Читать статью</a>"
            )

            if send_telegram_message(message):
                logging.info(f"Отправлено: {title}")
                seen_links.add(link)
                save_seen_links(seen_links)
                sent_count += 1
                time.sleep(5)  # Небольшая пауза между постами

    logging.info(f"Проверка завершена. Отправлено: {sent_count}. Следующая через {CHECK_INTERVAL // 60} мин.")


if __name__ == "__main__":
    # Запускаем веб-сервер в отдельном потоке для Render
    threading.Thread(target=run_web_server, daemon=True).start()

    while True:
        check_feeds()
        time.sleep(CHECK_INTERVAL)
        
