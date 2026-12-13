import os
import json
import math
import urllib.request
import urllib.parse
from datetime import datetime, timezone

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ["TWELVE_DATA_API_KEY"]

BALANCE = 2000
RISK = 0.03
RR = 3
CONTRACT = 100

NOW = datetime.now(timezone.utc)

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
    with urllib.request.urlopen(req, timeout=30) as r:
        if not json.load(r).get("ok"):
            raise RuntimeError("Telegram error")

def candles(interval, minutes):
    params = urllib.parse.urlencode({
        "symbol": "XAU/USD",
        "interval": interval,
        "outputsize": 150,
        "timezone": "UTC",
        "apikey": API_KEY
    })
    url = "https://api.twelvedata.com/time_series?" + params

    with urllib.request.urlopen(url, timeout=30) as r:
        data = json.load(r)

    if "values" not in data:
        raise RuntimeError("Market data unavailable")

    result = []
    for v in reversed(data["values"]):
        t = datetime.fromisoformat(
            v["datetime"]
        ).replace(tzinfo=timezone.utc)

        age = (NOW - t).total_seconds()

        if age >= minutes * 60:
            result.append({
                "t": t,
                "o": float(v["open"]),
                "h": float(v["high"]),
                "l": float(v["low"]),
                "c": float(v["close"])
            })

    if len(result) < 60:
        raise RuntimeError("Not enough candles")

    age = (NOW - result[-1]["t"]).total_seconds()
    if age > minutes * 120 + 180:
        raise RuntimeError("Stale market data")

    return result

def ema(values, period):
    e = values[0]
    k = 2 / (period + 1)
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e

def atr(bars, period=14):
    tr = []
    for i in range(1, len(bars)):
        b = bars[i]
        p = bars[i-1]["c"]
        tr.append(max(
            b["h"] - b["l"],
            abs(b["h"] - p),
            abs(b["l"] - p)
        ))
    return sum(tr[-period:]) / period

def trend(bars):
    c = [b["c"] for b in bars]
    fast = ema(c, 20)
    slow = ema(c, 50)
    if c[-1] > fast > slow:
        return "BUY"
    if c[-1] < fast < slow:
        return "SELL"
    return None

def sweep(bars, side):
    for i in range(len(bars)-1, len(bars)-5, -1):
        b = bars[i]
        prev = bars[i-10:i]
        low = min(x["l"] for x in prev)
        high = max(x["h"] for x in prev)

        if side == "BUY":
            if b["l"] < low and b["c"] > low:
                return b

        if side == "SELL":
            if b["h"] > high and b["c"] < high:
                return b

    return None

def setup(bars, side, swept):
    last = bars[-1]

    for i in range(len(bars)-2, len(bars)-10, -1):
        b = bars[i]

        if b["t"].timestamp() < swept["t"].timestamp() + 900:
            continue

        prev = bars[i-6:i]
        a = bars[i-2]

        if side == "BUY":
            bos = b["c"] > max(x["h"] for x in prev)
            fvg = b["l"] > a["h"]
            if not (bos and fvg):
                continue
            lo, hi = a["h"], b["l"]

        else:
            bos = b["c"] < min(x["l"] for x in prev)
            fvg = b["h"] < a["l"]
            if not (bos and fvg):
                continue
            lo, hi = b["h"], a["l"]

        after = bars[i+1:-1]

        if side == "BUY":
            if any(x["l"] <= lo for x in after):
                continue
            if last["l"] <= hi and last["l"] >= lo:
                if last["c"] > hi and last["c"] > last["o"]:
                    return True

        else:
            if any(x["h"] >= hi for x in after):
                continue
            if last["h"] >= lo and last["h"] <= hi:
                if last["c"] < lo and last["c"] < last["o"]:
                    return True

    return False

def main():
    if NOW.weekday() >= 5:
        print("Weekend: no signal")
        return

    if not 7 <= NOW.hour < 20:
        print("Outside trading hours")
        return

    h4 = candles("4h", 240)
    h1 = candles("1h", 60)
    m15 = candles("15min", 15)
    m5 = candles("5min", 5)

    side = trend(h4)

    if not side or side != trend(h1):
        print("H4/H1 trend mismatch")
        return

    swept = sweep(m15, side)

    if not swept:
        print("No liquidity sweep")
        return

    if not setup(m5, side, swept):
        print("No BOS + FVG retest")
        return

    entry = round(m5[-1]["c"], 2)
    volatility = atr(m15)

    if side == "BUY":
        sl = round(swept["l"] - volatility * 0.2, 2)
    else:
        sl = round(swept["h"] + volatility * 0.2, 2)

    distance = abs(entry - sl)

    if distance < volatility * 0.5 or distance > volatility * 3:
        print("Stop distance rejected")
        return

    if side == "BUY" and sl >= entry:
        return

    if side == "SELL" and sl <= entry:
        return

    if side == "BUY":
        tp = round(entry + distance * RR, 2)
    else:
        tp = round(entry - distance * RR, 2)

    risk_money = BALANCE * RISK
    lot = math.floor(
        risk_money / (distance * CONTRACT) * 100
    ) / 100

    if lot < 0.01:
        print("Minimum lot exceeds risk")
        return

    actual_risk = lot * distance * CONTRACT
    profit = actual_risk * RR

    signal_id = m5[-1]["t"].strftime("%Y%m%d%H%M") + side
    emoji = "🟢" if side == "BUY" else "🔴"

    message = (
        "🏆 GOLD XAU PRO V2\n"
        f"{emoji} XAUUSD {side}\n\n"
        f"ENTRY: {entry:.2f}\n"
        f"STOP LOSS: {sl:.2f}\n"
        f"TAKE PROFIT: {tp:.2f}\n"
        f"LOT: {lot:.2f}\n\n"
        f"Risk: ${actual_risk:.2f}\n"
        f"Target: ${profit:.2f}\n"
        "R:R 1:3\n\n"
        "H4/H1 Trend\n"
        "M15 Liquidity Sweep\n"
        "M5 BOS + FVG Retest\n\n"
        f"ID: {signal_id}\n"
        "DEMO SIGNAL — Twelve Data\n"
        "Check Vantage price and spread"
    )

    send(message)
    print("Signal sent:", signal_id)

if __name__ == "__main__":
    main()
