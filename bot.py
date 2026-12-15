import os
import json
import math
import urllib.request
import urllib.parse

from itertools import combinations
from pathlib import Path
from datetime import datetime, timezone, timedelta

# ==========================================
# GOLD XAU PRO V11.1
# TREND RE-ENTRY PRO
# ==========================================

VERSION = "GOLD XAU PRO V11.1 TREND RE-ENTRY PRO"

BALANCE = 2000
CONTRACT = 100
LOT = 0.03

MAX_RISK = 375
COUNTER_MAX_RISK = 60

MIN_TARGET_PROFIT = 500
MAX_TARGET_PROFIT = 700
TARGET_PROFIT = 600

MIN_SCORE = 7
MIN_RR = 1.5
MAX_TARGETS = 5

API_LIMIT = 800
MAX_AGE = 300

SL_BUFFER_ATR = 0.50
TP_BUFFER_ATR = 0.15
TP_GAP_ATR = 0.30

SWEEP_MEMORY = 180
CHOCH_MEMORY = 120
RETEST_LOOKBACK = 24

ENABLE_LIQUIDITY_SWEEP = True
ENABLE_TREND_CONTINUATION = True
ENABLE_MOMENTUM_BREAKOUT = True
ENABLE_LIQUIDITY_REVERSAL = True
ENABLE_BREAKEVEN = True
ENABLE_TREND_PULLBACK = True
ENABLE_LEVEL_RECLAIM = True
ENABLE_EARLY_MOMENTUM = True
ENABLE_COUNTER_TREND_MOMENTUM = True
ENABLE_TREND_REENTRY = True

NOW = datetime.now(timezone.utc)
TS = NOW.timestamp()

STATE = Path("signal_state.json")
report = []

try:
    state = json.loads(STATE.read_text())
except (OSError, ValueError):
    state = {}

if not isinstance(state, dict):
    state = {}

for key, value in [
    ("cache", {}),
    ("signals", []),
    ("active", []),
    ("history", []),
    ("stats", {}),
    ("sweep_memory", {}),
    ("choch_memory", {}),
    ("impulse_memory", {})
]:
    state.setdefault(key, value)

for key in [
    "signals", "closed", "tp_hits",
    "sl_hits", "be_hits", "uncertain",
    "profit", "loss"
]:
    state["stats"].setdefault(key, 0)

if state.get("day") != NOW.strftime("%Y-%m-%d"):
    state["day"] = NOW.strftime("%Y-%m-%d")
    state["requests"] = 0


def save():
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


def log(message):
    print(message)
    report.append(str(message))


def mark(value):
    return "YES" if value else "NO"


def send(message):
    url = (
        "https://api.telegram.org/bot"
        + os.environ["TELEGRAM_BOT_TOKEN"]
        + "/sendMessage"
    )

    request = urllib.request.Request(
        url,
        data=json.dumps({
            "chat_id": os.environ["TELEGRAM_CHAT_ID"],
            "text": message[:4096]
        }).encode(),
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(
        request, timeout=30
    ) as response:
        result = json.load(response)

    if not result.get("ok"):
        raise RuntimeError("Telegram error")


# ==========================================
# MARKET DATA
# ==========================================

def candles(interval, minutes):
    sec = minutes * 60
    bucket = int(TS) // sec

    cached = state["cache"].get(interval, {})

    if cached.get("bucket") == bucket:
        rows = cached["rows"]

    else:
        if state.get("requests", 0) >= API_LIMIT:
            raise RuntimeError("API limit")

        state["requests"] = (
            state.get("requests", 0) + 1
        )

        save()

        params = urllib.parse.urlencode({
            "symbol": "XAU/USD",
            "interval": interval,
            "outputsize": 300,
            "timezone": "UTC",
            "apikey": os.environ["TWELVE_DATA_API_KEY"]
        })

        url = (
            "https://api.twelvedata.com/time_series?"
            + params
        )

        with urllib.request.urlopen(
            url, timeout=30
        ) as response:
            data = json.load(response)

        if "values" not in data:
            raise RuntimeError(
                "Market data unavailable " + interval
            )

        rows = []

        for v in data["values"]:
            dt = datetime.fromisoformat(v["datetime"])

            if not dt.tzinfo:
                dt = dt.replace(tzinfo=timezone.utc)

            t = dt.timestamp()

            if t + sec <= TS:
                row = {
                    "t": t,
                    "o": float(v["open"]),
                    "h": float(v["high"]),
                    "l": float(v["low"]),
                    "c": float(v["close"])
                }

                if all(
                    math.isfinite(row[k])
                    for k in ("o", "h", "l", "c")
                ):
                    rows.append(row)

        rows = sorted(
            {x["t"]: x for x in rows}.values(),
            key=lambda x: x["t"]
        )

        state["cache"][interval] = {
            "bucket": bucket,
            "rows": rows
        }

        save()

    if len(rows) < 220:
        raise RuntimeError(
            "Insufficient candles " + interval
        )

    if not sec <= TS - rows[-1]["t"] <= 2 * sec + 180:
        raise RuntimeError(
            "Stale market data " + interval
        )

    return rows


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):
    result = sum(values[:period]) / period
    k = 2 / (period + 1)

    for value in values[period:]:
        result += (value - result) * k

    return result


