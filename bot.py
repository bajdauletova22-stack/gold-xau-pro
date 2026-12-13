import os
import json
import urllib.request

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

message = (
    "GOLD XAU PRO\n"
    "Bot connected successfully!\n"
    "Symbol: XAUUSD\n"
    "Timeframes: M5 / M15\n"
    "Mode: SIGNALS\n"
    "Risk: 3%"
)

url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

data = json.dumps({
    "chat_id": CHAT_ID,
    "text": message
}).encode()

request = urllib.request.Request(
    url,
    data=data,
    headers={"Content-Type": "application/json"}
)

with urllib.request.urlopen(request) as response:
    print("Message sent successfully")
