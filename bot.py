
import os
import json
import math
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone

# GOLD XAU PRO V4
BALANCE = 2000
RISK = 0.03
CONTRACT = 100
RR = [0.25, 0.5, 1, 1.5, 1.75]
API_LIMIT = 800

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ["TWELVE_DATA_API_KEY"]

NOW = datetime.now(timezone.utc)
STATE = Path("signal_state.json")

try:
    state = json.loads(STATE.read_text())
    if not isinstance(state, dict):
        state = {"signals": state}
except (OSError, ValueError):
    state = {}

state.setdefault("cache", {})
state.setdefault("signals", [])

day = NOW.strftime("%Y-%m-%d")
if state.get("day") != day:
    state["day"] = day
    state["requests"] = 0

def save():
    STATE.write_text(json.dumps(state))

def send(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = json.dumps({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        result = json.load(r)
    if not result.get("ok"):
        raise RuntimeError("Telegram error")

def candles(interval, minutes):
    seconds = minutes * 60
    bucket = int(NOW.timestamp()) // seconds
    cached = state["cache"].get(interval, {})

    if cached.get("bucket") == bucket:
        rows = cached["rows"]
    else:
        if state.get("requests", 0) >= API_LIMIT:
            raise RuntimeError("Daily API limit reached")

        params = urllib.parse.urlencode({
            "symbol": "XAU/USD",
            "interval": interval,
            "outputsize": 300,
            "timezone": "UTC",
            "apikey": API_KEY
        })

        state["requests"] = state.get("requests", 0) + 1
        save()

        url = "https://api.twelvedata.com/time_series?" + params
        with urllib.request.urlopen(url, timeout=30) as r:
            data = json.load(r)

        if "values" not in data:
            raise RuntimeError("Market data unavailable")

        rows = []
        for v in reversed(data["values"]):
            dt = datetime.fromisoformat(v["datetime"])
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            ts = dt.timestamp()
            if NOW.timestamp() - ts >= seconds:
                rows.append({
                    "t": ts,
                    "o": float(v["open"]),
                    "h": float(v["high"]),
                    "l": float(v["low"]),
                    "c": float(v["close"])
                })

        if len(rows) < 220:
            raise RuntimeError("Insufficient candles")

        state["cache"][interval] = {
            "bucket": bucket,
            "rows": rows
        }
        save()

    age = NOW.timestamp() - rows[-1]["t"]
    if age < seconds or age > seconds * 2 + 180:
        raise RuntimeError("Stale market data")

    return rows

def ema(values, period):
    result = sum(values[:period]) / period
    k = 2 / (period + 1)
    for value in values[period:]:
        result = value * k + result * (1 - k)
    return result

def rsi(rows, period=14):
    c = [x["c"] for x in rows]
    changes = [b-a for a, b in zip(c, c[1:])]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    g = sum(gains[:period]) / period
    l = sum(losses[:period]) / period

    for a, b in zip(gains[period:], losses[period:]):
        g = (g * (period-1) + a) / period
        l = (l * (period-1) + b) / period

    if l == 0:
        return 100 if g else 50
    return 100 - 100 / (1 + g/l)

def atr(rows, period=14):
    tr = []
    for a, b in zip(rows, rows[1:]):
        tr.append(max(
            b["h"] - b["l"],
            abs(b["h"] - a["c"]),
            abs(b["l"] - a["c"])
        ))
    return sum(tr[-period:]) / period

def stochastic(rows):
    raw = []
    for i in range(13, len(rows)):
        window = rows[i-13:i+1]
        hi = max(x["h"] for x in window)
        lo = min(x["l"] for x in window)
        raw.append(
            100 * (rows[i]["c"]-lo)/(hi-lo)
            if hi > lo else 50
        )

    k = [
        sum(raw[i-2:i+1])/3
        for i in range(2, len(raw))
    ]
    d = sum(k[-3:])/3
    return k[-1], d

def trend(rows):
    c = [x["c"] for x in rows]
    e20 = ema(c, 20)
    e50 = ema(c, 50)

    if c[-1] > e20 > e50:
        return "BUY"
    if c[-1] < e20 < e50:
        return "SELL"
    return None

def sweep(rows, side):
    for i in range(len(rows)-1, len(rows)-5, -1):
        previous = rows[i-10:i]
        bar = rows[i]
        low = min(x["l"] for x in previous)
        high = max(x["h"] for x in previous)

        if side == "BUY":
            if bar["l"] < low < bar["c"]:
                return bar
        else:
            if bar["h"] > high > bar["c"]:
                return bar
    return None

def pivots(rows):
    highs, lows = [], []

    for i in range(2, len(rows)-2):
        others = rows[i-2:i] + rows[i+1:i+3]

        if all(rows[i]["h"] > x["h"] for x in others):
            highs.append(rows[i]["h"])

        if all(rows[i]["l"] < x["l"] for x in others):
            lows.append(rows[i]["l"])

    return highs, lows

def choch(rows, side):
    for i in range(len(rows)-8, len(rows)):
        highs, lows = pivots(rows[i-40:i])

        if len(highs) < 2 or len(lows) < 2:
            continue

        a, b = rows[i-1], rows[i]

        if side == "BUY":
            if (highs[-1] < highs[-2]
                and lows[-1] < lows[-2]
                and a["c"] <= highs[-1] < b["c"]):
                return True
        else:
            if (highs[-1] > highs[-2]
                and lows[-1] > lows[-2]
                and a["c"] >= lows[-1] > b["c"]):
                return True

    return False

def retest(rows, i, lo, hi, side):
    last = rows[-1]

    if lo >= hi:
        return False

    touched = last["l"] <= hi and last["h"] >= lo
    if not touched:
        return False

    middle = rows[i+1:-1]

    if side == "BUY":
        return (
            last["c"] > hi
            and last["c"] > last["o"]
            and all(x["l"] > lo for x in middle)
        )

    return (
        last["c"] < lo
        and last["c"] < last["o"]
        and all(x["h"] < hi for x in middle)
    )

def setup(rows, side, swept):
    for i in range(len(rows)-2, len(rows)-10, -1):
        b = rows[i]

        if b["t"] < swept["t"] + 900:
            continue

        previous = rows[i-6:i]
        fvg = False
        ob = False

        if side == "BUY":
            if b["c"] <= max(x["h"] for x in previous):
                continue

            lo = rows[i-2]["h"]
            hi = b["l"]

            fvg = retest(rows, i, lo, hi, side)

            for x in reversed(previous):
                if x["c"] < x["o"]:
                    ob = retest(
                        rows, i, x["l"], x["h"], side
                    )
                    break

        else:
            if b["c"] >= min(x["l"] for x in previous):
                continue

            lo = b["h"]
            hi = rows[i-2]["l"]

            fvg = retest(rows, i, lo, hi, side)

            for x in reversed(previous):
                if x["c"] > x["o"]:
                    ob = retest(
                        rows, i, x["l"], x["h"], side
                    )
                    break

        if fvg or ob:
            return fvg, ob

    return None

def main():
    from datetime import timedelta

    broker = NOW + timedelta(hours=2)
    minutes = broker.hour * 60 + broker.minute

    close = 1437 if broker.weekday() == 4 else 1438

    if broker.weekday() >= 5 or not 61 <= minutes < close:
        print("Market closed: no signal")
        return

    m5 = candles("5min", 5)
    m15 = candles("15min", 15)
    h1 = candles("1h", 60)
    h4 = candles("4h", 240)

    print("Market data OK")
    print("API requests:", state["requests"])

    side = trend(h4)

    if not side or trend(h1) != side:
        print("Trend mismatch")
        return

    entry = round(m5[-1]["c"], 2)
    e200 = ema([x["c"] for x in m5], 200)

    r1 = rsi(h1)
    r15 = rsi(m15)
    r5 = rsi(m5)

    k5, d5 = stochastic(m5)
    k15, d15 = stochastic(m15)

    if side == "BUY":
        if not (
            entry > e200
            and r1 > 50
            and 50 <= r15 <= 70
            and 50 <= r5 <= 75
        ):
            print("BUY filters not confirmed")
            return

        stoch = k5 > d5 and k15 > d15

    else:
        if not (
            entry < e200
            and r1 < 50
            and 30 <= r15 <= 50
            and 25 <= r5 <= 50
        ):
            print("SELL filters not confirmed")
            return

        stoch = k5 < d5 and k15 < d15

    swept = sweep(m15, side)

    if not swept:
        print("No liquidity sweep")
        return

    result = setup(m5, side, swept)

    if not result:
        print("No BOS retest")
        return

    fvg, ob = result
    ch = choch(m15, side) or choch(m5, side)

    score = 6 + int(stoch) + int(ch) + int(fvg) + int(ob)

    if score < 9:
        print("Low setup score:", score)
        return

    a = atr(m5)

    if side == "BUY":
        sl = round(swept["l"] - 0.2*a, 2)
        distance = entry - sl
        direction = 1
    else:
        sl = round(swept["h"] + 0.2*a, 2)
        distance = sl - entry
        direction = -1

    if distance <= 0 or not 0.5*a <= distance <= 3*a:
        print("Invalid stop distance")
        return

    units = math.floor(
        BALANCE * RISK / (distance * CONTRACT) * 100
    )

    part_units = units // 5

    if part_units < 1:
        print("Stop too wide for five positions")
        return

    part = part_units / 100
    lot = part * 5
    risk = lot * distance * CONTRACT

    targets = [
        round(entry + direction * distance * r, 2)
        for r in RR
    ]

    signal_id = (
        datetime.fromtimestamp(
            swept["t"], timezone.utc
        ).strftime("%Y%m%d%H%M") + side
    )

    if signal_id in state["signals"]:
        print("Duplicate signal")
        return

    icon = "🟢" if side == "BUY" else "🔴"

    lines = [
        "🏆 GOLD XAU PRO V4",
        "⚡ AGGRESSIVE INTRADAY",
        "",
        f"{icon} {side} XAUUSD",
        f"🚀 ENTRY: {entry:.2f}",
        f"SL: {sl:.2f}",
        ""
    ]

    for i, tp in enumerate(targets, 1):
        lines.append(
            f"TP{i}: {tp:.2f} | {part:.2f} lot"
        )

    profit = sum(
        abs(tp-entry)*part*CONTRACT
        for tp in targets
    )

    lines += [
        "",
        f"TOTAL LOT: {lot:.2f}",
        f"RISK: ${risk:.2f}",
        f"ALL TP TARGET: ${profit:.2f}",
        "Weighted RR: 1:1",
        "",
        f"H4/H1 TREND: {side}",
        f"EMA 200: {e200:.2f}",
        f"RSI H1: {r1:.1f}",
        f"RSI M15: {r15:.1f}",
        f"RSI M5: {r5:.1f}",
        f"STOCH M5: {k5:.1f}/{d5:.1f}",
        f"STOCH M15: {k15:.1f}/{d15:.1f}",
        f"STOCH CONFIRMED: {stoch}",
        "LIQUIDITY SWEEP: YES",
        "BOS: YES",
        f"CHOCH: {ch}",
        f"FVG: {fvg}",
        f"ORDER BLOCK: {ob}",
        f"SETUP SCORE: {score}/10",
        "",
        "🛡 MOVE SL TO BE AFTER TP1",
        f"ID: {signal_id}",
        "DEMO SIGNAL - Twelve Data",
        "Check Vantage price and spread"
    ]

    send("\n".join(lines))

    state["signals"].append(signal_id)
    state["signals"] = state["signals"][-500:]
    save()

    print("Signal sent:", signal_id)

if __name__ == "__main__":
    try:
        main()
    finally:
        save()