def rsi(rows, period=14):
    changes = [
        b["c"] - a["c"]
        for a, b in zip(rows, rows[1:])
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    g = sum(gains[:period]) / period
    l = sum(losses[:period]) / period

    for a, b in zip(
        gains[period:], losses[period:]
    ):
        g = (g * (period - 1) + a) / period
        l = (l * (period - 1) + b) / period

    if not l:
        return 100 if g else 50

    return 100 - 100 / (1 + g / l)


def atr(rows, period=14):
    tr = [
        max(
            b["h"] - b["l"],
            abs(b["h"] - a["c"]),
            abs(b["l"] - a["c"])
        )
        for a, b in zip(rows, rows[1:])
    ]

    return sum(tr[-period:]) / period


def stochastic(rows):
    raw = []

    for i in range(13, len(rows)):
        w = rows[i - 13:i + 1]

        hi = max(x["h"] for x in w)
        lo = min(x["l"] for x in w)

        raw.append(
            100 * (rows[i]["c"] - lo) / (hi - lo)
            if hi > lo else 50
        )

    k = [
        sum(raw[i - 2:i + 1]) / 3
        for i in range(2, len(raw))
    ]

    return k[-1], sum(k[-3:]) / 3


def trend(rows):
    c = [x["c"] for x in rows]

    fast = ema(c, 20)
    slow = ema(c, 50)

    if fast > slow:
        return "BUY"

    if fast < slow:
        return "SELL"

    return None


# ==========================================
# MARKET STRUCTURE
# ==========================================

def swings(rows, depth=2):
    highs = []
    lows = []

    for i in range(depth, len(rows) - depth):
        others = (
            rows[i - depth:i]
            + rows[i + 1:i + depth + 1]
        )

        if all(
            rows[i]["h"] > x["h"]
            for x in others
        ):
            highs.append({
                "price": rows[i]["h"],
                "index": i,
                "time": rows[i]["t"]
            })

        if all(
            rows[i]["l"] < x["l"]
            for x in others
        ):
            lows.append({
                "price": rows[i]["l"],
                "index": i,
                "time": rows[i]["t"]
            })

    return highs, lows


def bos(rows, i, side):
    h, l = swings(rows[max(0, i - 60):i])

    a = rows[i - 1]["c"]
    b = rows[i]["c"]

    if side == "BUY":
        return bool(
            h and a <= h[-1]["price"] < b
        )

    return bool(
        l and a >= l[-1]["price"] > b
    )


def choch(rows, side, minutes):
    buy = side == "BUY"
    key = f"{side}_{minutes}"

    memory = state["choch_memory"]

    for i in range(
        len(rows) - 1,
        max(10, len(rows) - 26),
        -1
    ):
        h, l = swings(
            rows[max(0, i - 60):i]
        )

        if len(h) < 2 or len(l) < 2:
            continue

        h1, h2 = h[-2]["price"], h[-1]["price"]
        l1, l2 = l[-2]["price"], l[-1]["price"]

        a = rows[i - 1]["c"]
        b = rows[i]["c"]

        valid = (
            h2 < h1 and l2 < l1 and a <= h2 < b
            if buy else
            h2 > h1 and l2 > l1 and a >= l2 > b
        )

        if valid:
            event = {
                "time": rows[i]["t"] + minutes * 60,
                "level": h2 if buy else l2,
                "invalidation": l2 if buy else h2
            }

            if event["time"] > memory.get(
                key, {}
            ).get("time", 0):
                memory[key] = event

            break

    event = memory.get(key)

    if not event:
        return None

    invalid = any(
        (
            b["c"] < event["invalidation"]
            if buy else
            b["c"] > event["invalidation"]
        )
        for b in rows
        if b["t"] >= event["time"]
    )

    age = TS - event["time"]

    if invalid or not 0 <= age <= CHOCH_MEMORY * 60:
        memory.pop(key, None)
        return None

    return event


# ==========================================
# LIQUIDITY
# ==========================================

def liquidity_levels(rows, side, label, minutes):
    h, l = swings(rows)

    buy = side == "BUY"
    source = l if buy else h

    levels = []

    for p in source[-12:]:
        levels.append({
            "price": p["price"],
            "label": label,
            "available": (
                rows[p["index"] + 2]["t"]
                + minutes * 60
            )
        })

    tolerance = max(0.10, atr(rows) * 0.15)

    for a, b in zip(source, source[1:]):
        if abs(a["price"] - b["price"]) <= tolerance:
            levels.append({
                "price": (
                    min(a["price"], b["price"])
                    if buy else
                    max(a["price"], b["price"])
                ),
                "label": (
                    "EQL " if buy else "EQH "
                ) + label,
                "available": (
                    rows[b["index"] + 2]["t"]
                    + minutes * 60
                )
            })

    return levels


def session_levels(rows, timestamp, side):
    buy = side == "BUY"

    day = datetime.fromtimestamp(
        timestamp, timezone.utc
    ).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    ).timestamp()

    levels = []

    for label, start, end in [
        ("PREVIOUS DAY", -24, 0),
        ("ASIA", 0, 8),
        ("LONDON", 8, 13),
        ("NEW YORK", 13, 21)
    ]:
        start = day + start * 3600
        end = day + end * 3600

        if end > timestamp:
            continue

        bars = [
            x for x in rows
            if start <= x["t"] < end
        ]

        required = (
            80 if label == "PREVIOUS DAY"
            else (end - start) / 900
        )

        if len(bars) < required:
            continue

        levels.append({
            "price": (
                min(x["l"] for x in bars)
                if buy else
                max(x["h"] for x in bars)
            ),
            "label": label,
            "available": end
        })

    return levels


def sweep(rows, side, h1, h4):
    buy = side == "BUY"
    memory = state["sweep_memory"]

    for i in range(
        len(rows) - 1,
        len(rows) - 14,
        -1
    ):
        b = rows[i]
        previous = rows[:i]

        levels = liquidity_levels(
            previous[-80:], side, "M15", 15
        )

        for source, minutes, label in [
            (h1, 60, "H1"),
            (h4, 240, "H4")
        ]:
            closed = [
                x for x in source
                if x["t"] + minutes * 60 <= b["t"]
            ]

            if len(closed) >= 20:
                levels.extend(
                    liquidity_levels(
                        closed[-80:],
                        side,
                        label,
                        minutes
                    )
                )

        levels.extend(
            session_levels(previous, b["t"], side)
        )

        matches = []

        for level in levels:
            p = level["price"]

            if level["available"] > b["t"]:
                continue

            valid = (
                b["l"] < p < b["c"]
                if buy else
                b["h"] > p > b["c"]
            )

            if not valid:
                continue

            used = any(
                (
                    x["l"] < p
                    if buy else x["h"] > p
                )
                for x in previous
                if x["t"] >= level["available"]
            )

            if not used:
                matches.append(level)

        if matches:
            best = min(
                matches,
                key=lambda x: abs(
                    x["price"] - b["c"]
                )
            )

            event = dict(
                b,
                level=best["price"],
                source=best["label"],
                liquidity="SSL" if buy else "BSL"
            )

            if event["t"] > memory.get(
                side, {}
            ).get("t", 0):
                memory[side] = event

            break

    event = memory.get(side)

    if not event:
        return None

    age = TS - event["t"] - 900

    invalid = any(
        (
            x["c"] < event["l"]
            if buy else x["c"] > event["h"]
        )
        for x in rows
        if x["t"] > event["t"]
    )

    if invalid or not 0 <= age <= SWEEP_MEMORY * 60:
        memory.pop(side, None)
        return None

    log(
        f"{event['liquidity']} "
        f"{event['source']} "
        f"Level: {event['level']:.2f}"
    )

    return event


