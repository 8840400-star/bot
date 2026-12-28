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
        w = requests.get(
            "https://api.met.no/weatherapi/locationforecast/2.0/compact"
            "?lat=50.684&lon=10.919",
            headers={"User-Agent": "weather-bot github.com/8840400-star/bot"},
            timeout=20,
        )
        print("Погода:", w.status_code, flush=True)
        w.raise_for_status()

        hours = w.json()["properties"]["timeseries"]
        now = hours[0]["data"]["instant"]["details"]
        temps = [
            h["data"]["instant"]["details"]["air_temperature"]
            for h in hours[:12]
        ]
        rain = (
            hours[0]["data"]
            .get("next_1_hours", {})
            .get("details", {})
            .get("precipitation_amount", 0)
        )

        text = (
            "<b>Ильменау</b> 🏙️\n\n"
            f"<b>Сейчас:</b> {now['air_temperature']}°C\n"
            f"<b>Ветер:</b> {now['wind_speed']} м/с 💨\n"
            f"<b>Влажность:</b> {now['relative_humidity']}% 💧\n"
            f"<b>Осадки за час:</b> {rain} мм 🌧️\n\n"
            "<i>Ближайшие 12 часов:</i>\n"
            f"от <b>{min(temps)}°C</b> до <b>{max(temps)}°C</b> 🌡️"
        )
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": text,
                "parse_mode": "HTML",
            },
            timeout=20,
        )
        print("Telegram ответил:", r.status_code, flush=True)
    except Exception as error:
        print("Ошибка:", type(error).__name__, error, flush=True)

    time.sleep(120)
    
