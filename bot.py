import os
import json
import urllib.request
import urllib.parse
import urllib.error

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ["TWELVE_DATA_API_KEY"]

def send_message(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = json.dumps({
        "chat_id": CHAT_ID,
        "text": text
    }).encode()

    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30):
        pass

def get_candles(interval):
    params = urllib.parse.urlencode({
        "symbol": "XAU/USD",
        "interval": interval,
        "outputsize": 100,
        "apikey": API_KEY
    })
    url = "https://api.twelvedata.com/time_series?" + params

    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            result = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"API HTTP {e.code}") from None

    if not result.get("values"):
        raise RuntimeError(
            f"API error code: {result.get('code', 'unknown')}"
        )

    return result["values"]

try:
    message = "GOLD XAU PRO\n"
    message += "ТЕСТ КОТИРОВОК XAUUSD\n\n"

    for interval in ["5min", "15min", "1h", "4h"]:
        candles = get_candles(interval)
        last = candles[0]

        message += (
            f"{interval}: {last['close']}\n"
            f"Свечей: {len(candles)}\n"
            f"Время: {last['datetime']}\n\n"
        )

    message += "Котировки подключены!"
    send_message(message)

except Exception as e:
    send_message("Ошибка получения данных: " + str(e))
    raise SystemExit(1)