# ==========================================
# FVG / ORDER BLOCK / RETEST
# ==========================================

def retest(rows, i, lo, hi, side):
    b = rows[-1]
    middle = rows[i + 1:-1]

    if lo >= hi:
        return False

    if b["l"] > hi or b["h"] < lo:
        return False

    if side == "BUY":
        return (
            b["c"] > hi
            and b["c"] > b["o"]
            and all(x["l"] > lo for x in middle)
        )

    return (
        b["c"] < lo
        and b["c"] < b["o"]
        and all(x["h"] < hi for x in middle)
    )


def setup(rows, side, swept=None, change=None):
    buy = side == "BUY"

    for i in range(
        len(rows) - 2,
        max(10, len(rows) - RETEST_LOOKBACK - 1) - 1,
        -1
    ):
        b = rows[i]

        if swept and b["t"] < swept["t"] + 900:
            continue

        if change and b["t"] + 300 < change["time"]:
            continue

        if not bos(rows, i, side):
            continue

        lo, hi = (
            (rows[i - 2]["h"], b["l"])
            if buy else
            (b["h"], rows[i - 2]["l"])
        )

        fvg = retest(rows, i, lo, hi, side)
        ob = False

        for x in reversed(rows[i - 8:i]):
            opposite = (
                x["c"] < x["o"]
                if buy else x["c"] > x["o"]
            )

            if opposite:
                ob = retest(
                    rows, i, x["l"], x["h"], side
                )
                break

        if fvg or ob:
            return {
                "i": i,
                "fvg": fvg,
                "ob": ob
            }

    log(f"{side}: BOS/RETEST not confirmed")
    return None


# ==========================================
# MOMENTUM
# ==========================================

def impulse_at(rows, i, side):
    b = rows[i]
    a = atr(rows[:i])

    buy = side == "BUY"
    direction = 1 if buy else -1

    body = abs(b["c"] - b["o"])
    rng = b["h"] - b["l"]

    h, l = swings(rows[max(0, i - 60):i])
    levels = h if buy else l

    if a <= 0 or not levels:
        return None

    level = levels[-1]["price"]
    distance = (b["c"] - level) * direction

    checks = {
        "BOS": bos(rows, i, side),
        "Direction": (
            (b["c"] - b["o"]) * direction > 0
        ),
        "ATR": 1 <= body / a <= 2.5,
        "Body ratio": (
            rng > 0 and body / rng >= 0.70
        ),
        "Distance": 0 < distance <= 1.5 * a
    }

    if i == len(rows) - 1:
        for key, value in checks.items():
            log(f"Momentum {key}: {mark(value)}")

    if not all(checks.values()):
        return None

    return {
        "i": i,
        "t": b["t"],
        "level": level,
        "atr": a,
        "high": b["h"],
        "low": b["l"],
        "close": b["c"]
    }


def momentum(rows, side, filters_ok, change=None):
    log(f"Momentum filters: {mark(filters_ok)}")

    buy = side == "BUY"
    direction = 1 if buy else -1

    last = len(rows) - 1
    event = None

    for i in range(last, last - 4, -1):
        age = TS - rows[i]["t"] - 300

        if not 0 <= age <= 900:
            continue

        event = impulse_at(rows, i, side)

        if event:
            break

    if not event:
        log("Impulse memory: NO")
        return None

    i = event["i"]
    level = event["level"]
    a = event["atr"]
    b = rows[-1]

    log("Impulse memory: YES")

    if not filters_ok:
        return None

    if change and event["t"] + 300 < change["time"]:
        return None

    if any(
        (x["c"] - level) * direction <= 0
        or (
            x["l"] <= event["low"]
            if buy else
            x["h"] >= event["high"]
        )
        for x in rows[i + 1:]
    ):
        log("Impulse invalidated")
        return None

    if not 0 < (b["c"] - level) * direction <= 1.5 * a:
        return None

    if (b["c"] - event["close"]) * direction > a:
        return None

    if i != last:
        reaction = (
            (b["c"] - b["o"]) * direction > 0
        )

        touched = (
            b["l"] <= level + 0.25 * a
            if buy else
            b["h"] >= level - 0.25 * a
        )

        continued = (
            (b["c"] - event["close"]) * direction > 0
        )

        if not reaction or not (touched or continued):
            return None

    original = rows[i]

    return {
        "i": i,
        "fvg": (
            original["l"] > rows[i - 2]["h"]
            if buy else
            original["h"] < rows[i - 2]["l"]
        ),
        "ob": False
    }


# ==========================================
# TREND PULLBACK / LEVEL RECLAIM
# ==========================================

