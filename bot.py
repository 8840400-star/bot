import html
import json
import os
import re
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
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# Модель Gemini для суммаризации
GEMINI_MODEL = "gemini-2.0-flash"

# Файл для хранения уже отправленных ссылок (защита от дублей)
SEEN_FILE = "seen_links.json"

# Интервал проверки в секундах (3600 = 1 час)
CHECK_INTERVAL = 3600
TIMEZONE = ZoneInfo("Europe/Berlin")

# Лимит публикаций за одну проверку (1 статья в час)
MAX_POSTS_PER_RUN = 1

# Рабочий режим (False = публикация только по фильтру ключевых слов)
TEST_MODE = False

# СТРОГИЙ список ключевых слов только про похудение и снижение веса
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
        "name": "🩺 FOCUS Gesundheit",
        "url": "https://rss.focus.de/gesundheit/",
    },
    {
        "name": "🌿 BR Gesundheit",
        "url": "https://www.br.de/nachrichten/feed/rss/gesundheit/",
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


def clean_html(text):
    """Убирает HTML-теги из RSS-описания."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def summarize_with_gemini(title, desc):
    """Делает короткую выжимку статьи на русском языке через Gemini API с повторами."""
    if not GEMINI_API_KEY:
        print("GEMINI_API_KEY не задан, отправляю без суммаризации.", flush=True)
        return ""

    clean_desc = clean_html(desc)
    prompt = (
        "Ты редактор Telegram-канала про похудение и здоровье. "
        "На основе заголовка и описания немецкой статьи сделай краткую, "
        "понятную выжимку на русском языке (2–3 коротких предложения, без воды, "
        "без markdown-разметки и звёздочек).\n\n"
        f"Заголовок: {title}\n"
        f"Описание: {clean_desc}"
    )

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 250},
    }

    for attempt in range(1, 4):  # 3 попытки
        try:
            print(f"Запрос к Gemini (попытка {attempt}/3)...", flush=True)
            resp = requests.post(url, json=payload, timeout=60)
            if resp.ok:
                data = resp.json()
                summary = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                return html.escape(summary)
            else:
                print(
                    f"Ошибка Gemini API ({resp.status_code}) на попытке {attempt}: {resp.text}",
                    flush=True,
                )
        except Exception as e:
            print(f"Сбой запроса к Gemini на попытке {attempt}: {e}", flush=True)

        if attempt < 3:
            time.sleep(5)  # Пауза перед следующей попыткой

    return ""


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


def calculate_relevance(title, desc, keywords):
    """Считает релевантность статьи: совпадения в заголовке дают больше баллов."""
    title_lower = title.lower()
    desc_lower = desc.lower()
    score = 0
    for kw in keywords:
        if kw in title_lower:
            score += 3  # Заголовок важнее
        elif kw in desc_lower:
            score += 1
    return score


def main():
    port = int(os.environ.get("PORT", 10000))
    server = ThreadingHTTPServer(("0.0.0.0", port), PingHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"HTTP-сервер запущен на порту {port}", flush=True)

    seen_links = load_seen()
    print(
        f"Бот запущен. Проверка каждые {CHECK_INTERVAL // 60} мин. "
        f"Лимит: {MAX_POSTS_PER_RUN} пост/час. TEST_MODE={TEST_MODE}. "
        f"Gemini={bool(GEMINI_API_KEY)}",
        flush=True,
    )

    while True:
        now = datetime.now(TIMEZONE)
        candidates = []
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

                    score = calculate_relevance(title, desc, WEIGHT_LOSS_KEYWORDS)
                    if score > 0:
                        candidates.append({
                            "score": score,
                            "source_name": source["name"],
                            "title": title,
                            "desc": desc,
                            "link": link,
                            "pub_date": pub_date,
                        })
                    else:
                        # Неподходящие статьи сразу помечаем как просмотренные
                        seen_links.add(link)

            except Exception as error:
                print(
                    f"Ошибка в {source['name']}: {type(error).__name__} {error}",
                    flush=True,
                )

            time.sleep(2)

        # Сортируем подходящие статьи: сначала с наибольшим количеством совпадений
        candidates.sort(key=lambda x: x["score"], reverse=True)

        sent_count = 0
        for article in candidates[:MAX_POSTS_PER_RUN]:
            summary = summarize_with_gemini(article["title"], article["desc"])
            summary_block = f"\n\n💡 {summary}" if summary else ""

            message = (
                f"<b>{article['source_name']}</b>\n\n"
                f"<b>{html.escape(article['title'])}</b>"
                f"{summary_block}\n\n"
                f"🕒 <i>{article['pub_date']}</i>\n"
                f'🔗 <a href="{article["link"]}">Artikel lesen</a>'
            )
            send_telegram(message)
            seen_links.add(article["link"])
            sent_count += 1
            print(
                f"Отправлено (score={article['score']}): {article['title']}",
                flush=True,
            )

        save_seen(seen_links)
        print(
            f"Проверка завершена. Подходящих в очереди: {len(candidates)}. "
            f"Отправлено: {sent_count}. Следующая через 1 час.",
            flush=True,
        )
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
    
