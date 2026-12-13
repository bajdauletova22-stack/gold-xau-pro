
import os
import json
import math
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ["TWELVE_DATA_API_KEY"]

BALANCE = 2000
RISK = 0.03
CONTRACT = 100
NOW = datetime.now(timezone.utc)
STATE = Path("signal_state.json")


def send(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    req = urllib.request.Request(
        url,
        data=json.dumps({
            "chat_id": CHAT_ID,
            "text": text
        }).encode(),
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
        t = datetime.fromisoformat(v["datetime"])
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)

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


def rsi(bars, period=14):
    c = [b["c"] for b in bars]
    changes = [b-a for a, b in zip(c, c[1:])]

    gain = sum(max(x, 0) for x in changes[:period]) / period
    loss = sum(max(-x, 0) for x in changes[:period]) / period

    for x in changes[period:]:
        gain = (gain * (period-1) + max(x, 0)) / period
        loss = (loss * (period-1) + max(-x, 0)) / period

    if gain == 0 and loss == 0:
        return 50

    if loss == 0:
        return 100

    return 100 - 100 / (1 + gain / loss)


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
        else:
            if b["h"] > high and b["c"] < high:
                return b

    return None


def pivots(bars):
    highs = []
    lows = []

    for i in range(2, len(bars)-2):
        b = bars[i]
        neighbors = bars[i-2:i] + bars[i+1:i+3]

        if all(b["h"] > x["h"] for x in neighbors):
            highs.append(b["h"])

        if all(b["l"] < x["l"] for x in neighbors):
            lows.append(b["l"])

    return highs, lows


def choch(bars, side):
    for i in range(len(bars)-8, len(bars)):
        highs, lows = pivots(bars[max(0, i-40):i])

        if len(highs) < 2 or len(lows) < 2:
            continue

        b = bars[i]
        p = bars[i-1]

        if side == "BUY":
            bearish = highs[-1] < highs[-2] and lows[-1] < lows[-2]

            if bearish and p["c"] <= highs[-1] < b["c"]:
                return True

        else:
            bullish = highs[-1] > highs[-2] and lows[-1] > lows[-2]

            if bullish and p["c"] >= lows[-1] > b["c"]:
                return True

    return False


def retest(bars, i, side, lo, hi):
    last = bars[-1]
    after = bars[i+1:-1]

    if side == "BUY":
        if any(x["l"] <= lo for x in after):
            return False

        return (
            lo <= last["l"] <= hi
            and last["c"] > hi
            and last["c"] > last["o"]
        )

    if any(x["h"] >= hi for x in after):
        return False

    return (
        lo <= last["h"] <= hi
        and last["c"] < lo
        and last["c"] < last["o"]
    )


def setup(bars, side, swept):
    for i in range(len(bars)-2, len(bars)-10, -1):
        b = bars[i]

        if b["t"].timestamp() < swept["t"].timestamp() + 900:
            continue

        prev = bars[i-6:i]
        a = bars[i-2]

        if side == "BUY":
            bos = b["c"] > max(x["h"] for x in prev)
            fvg = b["l"] > a["h"]
            lo, hi = a["h"], b["l"]
        else:
            bos = b["c"] < min(x["l"] for x in prev)
            fvg = b["h"] < a["l"]
            lo, hi = b["h"], a["l"]

        if not bos:
            continue

        fvg_ok = fvg and retest(bars, i, side, lo, hi)
        ob_ok = False

        for ob in reversed(prev):
            opposite = (
                ob["c"] < ob["o"] if side == "BUY"
                else ob["c"] > ob["o"]
            )

            if opposite:
                ob_ok = retest(
                    bars, i, side, ob["l"], ob["h"]
                )
                break

        if fvg_ok or ob_ok:
            return {
                "fvg": fvg_ok,
                "ob": ob_ok,
                "time": b["t"]
            }

    return None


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

    s = setup(m5, side, swept)

    if not s:
        print("No BOS + FVG/OB retest")
        return

    r15 = rsi(m15)
    r5 = rsi(m5)

    if side == "BUY":
        rsi_ok = 50 <= r15 <= 70 and 50 <= r5 <= 75
    else:
        rsi_ok = 30 <= r15 <= 50 and 25 <= r5 <= 50

    if not rsi_ok:
        print("RSI filter rejected")
        return

    ch = choch(m15, side) or choch(m5, side)

    score = 4 + int(ch) + int(s["fvg"]) + int(s["ob"])

    if score < 6:
        print("Setup score too low")
        return

    entry = round(m5[-1]["c"], 2)
    volatility = atr(m15)

    if volatility <= 0:
        return

    if side == "BUY":
        sl = round(swept["l"] - volatility * 0.2, 2)
        direction = 1
    else:
        sl = round(swept["h"] + volatility * 0.2, 2)
        direction = -1

    distance = abs(entry - sl)

    if direction * (entry - sl) <= 0:
        return

    if not volatility * 0.5 <= distance <= volatility * 3:
        print("Stop distance rejected")
        return

    units = math.floor(
        BALANCE * RISK / (distance * CONTRACT) * 100
    )

    # Five equal positions, minimum 0.01 lot each.
    units_per_tp = units // 5

    if units_per_tp < 1:
        print("Not enough volume for five targets")
        return

    part = units_per_tp / 100
    lot = part * 5

    actual_risk = lot * distance * CONTRACT

    signal_id = (
        swept["t"].strftime("%Y%m%d%H%M") + side
    )

    seen = []

    if STATE.exists():
        seen = json.loads(STATE.read_text())

    if signal_id in seen:
        print("Duplicate signal blocked")
        return

    targets = [
        round(entry + direction * distance * n, 2)
        for n in range(1, 6)
    ]

    emoji = "🟢" if side == "BUY" else "🔴"

    lines = [
        "🏆 GOLD XAU PRO V3",
        f"{emoji} XAUUSD {side}",
        "",
        f"ENTRY: {entry:.2f}",
        f"STOP LOSS: {sl:.2f}",
        ""
    ]

    for n, tp in enumerate(targets, 1):
        lines.append(
            f"TP{n}: {tp:.2f} | {part:.2f} lot"
        )

    lines += [
        "",
        f"TOTAL LOT: {lot:.2f}",
        f"RISK: ${actual_risk:.2f}",
        f"ALL TP TARGET: ${actual_risk*3:.2f}",
        "Weighted RR: 1:3",
        "",
        f"RSI M15: {r15:.1f}",
        f"RSI M5: {r5:.1f}",
        f"CHOCH: {'YES' if ch else 'NO'}",
        f"FVG: {'YES' if s['fvg'] else 'NO'}",
        f"ORDER BLOCK: {'YES' if s['ob'] else 'NO'}",
        f"SETUP SCORE: {score}/7",
        "H4/H1 Trend + Sweep + BOS",
        "",
        "After TP1: consider breakeven",
        f"ID: {signal_id}",
        "DEMO SIGNAL - Twelve Data",
        "Check Vantage price and spread"
    ]

    send("\n".join(lines))

    seen.append(signal_id)
    STATE.write_text(json.dumps(seen[-500:]))

    print("Signal sent:", signal_id)


if __name__ == "__main__":
    main()