def trend_pullback(rows, side, change, st, r5o):
    buy = side == "BUY"
    direction = 1 if buy else -1

    b = rows[-1]
    a = atr(rows[:-1])

    fresh = bool(
        change
        and 0 <= TS - change["time"] <= 3600
    )

    log(
        f"Pullback CHOCH: {mark(fresh)} "
        f"Stoch: {mark(st)} "
        f"RSI: {mark(r5o)}"
    )

    if not fresh or not st or not r5o or a <= 0:
        return None

    level = change["level"]
    tol = a * 0.25

    prior = [
        x for x in rows[-13:-1]
        if x["t"] >= change["time"]
    ]

    departed = any(
        (x["c"] - level) * direction > tol
        for x in prior
    )

    touch = (
        b["l"] <= level + tol
        and b["h"] >= level - tol
    )

    reaction = (
        (b["c"] - level) * direction > 0
        and (b["c"] - b["o"]) * direction > 0
    )

    distance = abs(b["c"] - level) <= a

    violations = [
        j for j, x in enumerate(prior)
        if (x["c"] - level) * direction < -tol
    ]

    checks = {
        "Departure": departed,
        "Retest": touch,
        "Reaction": reaction,
        "Distance": distance,
        "Intact": not violations
    }

    for key, value in checks.items():
        log(f"Pullback {key}: {mark(value)}")

    if all(checks.values()):
        return {
            "i": len(rows) - 1,
            "fvg": False,
            "ob": False,
            "reclaimed": False
        }

    if not ENABLE_LEVEL_RECLAIM or not violations:
        return None

    after = prior[violations[-1] + 1:]

    recovered = next(
        (
            x for x in after
            if (x["c"] - level) * direction > tol
        ),
        None
    )

    valid = (
        recovered
        and touch
        and reaction
        and distance
        and b["t"] > recovered["t"]
    )

    log(f"Level Reclaim: {mark(valid)}")

    if valid:
        return {
            "i": len(rows) - 1,
            "fvg": False,
            "ob": False,
            "reclaimed": True
        }

    return None


# ==========================================
# NEW STRATEGY 9
# TREND RE-ENTRY PRO
# ==========================================

def trend_reentry(rows, side, k5, d5, r5, r15):
    buy = side == "BUY"
    direction = 1 if buy else -1

    b = rows[-1]
    previous = rows[-2]

    a = atr(rows[:-1])

    if a <= 0:
        return None

    closes = [x["c"] for x in rows]

    e20 = ema(closes[:-1], 20)
    e50 = ema(closes[:-1], 50)

    correction = rows[-7:-1]
    earlier = rows[-20:-7]

    if buy:
        extreme = min(x["l"] for x in correction)
        origin = max(x["h"] for x in earlier)

        depth = origin - extreme

        touch = (
            extreme <= e20 + 0.30 * a
            and extreme >= e50 - 0.50 * a
        )

        reaction = (
            b["c"] > b["o"]
            and b["c"] > previous["h"]
        )

        stoch = k5 > d5
        rsi_ok = 48 <= r5 <= 72 and r15 >= 45
        local_trend = e20 > e50

    else:
        extreme = max(x["h"] for x in correction)
        origin = min(x["l"] for x in earlier)

        depth = extreme - origin

        touch = (
            extreme >= e20 - 0.30 * a
            and extreme <= e50 + 0.50 * a
        )

        reaction = (
            b["c"] < b["o"]
            and b["c"] < previous["l"]
        )

        stoch = k5 < d5
        rsi_ok = 28 <= r5 <= 52 and r15 <= 55
        local_trend = e20 < e50

    body = abs(b["c"] - b["o"])
    rng = b["h"] - b["l"]

    impulse = (
        0.50 * a <= body <= 2.0 * a
        and rng > 0
        and body / rng >= 0.55
    )

    correction_ok = (
        0.60 * a <= depth <= 4.0 * a
    )

    distance = (
        0 < (b["c"] - e20) * direction <= 1.5 * a
    )

    micro_bos = bos(
        rows, len(rows) - 1, side
    )

    checks = {
        "Local trend": local_trend,
        "Correction": correction_ok,
        "EMA retest": touch,
        "Reaction": reaction,
        "Impulse": impulse,
        "Stochastic": stoch,
        "RSI": rsi_ok,
        "Entry distance": distance,
        "Micro BOS": micro_bos
    }

    log(f"TREND RE-ENTRY {side}")

    for key, value in checks.items():
        log(f"Re-entry {key}: {mark(value)}")

    if not all(checks.values()):
        return None

    log("TREND RE-ENTRY: CONFIRMED")

    return {
        "i": len(rows) - 1,
        "fvg": (
            b["l"] > rows[-3]["h"]
            if buy else
            b["h"] < rows[-3]["l"]
        ),
        "ob": False
    }


# ==========================================
# SMART STOP LOSS
# ==========================================

def smart_stop(entry, side, structure, m5, m15, h1):
    buy = side == "BUY"

    a5 = atr(m5)
    a15 = atr(m15)

    if min(a5, a15) <= 0:
        return None

    buffer = max(
        0.20,
        a5 * 0.50,
        a15 * SL_BUFFER_ATR
    )

    def extreme(rows):
        return (
            min(x["l"] for x in rows)
            if buy else
            max(x["h"] for x in rows)
        )

    levels = [
        extreme(structure),
        extreme(m15[-3:])
    ]

    for tf, rows in [
        ("M15", m15[-40:]),
        ("H1", h1[-30:])
    ]:
        h, l = swings(rows)
        valid = []

        for p in (l if buy else h):
            price = p["price"]
            future = rows[p["index"] + 1:]

            correct_side = (
                price < entry
                if buy else price > entry
            )

            broken = any(
                (
                    x["c"] < price
                    if buy else x["c"] > price
                )
                for x in future
            )

            if correct_side and not broken:
                valid.append(price)

        if valid:
            levels.append(valid[-1])

            log(
                f"SL structure {tf}: "
                f"{valid[-1]:.2f}"
            )

    sl = (
        math.floor(
            (min(levels) - buffer) * 100
        ) / 100
        if buy else
        math.ceil(
            (max(levels) + buffer) * 100
        ) / 100
    )

    distance = (
        entry - sl if buy else sl - entry
    )

    risk = (
        distance * LOT * CONTRACT * MAX_TARGETS
    )

    log(
        f"Structure SL: {sl:.2f} "
        f"Risk: ${risk:.2f}"
    )

    if not 0 < risk <= MAX_RISK:
        log("Rejected: structural SL risk")
        return None

    return sl


# ==========================================
# SMART TAKE PROFITS
# ==========================================

