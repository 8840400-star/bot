import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]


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
        data = requests.get(
            "https://api.open-meteo.com/v1/forecast"
            "?latitude=50.684&longitude=10.919"
            "&current=temperature_2m,apparent_temperature,wind_speed_10m"
            "&daily=temperature_2m_min,temperature_2m_max,"
            "precipitation_probability_max"
            "&timezone=Europe/Berlin&forecast_days=1",
            timeout=20,
        ).json()
        print(data.get("reason"), flush=True)
        now = data["current"]
        day = data["daily"]
        text = (
            f"Ильменау, {now['time'][-5:]}\n"
            f"Сейчас {now['temperature_2m']}°C, "
            f"ощущается {now['apparent_temperature']}°C\n"
            f"Ветер {now['wind_speed_10m']} км/ч\n"
            f"Сегодня от {day['temperature_2m_min'][0]} "
            f"до {day['temperature_2m_max'][0]}°C\n"
            f"Осадки: {day['precipitation_probability_max'][0]}%"
        )
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text},
            timeout=20,
        )
        print("Telegram ответил:", r.status_code, flush=True)
    except Exception as error:
        print("Ошибка:", type(error).__name__, flush=True)
    time.sleep(120)

