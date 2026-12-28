import os
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

# Ссылка на RSS-ленту (можно заменить на любую другую)
RSS_URL = "https://www.tagesschau.de/xml/rss2/"


class Ping(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    do_HEAD = do_GET


port = int(os.environ.get("PORT", 10000))
server = HTTPServer(("0.0.0.0", port), Ping)
threading.Thread(target=server.serve_forever, daemon=True).start()

while True:
    try:
        r_rss = requests.get(RSS_URL, timeout=20)
        print("RSS:", r_rss.status_code, flush=True)
        r_rss.raise_for_status()

        root = ET.fromstring(r_rss.content)
        item = root.find("./channel/item")

        title = item.find("title").text
        link = item.find("link").text
        pub_date = item.find("pubDate").text

        text = (
            "📰 <b>Свежая новость</b>\n\n"
            f"<b>{title}</b>\n\n"
            f"🕒 <i>{pub_date}</i>\n"
            f'🔗 <a href="{link}">Читать полностью</a>'
        )

        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
            },
            timeout=20,
        )
        print("Telegram ответил:", r.status_code, flush=True)
    except Exception as error:
        print("Ошибка:", type(error).__name__, error, flush=True)

    time.sleep(120)
    