def smart_targets(entry, side, m5, m15, h1, h4):
    buy = side == "BUY"
    direction = 1 if buy else -1

    buffer = max(
        0.20, atr(m5) * TP_BUFFER_ATR
    )

    gap = max(
        0.50, atr(m15) * TP_GAP_ATR
    )

    levels = []

    def add(price, label, score):
        if (price - entry) * direction > buffer + gap:
            levels.append({
                "price": price,
                "label": label,
                "score": score
            })

    for tf, rows, weight in [
        ("M5", m5[-120:], 1),
        ("M15", m15[-160:], 2),
        ("H1", h1[-200:], 3),
        ("H4", h4[-250:], 4)
    ]:
        h, l = swings(rows)

        source = h if buy else l
        tolerance = max(buffer, atr(rows) * 0.10)

        for p in source:
            price = p["price"]
            i = p["index"]

            future = rows[i + 1:]

            broken = any(
                (
                    x["c"] > price + tolerance
                    if buy else
                    x["c"] < price - tolerance
                )
                for x in future
            )

            if broken:
                continue

            touches = 0
            touching = False

            for b in future:
                hit = (
                    b["l"] <= price + tolerance
                    and b["h"] >= price - tolerance
                )

                if hit and not touching:
                    touches += 1

                touching = hit

            freshness = (
                2 if len(rows) - i <= 40
                else 1 if len(rows) - i <= 100
                else 0
            )

            add(
                price,
                (
                    "RESISTANCE " if buy
                    else "SUPPORT "
                ) + tf,
                weight + freshness + min(touches, 3)
            )

        for a, b in zip(source, source[1:]):
            if abs(a["price"] - b["price"]) <= buffer:
                price = (
                    a["price"] + b["price"]
                ) / 2

                broken = any(
                    (
                        x["c"] > price + buffer
                        if buy else
                        x["c"] < price - buffer
                    )
                    for x in rows[b["index"] + 1:]
                )

                if not broken:
                    add(
                        price,
                        (
                            "EQH " if buy else "EQL "
                        ) + tf,
                        weight + 2
                    )

    opposite = "SELL" if buy else "BUY"

    for level in session_levels(m15, TS, opposite):
        price = level["price"]

        broken = any(
            (
                x["c"] > price + buffer
                if buy else
                x["c"] < price - buffer
            )
            for x in m15
            if x["t"] >= level["available"]
        )

        if not broken:
            add(price, level["label"], 5)

    levels.sort(
        key=lambda x: abs(x["price"] - entry)
    )

    groups = []

    for level in levels:
        if groups and abs(
            level["price"] - groups[-1][0]["price"]
        ) < gap:
            groups[-1].append(level)
        else:
            groups.append([level])

    pool = []

    for group in groups:
        nearest = group[0]["price"]

        best = max(
            group,
            key=lambda x: x["score"]
        )

        strength = best["score"] + min(
            3,
            len({x["label"] for x in group}) - 1
        )

        tp = (
            math.floor(
                (nearest - buffer) * 100
            ) / 100
            if buy else
            math.ceil(
                (nearest + buffer) * 100
            ) / 100
        )

        distance = (tp - entry) * direction

        profit = round(
            distance * LOT * CONTRACT, 2
        )

        if distance <= 0:
            continue

        if profit >= MAX_TARGET_PROFIT:
            continue

        if any(
            abs(tp - x["price"]) < gap
            for x in pool
        ):
            continue

        pool.append({
            "price": tp,
            "label": best["label"],
            "strength": strength,
            "profit": profit
        })

    log(f"Structural targets: {len(pool)}")

    best_targets = []
    best_rank = None

    for tail in combinations(pool[2:], 3):
        targets = pool[:2] + list(tail)

        total = round(
            sum(x["profit"] for x in targets),
            2
        )

        if not (
            MIN_TARGET_PROFIT
            <= total
            <= MAX_TARGET_PROFIT
        ):
            continue

        rank = (
            sum(x["strength"] for x in targets),
            -abs(total - TARGET_PROFIT),
            -targets[-1]["profit"]
        )

        if best_rank is None or rank > best_rank:
            best_rank = rank
            best_targets = targets

    if not best_targets:
        log(
            "Rejected: no structural TP "
            "combination for $500-$700"
        )

    return best_targets


# ==========================================
# MODEL SIGNAL MANAGEMENT
# ==========================================

def book_result(amount):
    key = "profit" if amount >= 0 else "loss"
    state["stats"][key] += abs(amount)


def finish_signal(s, reason):
    s.update(
        closed=True,
        result=reason
    )

    state["stats"]["closed"] += 1
    state["history"].append(s)
    state["history"] = state["history"][-500:]

    log(
        f"Model {s['id']} closed: {reason}"
    )


def reconcile(m5):
    for s in state["active"]:
        if s.get("closed"):
            continue

        buy = s["side"] == "BUY"
        direction = 1 if buy else -1

        for b in m5:
            if b["t"] < s["cursor"]:
                continue

            if b["t"] > s["cursor"]:
                if not s.get("gap_reported"):
                    state["stats"]["uncertain"] += 1
                    s["gap_reported"] = True

                s["uncertain"] = True
                log("History gap: result uncertain")

            stop_hit = (
                b["l"] <= s["sl"]
                if buy else
                b["h"] >= s["sl"]
            )

            if stop_hit:
                be = s.get("be", False)

                if not s.get("uncertain"):
                    amount = (
                        (s["sl"] - s["entry"])
                        * direction
                        * len(s["remaining"])
                        * LOT
                        * CONTRACT
                    )

                    book_result(amount)

                    key = "be_hits" if be else "sl_hits"
                    state["stats"][key] += 1

                finish_signal(
                    s,
                    "UNCERTAIN"
                    if s.get("uncertain")
                    else "BE" if be else "SL"
                )

                break

            while s["remaining"]:
                tp = s["remaining"][0]

                hit = (
                    b["h"] >= tp
                    if buy else b["l"] <= tp
                )

                if not hit:
                    break

                s["remaining"].pop(0)

                s["hits"] = s.get("hits", 0) + 1

                log(
                    f"Model {s['id']} "
                    f"TP{s['hits']}: {tp:.2f}"
                )

                if not s.get("uncertain"):
                    state["stats"]["tp_hits"] += 1

                    book_result(
                        abs(tp - s["entry"])
                        * LOT * CONTRACT
                    )

                if ENABLE_BREAKEVEN and s["hits"] == 1:
                    s["pending_be"] = True

            if s.get("pending_be"):
                s.update(
                    sl=s["entry"],
                    be=True,
                    pending_be=False
                )

                log(
                    f"Model {s['id']} SL moved to BE"
                )

            s["cursor"] = b["t"] + 300

            if not s["remaining"]:
                finish_signal(
                    s,
                    "UNCERTAIN"
                    if s.get("uncertain")
                    else "ALL TP"
                )

                break

    state["active"] = [
        s for s in state["active"]
        if not s.get("closed")
    ]

    save()


