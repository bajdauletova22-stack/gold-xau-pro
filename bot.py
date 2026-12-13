import os
import json
import math
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ["TWELVE_DATA_API_KEY"]

BALANCE = 2000
RISK = 0.03
RR = 3
CONTRACT = 100

def send(text):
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

def candles(tf, minutes):
    params = urllib.parse.urlencode({
        "symbol": "XAU/USD",
        "interval": tf,
        "outputsize": 200,
        "timezone": "UTC",
        "apikey": API_KEY
    })
    url = "https://api.twelvedata.com/time_series?" + params
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            result = json.load(r)
    except Exception:
        raise RuntimeError("Ошибка API") from None

    if not result.get("values"):
        raise RuntimeError("Нет котировок")

    now = datetime.now(timezone.utc)
    rows = []

    for c in reversed(result["values"]):
        t = datetime.strptime(
            c["datetime"], "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=timezone.utc)

        end = t + timedelta(minutes=minutes)

        if end <= now:
            rows.append({
                "t": end,
                "o": float(c["open"]),
                "h": float(c["high"]),
                "l": float(c["low"]),
                "c": float(c["close"])
            })

    if len(rows) < 100:
        raise RuntimeError("Мало свечей")

    age = (now - rows[-1]["t"]).total_seconds()

    if age > minutes * 120:
        raise RuntimeError("Котировки устарели")

    return rows

def ema(values, n):
    k = 2 / (n + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e

def trend(rows):
    closes = [x["c"] for x in rows]
    fast = ema(closes, 20)
    slow = ema(closes, 50)

    if closes[-1] > fast > slow:
        return "BUY"
    if closes[-1] < fast < slow:
        return "SELL"
    return "WAIT"

def atr(rows):
    tr = []
    for i in range(1, len(rows)):
        c = rows[i]
        p = rows[i-1]["c"]
        tr.append(max(
            c["h"] - c["l"],
            abs(c["h"] - p),
            abs(c["l"] - p)
        ))
    return sum(tr[-14:]) / 14

def analyze():
    h4 = candles("4h", 240)
    h1 = candles("1h", 60)
    m15 = candles("15min", 15)
    m5 = candles("5min", 5)

    direction = trend(h4)

    if direction == "WAIT" or direction != trend(h1):
        return

    a = atr(m15)
    if a <= 0:
        return

    setup = m15[-1]
    zone = m15[-21:-1]
    low = min(x["l"] for x in zone)
    high = max(x["h"] for x in zone)

    last = m5[-1]
    previous = m5[-7:-1]
    entry = last["c"]

    if last["t"] <= setup["t"]:
        return

    if direction == "BUY":
        sweep = setup["l"] < low and setup["c"] > low
        bos = entry > max(x["h"] for x in previous)
        if not (sweep and bos):
            return

        sl = math.floor(
            (min(setup["l"], last["l"]) - a * 0.2) * 100
        ) / 100

        entry = round(entry, 2)
        distance = entry - sl
        target = round(entry + RR * distance, 2)

        resistance = [
            x["h"] for x in h1[-80:]
            if x["h"] > entry
        ]
        if resistance and min(resistance) < target:
            return

    else:
        sweep = setup["h"] > high and setup["c"] < high
        bos = entry < min(x["l"] for x in previous)
        if not (sweep and bos):
            return

        sl = math.ceil(
            (max(setup["h"], last["h"]) + a * 0.2) * 100
        ) / 100

        entry = round(entry, 2)
        distance = sl - entry
        target = round(entry - RR * distance, 2)

        support = [
            x["l"] for x in h1[-80:]
            if x["l"] < entry
        ]
        if support and max(support) > target:
            return

    if distance <= 0:
        return

    if distance < a * 0.5 or distance > a * 3:
        return

    risk_money = BALANCE * RISK
    lot = math.floor(
        risk_money / (distance * CONTRACT) * 100
    ) / 100

    if lot < 0.01:
        return

    loss = lot * CONTRACT * distance
    profit = loss * RR
    icon = "🟢" if direction == "BUY" else "🔴"

    send(
        f"⚡ GOLD XAU PRO\n\n"
        f"{icon} XAUUSD {direction}\n\n"
        f"ENTRY: {entry:.2f}\n"
        f"STOP LOSS: {sl:.2f}\n"
        f"TAKE PROFIT: {target:.2f}\n\n"
        f"R:R 1:3\n"
        f"Лот: {lot:.2f}\n"
        f"Риск: ${loss:.2f}\n"
        f"Цель: ${profit:.2f}\n\n"
        f"H4/H1: {direction}\n"
        f"M15: Liquidity Sweep\n"
        f"M5: BOS\n"
        f"Свеча UTC: {last['t']}\n"
        f"Источник: Twelve Data\n"
        f"ДЕМО — проверь цену в MT5"
    )

try:
    analyze()
    print("Analysis completed")
except Exception:
    print("Data unavailable or outdated")
    raise SystemExit(1)