def active_risk():
    total = 0.0

    for s in state["active"]:
        if s.get("closed"):
            continue

        direction = (
            1 if s["side"] == "BUY" else -1
        )

        total += (
            max(
                0,
                (s["entry"] - s["sl"]) * direction
            )
            * len(s["remaining"])
            * LOT
            * CONTRACT
        )

    return total


# ==========================================
# MAIN ANALYSIS
# ==========================================

def main():
    broker = NOW + timedelta(hours=2)
    minutes = broker.hour * 60 + broker.minute

    if (
        broker.weekday() >= 5
        or not 61 <= minutes < (
            1437 if broker.weekday() == 4 else 1438
        )
    ):
        log("Market closed")
        return

    m5 = candles("5min", 5)

    reconcile(m5)

    log(
        f"Active model signals: "
        f"{len(state['active'])}"
    )

    log(
        f"Total open model risk: "
        f"${active_risk():.2f}"
    )

    log("Independent signals: ON")
    log("Continuous analysis: ON")
    log("Trend Re-entry: ON")

    entry = round(m5[-1]["c"], 2)

    age = TS - m5[-1]["t"] - 300

    log(f"XAUUSD: {entry:.2f}")
    log(f"Data age: {age:.0f}s")

    if not 0 <= age <= MAX_AGE:
        log("Stale signal")
        return

    m15 = candles("15min", 15)
    h1 = candles("1h", 60)
    h4 = candles("4h", 240)

    t4 = trend(h4)
    t1 = trend(h1)

    ssl = sweep(m15, "BUY", h1, h4)
    bsl = sweep(m15, "SELL", h1, h4)

    e200 = ema(
        [x["c"] for x in m5], 200
    )

    r1 = rsi(h1)
    r15 = rsi(m15)
    r5 = rsi(m5)

    k5, d5 = stochastic(m5)
    k15, d15 = stochastic(m15)

    log(f"H4: {t4}")
    log(f"H1: {t1}")

    log(f"SSL sweep: {mark(ssl)}")
    log(f"BSL sweep: {mark(bsl)}")

    log(f"EMA200: {e200:.2f}")

    log(
        f"RSI H1/M15/M5: "
        f"{r1:.1f}/{r15:.1f}/{r5:.1f}"
    )

    log(f"STOCH M5: {k5:.1f}/{d5:.1f}")
    log(f"STOCH M15: {k15:.1f}/{d15:.1f}")

    candidates = []

    for side in ["BUY", "SELL"]:
        buy = side == "BUY"

        aligned = t4 == side and t1 == side
        reversal = not aligned

        swept = ssl if buy else bsl

        eo = (
            entry > e200 if buy else entry < e200
        )

        ro = r1 > 50 if buy else r1 < 50

        r15o = (
            45 <= r15 <= 75
            if buy else 25 <= r15 <= 55
        )

        r5o = (
            45 <= r5 <= 80
            if buy else 20 <= r5 <= 55
        )

        st = (
            k5 > d5 and k15 > d15
            if buy else
            k5 < d5 and k15 < d15
        )

        mo = (
            50 <= r15 <= 75 and 55 <= r5 <= 70
            if buy else
            25 <= r15 <= 50 and 30 <= r5 <= 45
        )

        changes = [
            choch(m15, side, 15),
            choch(m5, side, 5)
        ]

        change = max(
            (x for x in changes if x),
            key=lambda x: x["time"],
            default=None
        )

        ch = bool(change)

        fresh_ch = bool(
            change
            and 0 <= TS - change["time"] <= 1800
        )

        log(f"Analysis side: {side}")
        log(f"CHOCH: {mark(ch)}")
        log(f"EMA filter: {mark(eo)}")
        log(f"Stochastic: {mark(st)}")

        if change:
            log(
                f"CHOCH level: "
                f"{change['level']:.2f}"
            )

        setups = []

        def add_setup(mode, result):
            if result:
                setups.append((mode, result))

        # 1. LIQUIDITY REVERSAL

        if (
            reversal
            and ENABLE_LIQUIDITY_REVERSAL
            and swept
            and change
            and st
            and change["time"] >= swept["t"] + 900
        ):
            add_setup(
                "LIQUIDITY REVERSAL",
                setup(m5, side, swept, change)
            )

        # 2. LIQUIDITY SWEEP

        if (
            aligned
            and ENABLE_LIQUIDITY_SWEEP
            and swept
        ):
            add_setup(
                "LIQUIDITY SWEEP",
                setup(m5, side, swept)
            )

        # 3. TREND CONTINUATION

        if (
            aligned
            and ENABLE_TREND_CONTINUATION
            and eo and ro and r15o
        ):
            add_setup(
                "TREND CONTINUATION",
                setup(m5, side)
            )

        # 4. MOMENTUM BREAKOUT

        if aligned and ENABLE_MOMENTUM_BREAKOUT:
            add_setup(
                "MOMENTUM BREAKOUT",
                momentum(
                    m5, side, eo and ro and mo
                )
            )

        # 5. EARLY MOMENTUM

        if (
            aligned
            and ENABLE_EARLY_MOMENTUM
            and fresh_ch and st and r5o
        ):
            add_setup(
                "EARLY MOMENTUM",
                momentum(m5, side, True, change)
            )

        # 6. COUNTER TREND MOMENTUM

        if (
            reversal
            and ENABLE_COUNTER_TREND_MOMENTUM
            and t4 and t1
            and t4 == t1
            and t4 != side
            and fresh_ch
            and st and eo and ro and mo
        ):
            add_setup(
                "COUNTER TREND MOMENTUM",
                momentum(m5, side, True, change)
            )

        # 7. TREND PULLBACK
        # 8. LEVEL RECLAIM

        if aligned and ENABLE_TREND_PULLBACK:
            result = trend_pullback(
                m5, side, change, st, r5o
            )

            if result:
                mode = (
                    "LEVEL RECLAIM"
                    if result.get("reclaimed")
                    else "TREND PULLBACK"
                )

                add_setup(mode, result)

        # 9. TREND RE-ENTRY

        if aligned and ENABLE_TREND_REENTRY:
            result = trend_reentry(
                m5, side, k5, d5, r5, r15
            )

            add_setup(
                "TREND RE-ENTRY",
                result
            )

        if not setups:
            log(f"{side}: no strategy setup")
            continue

        targets = smart_targets(
            entry, side, m5, m15, h1, h4
        )

        if len(targets) != MAX_TARGETS:
            continue

        for mode, result in setups:
            mom = mode in (
                "MOMENTUM BREAKOUT",
                "EARLY MOMENTUM",
                "COUNTER TREND MOMENTUM"
            )

            score = 2 + sum([
                eo, ro, r15o, r5o,
                st, ch,
                result["fvg"],
                True if mom else result["ob"]
            ])

            if reversal:
                score = 2 + sum([
                    bool(swept),
                    ch, st, r5o,
                    result["fvg"],
                    result["ob"],
                    bool(targets),
                    True
                ])

            if mode == "EARLY MOMENTUM":
                score = 5 + sum([
                    fresh_ch, st, r5o,
                    eo, result["fvg"]
                ])

            if mode == "COUNTER TREND MOMENTUM":
                score = 4 + sum([
                    fresh_ch, st, eo,
                    ro, mo, result["fvg"]
                ])

            if mode in (
                "TREND PULLBACK",
                "LEVEL RECLAIM"
            ):
                score = 7 + sum([
                    eo, ro, r15o
                ])

            if mode == "TREND RE-ENTRY":
                score = 7 + sum([
                    eo, ro, st
                ])

            log(f"{mode}: {score}/10")

            if score < MIN_SCORE:
                log("Rejected: score")
                continue

            sid = datetime.fromtimestamp(
                m5[result["i"]]["t"],
                timezone.utc
            ).strftime("%Y%m%d%H%M") + side

            sweep_id = None

            if mode in (
                "LIQUIDITY SWEEP",
                "LIQUIDITY REVERSAL"
            ):
                sweep_id = datetime.fromtimestamp(
                    swept["t"],
                    timezone.utc
                ).strftime("%Y%m%d%H%M") + side

            if (
                sid in state["signals"]
                or sweep_id in state["signals"]
            ):
                log("Rejected: duplicate")
                continue

            if sweep_id:
                structure = (
                    [swept] + m5[result["i"]:]
                )

            elif mom:
                structure = m5[
                    min(
                        result["i"],
                        len(m5) - 3
                    ):
                ]

            else:
                structure = m5[
                    max(0, result["i"] - 6):
                ]

            sl = smart_stop(
                entry,
                side,
                structure,
                m5,
                m15,
                h1
            )

            if sl is None:
                continue

            risk = round(
                len(targets)
                * LOT
                * abs(entry - sl)
                * CONTRACT,
                2
            )

            profit = round(
                sum(
                    x["profit"] for x in targets
                ),
                2
            )

            if not 0 < risk <= MAX_RISK:
                continue

            if not (
                MIN_TARGET_PROFIT
                <= profit
                <= MAX_TARGET_PROFIT
            ):
                continue

            if (
                mode == "COUNTER TREND MOMENTUM"
                and risk > COUNTER_MAX_RISK
            ):
                log("Rejected: counter risk")
                continue

            rr = profit / risk

            log(
                f"Risk: ${risk:.2f} "
                f"Profit: ${profit:.2f} "
                f"RR: 1:{rr:.2f}"
            )

            if rr < MIN_RR:
                log("Rejected: RR below 1.5")
                continue

            candidates.append({
                "mode": mode,
                "side": side,
                "score": score,
                "sl": sl,
                "risk": risk,
                "profit": profit,
                "rr": rr,
                "targets": targets,
                "sid": sid,
                "sweep_id": sweep_id,
                "fvg": result["fvg"],
                "ob": result["ob"],
                "choch": ch,
                "bos": mode not in (
                    "TREND PULLBACK",
                    "LEVEL RECLAIM"
                )
            })

    if not candidates:
        log("No valid setup")
        return

    best = max(
        candidates,
        key=lambda x: (
            x["score"], x["rr"]
        )
    )

    current_ts = datetime.now(
        timezone.utc
    ).timestamp()

    if current_ts - m5[-1]["t"] - 300 > MAX_AGE:
        log("Rejected: signal expired")
        return

    side = best["side"]

    lines = [
        "🏆 " + VERSION,
        "⚡ SMART MONEY PRO",
        "",
        (
            "🟢" if side == "BUY" else "🔴"
        ) + " " + side + " XAUUSD",
        f"🚀 ENTRY: {entry:.2f}",
        f"SL: {best['sl']:.2f}",
        "",
        "STRATEGY: " + best["mode"],
        ""
    ]

    for i, t in enumerate(
        best["targets"], 1
    ):
        lines.extend([
            f"TP{i}: {t['price']:.2f} | "
            f"{LOT:.2f} lot | ${t['profit']:.2f}",
            f"{t['label']} | "
            f"Strength: {t['strength']}"
        ])

    lines.extend([
        "",
        f"TOTAL LOT: {MAX_TARGETS * LOT:.2f}",
        f"🔴 RISK: ${best['risk']:.2f}",
        f"RISK %: {best['risk'] / BALANCE * 100:.2f}%",
        f"🟢 ALL TP TARGET: ${best['profit']:.2f}",
        f"Weighted RR: 1:{best['rr']:.2f}",
        "",
        f"H4/H1: {t4}/{t1}",
        f"EMA200: {e200:.2f}",
        f"RSI H1/M15/M5: "
        f"{r1:.1f}/{r15:.1f}/{r5:.1f}",
        f"STOCH M5: {k5:.1f}/{d5:.1f}",
        f"STOCH M15: {k15:.1f}/{d15:.1f}",
        f"BSL SWEEP: {mark(bsl)}",
        f"SSL SWEEP: {mark(ssl)}",
        "BOS: YES" if best["bos"]
        else "NEW BOS: NOT REQUIRED",
        f"CHOCH: {mark(best['choch'])}",
        f"FVG: {mark(best['fvg'])}",
        f"ORDER BLOCK: {mark(best['ob'])}",
        f"SETUP SCORE: {best['score']}/10",
        "",
        "📋 ПРИЧИНА ВХОДА:"
    ])

    reasons = {
        "TREND RE-ENTRY":
            "Повторный вход по тренду H4/H1. "
            "Коррекция к EMA20/50, "
            "реакция цены и локальный BOS. "
            "Новый CHOCH не требуется.",

        "LEVEL RECLAIM":
            "Восстановление уровня CHOCH "
            "после нарушения и повторный ретест.",

        "TREND PULLBACK":
            "Ретест уровня CHOCH по тренду.",

        "LIQUIDITY SWEEP":
            "Снятие ликвидности, BOS и ретест.",

        "TREND CONTINUATION":
            "Продолжение тренда после ретеста.",

        "MOMENTUM BREAKOUT":
            "Импульсный пробой структуры.",

        "EARLY MOMENTUM":
            "Ранний импульс по тренду.",

        "COUNTER TREND MOMENTUM":
            "Импульс против тренда H4/H1.",

        "LIQUIDITY REVERSAL":
            "Снятие ликвидности, "
            "CHOCH, BOS и ретест."
    }

    total_risk = active_risk() + best["risk"]

    lines.extend([
        reasons[best["mode"]],
        "",
        "SMART TARGETS: YES",
        "STRUCTURE SL: YES",
        "ANTI DUPLICATE: ON",
        "INDEPENDENT SIGNALS: ON",
        "",
        f"Active signals: {len(state['active']) + 1}",
        f"Total model risk: ${total_risk:.2f}",
        f"Total risk %: {total_risk / BALANCE * 100:.2f}%",
        ""
    ])

    if total_risk > MAX_RISK:
        lines.extend([
            "⚠️ Общий модельный риск выше $375.",
            "Проверь открытые позиции в MT5.",
            ""
        ])

    if ENABLE_BREAKEVEN:
        lines.extend([
            "🛡 После TP1 перенести SL в BE.",
            "Перенос вручную в MT5.",
            ""
        ])

    lines.extend([
        (
            NOW + timedelta(hours=5)
        ).strftime("%d.%m.%Y %H:%M") + " Астана",
        "ID: " + best["sid"],
        "",
        "DEMO SIGNAL - Twelve Data",
        "Проверь цену и спред Vantage.",
        "Прибыль и риск расчетные."
    ])

    signal = {
        "id": best["sid"],
        "side": side,
        "entry": entry,
        "sl": best["sl"],
        "initial_sl": best["sl"],
        "risk": best["risk"],
        "initial_count": len(best["targets"]),
        "remaining": [
            x["price"]
            for x in best["targets"]
        ],
        "cursor": (
            int(current_ts) // 300 + 1
        ) * 300,
        "hits": 0,
        "be": False,
        "uncertain": False,
        "closed": False
    }

    state["active"].append(signal)
    state["signals"].append(best["sid"])

    if best["sweep_id"]:
        state["signals"].append(
            best["sweep_id"]
        )

    state["signals"] = state["signals"][-500:]

    state["last_signal_ts"] = current_ts
    state["stats"]["signals"] += 1

    save()

    try:
        send("\n".join(lines))

    except Exception:
        signal.update(
            uncertain=True,
            delivery_uncertain=True
        )

        state["stats"]["uncertain"] += 1

        save()
        raise

    log("Signal sent")
    log("Independent analysis continues")


# ==========================================
# HEARTBEAT
# ==========================================

def heartbeat():
    hour = NOW.strftime("%Y-%m-%d-%H")

    if state.get("heartbeat") == hour:
        return

    s = state["stats"]

    diagnostics = "\n".join(report)

    if len(diagnostics) > 2300:
        diagnostics = (
            diagnostics[:900]
            + "\n...\n"
            + diagnostics[-1300:]
        )

    lines = [
        VERSION,
        "🟢 Проверка работы",
        (
            NOW + timedelta(hours=5)
        ).strftime("%d.%m.%Y %H:%M") + " Астана",
        "",
        diagnostics,
        "",
        "📊 MODEL STATISTICS"
    ]

    for key, label in [
        ("signals", "Signals"),
        ("closed", "Closed"),
        ("tp_hits", "TP hits"),
        ("sl_hits", "SL hits"),
        ("be_hits", "BE hits"),
        ("uncertain", "Uncertain")
    ]:
        lines.append(
            f"{label}: {s[key]}"
        )

    lines.extend([
        f"Gross profit: ${s['profit']:.2f}",
        f"Gross loss: ${s['loss']:.2f}",
        f"Model net: "
        f"${s['profit'] - s['loss']:.2f}",
        "",
        f"Active signals: {len(state['active'])}",
        f"Open model risk: ${active_risk():.2f}",
        f"API: {state.get('requests', 0)}/{API_LIMIT}",
        "",
        "STRATEGIES: 9",
        "TREND RE-ENTRY: ON",
        "TARGET PROFIT: $500-$700",
        "MAX RISK PER SIGNAL: $375",
        "INDEPENDENT SIGNALS: ON",
        "BE WAIT: OFF",
        "COOLDOWN: OFF",
        "ACTIVE SIGNAL LIMIT: OFF",
        "ANTI DUPLICATE: ON",
        "DEMO SIGNALS",
        "Statistics are simulated"
    ])

    send("\n".join(lines))

    state["heartbeat"] = hour

    save()


# ==========================================
# START
# ==========================================

if __name__ == "__main__":
    try:
        main()
        heartbeat()

    except Exception as exc:
        error = type(exc).__name__

        print("BOT ERROR:", error)

        if isinstance(exc, RuntimeError):
            print("DETAIL:", str(exc))

        hour = NOW.strftime("%Y-%m-%d-%H")

        if state.get("error_hour") != hour:
            try:
                send(
                    "⚠️ " + VERSION
                    + "\nОшибка анализа рынка\n"
                    + error
                    + "\nПроверь GitHub Actions"
                )

                state["error_hour"] = hour

            except Exception:
                print(
                    "Telegram notification failed"
                )

        raise RuntimeError(
            "Bot execution failed"
        ) from None

    finally:
        save()
