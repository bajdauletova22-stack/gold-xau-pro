
import os
import json
import math
import urllib.request
import urllib.parse

from itertools import combinations
from pathlib import Path
from datetime import datetime, timezone, timedelta

# ==========================================
# GOLD XAU PRO V10.2
# SMART MONEY PRO
# ==========================================

VERSION = "GOLD XAU PRO V10.2 SMART MONEY PRO"

BALANCE = 2000
CONTRACT = 100
LOT = 0.03

MAX_RISK = 375

MIN_TARGET_PROFIT = 500
MAX_TARGET_PROFIT = 700
TARGET_PROFIT = 600

MIN_SCORE = 7
MAX_TARGETS = 5

API_LIMIT = 800
COOLDOWN = 1800
MAX_AGE = 300

SL_BUFFER_ATR = 0.50
TP_BUFFER_ATR = 0.15
TP_GAP_ATR = 0.30

ENABLE_LIQUIDITY_SWEEP = True
ENABLE_TREND_CONTINUATION = True
ENABLE_MOMENTUM_BREAKOUT = True
ENABLE_LIQUIDITY_REVERSAL = False
ENABLE_BREAKEVEN = True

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

state.setdefault("cache", {})
state.setdefault("signals", [])
state.setdefault("active", [])
state.setdefault("history", [])
state.setdefault("stats", {})

for key in [
    "signals",
    "closed",
    "tp_hits",
    "sl_hits",
    "be_hits",
    "uncertain",
    "profit",
    "loss"
]:
    state["stats"].setdefault(key, 0)

day = NOW.strftime("%Y-%m-%d")

if state.get("day") != day:
    state["day"] = day
    state["requests"] = 0


# ==========================================
# STATE / LOG / TELEGRAM
# ==========================================

def save():

    tmp = STATE.with_suffix(".tmp")

    tmp.write_text(
        json.dumps(state)
    )

    tmp.replace(STATE)


def log(message):

    print(message)
    report.append(str(message))


def mark(value):

    return "YES" if value else "NO"


def send(message):

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]

    url = (
        "https://api.telegram.org/bot"
        + token
        + "/sendMessage"
    )

    data = json.dumps({
        "chat_id": chat_id,
        "text": message[:4096]
    }).encode()

    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json"
        }
    )

    with urllib.request.urlopen(
        req, timeout=25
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

    cached = state["cache"].get(
        interval, {}
    )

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
            "apikey": os.environ[
                "TWELVE_DATA_API_KEY"
            ]
        })

        url = (
            "https://api.twelvedata.com/"
            "time_series?"
            + params
        )

        with urllib.request.urlopen(
            url, timeout=30
        ) as response:

            data = json.load(response)

        if "values" not in data:

            raise RuntimeError(
                "Market data unavailable"
            )

        rows = []

        for v in data["values"]:

            dt = datetime.fromisoformat(
                v["datetime"]
            )

            if dt.tzinfo is None:

                dt = dt.replace(
                    tzinfo=timezone.utc
                )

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

        if len(rows) < 220:

            raise RuntimeError(
                "Insufficient candles"
            )

        state["cache"][interval] = {
            "bucket": bucket,
            "rows": rows
        }

        save()

    if len(rows) < 220:

        raise RuntimeError(
            "Insufficient candles"
        )

    age = TS - rows[-1]["t"]

    if not sec <= age <= 2 * sec + 180:

        raise RuntimeError(
            "Stale market data " + interval
        )

    return rows


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):

    result = sum(
        values[:period]
    ) / period

    k = 2 / (period + 1)

    for value in values[period:]:

        result += (
            value - result
        ) * k

    return result


def rsi(rows, period=14):

    changes = [
        b["c"] - a["c"]
        for a, b in zip(
            rows, rows[1:]
        )
    ]

    gains = [
        max(x, 0) for x in changes
    ]

    losses = [
        max(-x, 0) for x in changes
    ]

    g = sum(
        gains[:period]
    ) / period

    l = sum(
        losses[:period]
    ) / period

    for a, b in zip(
        gains[period:],
        losses[period:]
    ):

        g = (
            g * (period - 1) + a
        ) / period

        l = (
            l * (period - 1) + b
        ) / period

    if l == 0:

        return 100 if g else 50

    return 100 - 100 / (1 + g / l)


def atr(rows, period=14):

    tr = []

    for a, b in zip(
        rows, rows[1:]
    ):

        tr.append(max(
            b["h"] - b["l"],
            abs(b["h"] - a["c"]),
            abs(b["l"] - a["c"])
        ))

    return sum(
        tr[-period:]
    ) / period


def stochastic(rows):

    raw = []

    for i in range(13, len(rows)):

        window = rows[i-13:i+1]

        hi = max(
            x["h"] for x in window
        )

        lo = min(
            x["l"] for x in window
        )

        raw.append(
            100 * (
                rows[i]["c"] - lo
            ) / (hi - lo)
            if hi > lo else 50
        )

    k = [
        sum(raw[i-2:i+1]) / 3
        for i in range(2, len(raw))
    ]

    return k[-1], sum(k[-3:]) / 3


# ==========================================
# TREND
# ==========================================

def trend(rows):

    c = [x["c"] for x in rows]

    e20 = ema(c, 20)
    e50 = ema(c, 50)

    if c[-1] > e20 > e50:

        return "BUY"

    if c[-1] < e20 < e50:

        return "SELL"

    return None


# ==========================================
# STRUCTURE / SWINGS
# ==========================================

def swings(rows, depth=2):

    highs = []
    lows = []

    for i in range(
        depth, len(rows)-depth
    ):

        others = (
            rows[i-depth:i]
            + rows[i+1:i+depth+1]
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


# ==========================================
# BOS
# ==========================================

def bos(rows, i, side):

    previous = rows[max(0, i-60):i]

    if len(previous) < 10:

        return False

    highs, lows = swings(previous)

    current = rows[i]["c"]
    prior = rows[i-1]["c"]

    if side == "BUY" and highs:

        level = highs[-1]["price"]

        return prior <= level < current

    if side == "SELL" and lows:

        level = lows[-1]["price"]

        return prior >= level > current

    return False


# ==========================================
# CHOCH
# ==========================================

def choch(rows, side):

    for i in range(
        len(rows)-8, len(rows)
    ):

        highs, lows = swings(
            rows[max(0, i-60):i]
        )

        if len(highs) < 2:

            continue

        if len(lows) < 2:

            continue

        h1 = highs[-2]["price"]
        h2 = highs[-1]["price"]

        l1 = lows[-2]["price"]
        l2 = lows[-1]["price"]

        a = rows[i-1]["c"]
        b = rows[i]["c"]

        if side == "BUY":

            if (
                h2 < h1
                and l2 < l1
                and a <= h2 < b
            ):

                return True

        else:

            if (
                h2 > h1
                and l2 > l1
                and a >= l2 > b
            ):

                return True

    return False


# ==========================================
# LIQUIDITY SWEEP
# ==========================================

def sweep(rows, side):

    for i in range(
        len(rows)-1,
        len(rows)-9,
        -1
    ):

        previous = rows[
            max(0, i-40):i
        ]

        highs, lows = swings(previous)

        b = rows[i]

        if side == "BUY" and lows:

            level = lows[-1]["price"]

            if b["l"] < level < b["c"]:

                return dict(
                    b,
                    level=level,
                    liquidity="SSL"
                )

        if side == "SELL" and highs:

            level = highs[-1]["price"]

            if b["h"] > level > b["c"]:

                return dict(
                    b,
                    level=level,
                    liquidity="BSL"
                )

    return None


# ==========================================
# RETEST
# ==========================================

def retest(rows, i, lo, hi, side):

    last = rows[-1]

    if lo >= hi:

        return False

    if last["l"] > hi:

        return False

    if last["h"] < lo:

        return False

    middle = rows[i+1:-1]

    if side == "BUY":

        return (
            last["c"] > hi
            and last["c"] > last["o"]
            and all(
                x["l"] > lo
                for x in middle
            )
        )

    return (
        last["c"] < lo
        and last["c"] < last["o"]
        and all(
            x["h"] < hi
            for x in middle
        )
    )


# ==========================================
# FVG / ORDER BLOCK
# ==========================================

def setup(rows, side, swept=None):

    for i in range(
        len(rows)-2,
        len(rows)-12,
        -1
    ):

        b = rows[i]

        if swept:

            if b["t"] < swept["t"] + 900:

                continue

        if not bos(rows, i, side):

            continue

        buy = side == "BUY"

        if buy:

            lo = rows[i-2]["h"]
            hi = b["l"]

        else:

            lo = b["h"]
            hi = rows[i-2]["l"]

        fvg = retest(
            rows, i, lo, hi, side
        )

        ob = False

        for x in reversed(
            rows[i-8:i]
        ):

            opposite = (
                x["c"] < x["o"]
                if buy else
                x["c"] > x["o"]
            )

            if opposite:

                ob = retest(
                    rows,
                    i,
                    x["l"],
                    x["h"],
                    side
                )

                break

        if fvg or ob:

            return {
                "i": i,
                "fvg": fvg,
                "ob": ob
            }

    return None


# ==========================================
# MOMENTUM BREAKOUT
# ==========================================

def momentum(rows, side, filters_ok):

    i = len(rows)-1

    b = rows[i]

    a = atr(rows[:-1])

    if a <= 0:

        return None

    buy = side == "BUY"

    body = abs(
        b["c"] - b["o"]
    )

    rng = b["h"] - b["l"]

    highs, lows = swings(
        rows[max(0, i-60):i]
    )

    levels = highs if buy else lows

    if not levels:

        log("Momentum: no swing level")

        return None

    level = levels[-1]["price"]

    dist = (
        b["c"] - level
        if buy else
        level - b["c"]
    )

    checks = {
        "Filters": filters_ok,
        "BOS": bos(rows, i, side),
        "Direction": (
            b["c"] > b["o"]
            if buy else
            b["c"] < b["o"]
        ),
        "Impulse ATR": (
            1 <= body / a <= 2.5
        ),
        "Body ratio": (
            rng > 0
            and body / rng >= 0.70
        ),
        "Breakout distance": (
            0 < dist <= 1.5 * a
        )
    }

    for name, value in checks.items():

        log(
            f"Momentum {name}: "
            + mark(value)
        )

    log(
        f"Momentum body/ATR: {body/a:.2f}"
    )

    if not all(checks.values()):

        return None

    fvg = (
        b["l"] > rows[i-2]["h"]
        if buy else
        b["h"] < rows[i-2]["l"]
    )

    return {
        "i": i,
        "fvg": fvg,
        "ob": False
    }


# ==========================================
# SMART STOP LOSS V10.2
# M5 / M15 / H1 + ATR
# ==========================================

def smart_stop(
    entry, side, structure, m5, m15, h1
):

    a5 = atr(m5)
    a15 = atr(m15)

    if a5 <= 0 or a15 <= 0:

        return None

    buy = side == "BUY"

    buffer = max(
        0.20,
        a5 * 0.50,
        a15 * SL_BUFFER_ATR
    )

    if buy:

        base = min(
            x["l"] for x in structure
        )

    else:

        base = max(
            x["h"] for x in structure
        )

    levels = [
        base,
        (
            min(x["l"] for x in m15[-3:])
            if buy else
            max(x["h"] for x in m15[-3:])
        )
    ]

    for tf, rows in [
        ("M15", m15[-40:]),
        ("H1", h1[-30:])
    ]:

        highs, lows = swings(rows)

        pivots = lows if buy else highs

        valid = []

        for pivot in pivots:

            price = pivot["price"]

            future = rows[
                pivot["index"]+1:
            ]

            broken = any(
                x["c"] < price
                if buy else
                x["c"] > price
                for x in future
            )

            correct_side = (
                price < entry
                if buy else
                price > entry
            )

            if correct_side and not broken:

                valid.append(price)

        if valid:

            price = valid[-1]

            levels.append(price)

            log(
                f"SL structure {tf}: "
                f"{price:.2f}"
            )

    if buy:

        level = min(levels)

        sl = math.floor(
            (level-buffer)*100
        ) / 100

        distance = entry-sl

    else:

        level = max(levels)

        sl = math.ceil(
            (level+buffer)*100
        ) / 100

        distance = sl-entry

    if distance <= 0:

        log("Rejected: invalid SL")

        return None

    risk = (
        distance
        * LOT
        * CONTRACT
        * MAX_TARGETS
    )

    log(f"Structure SL: {sl:.2f}")
    log(f"SL buffer: {buffer:.2f}")
    log(f"SL distance: {distance:.2f}")
    log(f"Total risk: ${risk:.2f}")

    if risk > MAX_RISK:

        log("Rejected: risk above $375")

        return None

    return sl


# ==========================================
# SMART TARGETS V10.2
# REAL STRUCTURAL LEVELS
# ==========================================

def smart_targets(
    entry, side, m5, m15, h1, h4
):

    buy = side == "BUY"

    direction = 1 if buy else -1

    buffer = max(
        0.20,
        atr(m5)*TP_BUFFER_ATR
    )

    gap = max(
        0.50,
        atr(m15)*TP_GAP_ATR
    )

    levels = []

    def add(price, label, score):

        distance = (
            price-entry
        ) * direction

        if distance > buffer + gap:

            levels.append({
                "price": price,
                "label": label,
                "score": score
            })

    frames = [
        ("M5", m5[-120:], 1),
        ("M15", m15[-160:], 2),
        ("H1", h1[-200:], 3),
        ("H4", h4[-250:], 4)
    ]

    for tf, rows, weight in frames:

        highs, lows = swings(rows)

        source = highs if buy else lows

        tolerance = max(
            buffer,
            atr(rows)*0.10
        )

        for pivot in source:

            price = pivot["price"]

            i = pivot["index"]

            future = rows[i+1:]

            broken = any(
                x["c"] > price+tolerance
                if buy else
                x["c"] < price-tolerance
                for x in future
            )

            if broken:

                continue

            touches = 0
            touching = False

            for b in future:

                hit = (
                    b["l"] <= price+tolerance
                    and b["h"] >= price-tolerance
                )

                if hit and not touching:

                    touches += 1

                touching = hit

            freshness = (
                2 if len(rows)-i <= 40
                else 1
                if len(rows)-i <= 100
                else 0
            )

            score = (
                weight
                + freshness
                + min(touches, 3)
            )

            label = (
                "RESISTANCE "
                if buy else
                "SUPPORT "
            ) + tf

            add(price, label, score)

        for a, b in zip(
            source, source[1:]
        ):

            p1 = a["price"]
            p2 = b["price"]

            if abs(p1-p2) <= buffer:

                price = (p1+p2)/2

                later = rows[
                    b["index"]+1:
                ]

                broken = any(
                    x["c"] > price+buffer
                    if buy else
                    x["c"] < price-buffer
                    for x in later
                )

                if not broken:

                    add(
                        price,
                        (
                            "EQH "
                            if buy else
                            "EQL "
                        ) + tf,
                        weight+2
                    )

    # PREVIOUS DAY / SESSION LEVELS

    days = {}

    for b in m15:

        dt = datetime.fromtimestamp(
            b["t"], timezone.utc
        )

        days.setdefault(
            dt.date(), []
        ).append(b)

    previous_days = sorted(
        d for d in days
        if d < NOW.date()
        and len(days[d]) >= 80
    )

    def add_extreme(bars, label, score):

        if not bars:

            return

        price = (
            max(x["h"] for x in bars)
            if buy else
            min(x["l"] for x in bars)
        )

        end = bars[-1]["t"]

        broken = any(
            (
                x["c"] > price+buffer
                if buy else
                x["c"] < price-buffer
            )
            for x in m15
            if x["t"] > end
        )

        if not broken:

            add(price, label, score)

    if previous_days:

        add_extreme(
            days[previous_days[-1]],
            "PREVIOUS DAY",
            5
        )

    for label, start, end in [
        ("ASIA", 0, 8),
        ("LONDON", 8, 13),
        ("NEW YORK", 13, 21)
    ]:

        if NOW.hour < end:

            continue

        bars = [
            x for x in days.get(
                NOW.date(), []
            )
            if start <= datetime.fromtimestamp(
                x["t"], timezone.utc
            ).hour < end
        ]

        if len(bars) == (end-start)*4:

            add_extreme(
                bars, label, 4
            )

    # GROUP STRUCTURAL LEVELS

    levels.sort(
        key=lambda x: abs(
            x["price"]-entry
        )
    )

    groups = []

    for level in levels:

        if groups and abs(
            level["price"]
            - groups[-1][0]["price"]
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

        labels = {
            x["label"] for x in group
        }

        strength = (
            best["score"]
            + min(3, len(labels)-1)
        )

        if buy:

            tp = math.floor(
                (nearest-buffer)*100
            ) / 100

        else:

            tp = math.ceil(
                (nearest+buffer)*100
            ) / 100

        distance = (
            tp-entry
        ) * direction

        if distance <= 0:

            continue

        if any(
            abs(tp-x["price"]) < gap
            for x in pool
        ):

            continue

        profit = round(
            distance * LOT * CONTRACT,
            2
        )

        if profit >= MAX_TARGET_PROFIT:

            continue

        pool.append({
            "price": tp,
            "label": best["label"],
            "strength": strength,
            "profit": profit
        })

    log(
        f"Structural targets: {len(pool)}"
    )

    if len(pool) < MAX_TARGETS:

        log("Rejected: fewer than 5 levels")

        return []

    # ======================================
    # PROFIT OPTIMIZER $500-$700
    # TP1 / TP2 = NEAREST LEVELS
    # TP3 / TP4 / TP5 = EXTENDED LEVELS
    # ======================================

    first = pool[:2]

    first_profit = sum(
        x["profit"] for x in first
    )

    extended = pool[2:]

    best_targets = None
    best_rank = None

    for tail in combinations(
        extended, 3
    ):

        targets = first + list(tail)

        total = round(
            first_profit
            + sum(x["profit"] for x in tail),
            2
        )

        if not (
            MIN_TARGET_PROFIT
            <= total
            <= MAX_TARGET_PROFIT
        ):

            continue

        strength = sum(
            x["strength"] for x in targets
        )

        rank = (
            strength,
            -abs(total-TARGET_PROFIT),
            -targets[-1]["profit"]
        )

        if (
            best_rank is None
            or rank > best_rank
        ):

            best_rank = rank
            best_targets = targets

    if best_targets is None:

        log(
            "Rejected: no structural "
            "TP combination for $500-$700"
        )

        return []

    total = sum(
        x["profit"]
        for x in best_targets
    )

    log(
        f"Optimized profit: ${total:.2f}"
    )

    return best_targets


# ==========================================
# STATISTICS
# ==========================================

def book_result(amount):

    if amount >= 0:

        state["stats"]["profit"] += amount

    else:

        state["stats"]["loss"] += abs(amount)


def finish_signal(signal, reason):

    signal["closed"] = True
    signal["result"] = reason

    state["stats"]["closed"] += 1

    state["history"].append(signal)

    state["history"] = (
        state["history"][-500:]
    )

    log(
        "Model signal closed: "
        + reason
    )


# ==========================================
# ACTIVE SIGNAL MANAGEMENT
# ==========================================

def reconcile(m5):

    for s in state["active"]:

        if s.get("closed"):

            continue

        if "entry" not in s:

            s["uncertain"] = True

            log(
                "Legacy signal: "
                "entry not verified"
            )

        buy = s["side"] == "BUY"

        for b in m5:

            if b["t"] < s["cursor"]:

                continue

            if b["t"] > s["cursor"]:

                if not s.get("gap_reported"):

                    state["stats"][
                        "uncertain"
                    ] += 1

                    s["gap_reported"] = True

                s["uncertain"] = True

                log(
                    "History gap: "
                    "model result uncertain"
                )

                s["cursor"] = b["t"]

            stop_hit = (
                b["l"] <= s["sl"]
                if buy else
                b["h"] >= s["sl"]
            )

            # Conservative SL-first rule.

            if stop_hit:

                be = s.get("be", False)

                if not s.get("uncertain"):

                    entry = s["entry"]

                    pnl = (
                        s["sl"]-entry
                    ) * (
                        1 if buy else -1
                    )

                    pnl *= (
                        len(s["remaining"])
                        * LOT
                        * CONTRACT
                    )

                    book_result(pnl)

                    key = (
                        "be_hits"
                        if be else
                        "sl_hits"
                    )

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
                    if buy else
                    b["l"] <= tp
                )

                if not hit:

                    break

                s["remaining"].pop(0)

                s["hits"] = (
                    s.get("hits", 0)+1
                )

                log(
                    f"Model TP{s['hits']}: "
                    f"{tp:.2f}"
                )

                if not s.get("uncertain"):

                    state["stats"][
                        "tp_hits"
                    ] += 1

                    amount = abs(
                        tp-s["entry"]
                    ) * LOT * CONTRACT

                    book_result(amount)

                if (
                    ENABLE_BREAKEVEN
                    and s["hits"] == 1
                    and "entry" in s
                    and not s.get("uncertain")
                ):

                    s["pending_be"] = True

            if s.get("pending_be"):

                s["sl"] = s["entry"]
                s["be"] = True
                s["pending_be"] = False

                log("Model SL moved to BE")

            s["cursor"] = b["t"]+300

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


# ==========================================
# SIGNAL EXPLANATION IN RUSSIAN
# ==========================================

def explanation(
    best, entry, e200, r1, t4, t1
):

    side = best["side"]

    buy = side == "BUY"

    direction = (
        "восходящее"
        if buy else
        "нисходящее"
    )

    parts = []

    if t4 == side and t1 == side:

        parts.append(
            f"H4 и H1 подтверждают "
            f"{direction} направление."
        )

    else:

        parts.append(
            "Сигнал против направления "
            "старших таймфреймов."
        )

    position = (
        "выше"
        if entry > e200
        else "ниже"
        if entry < e200
        else "на уровне"
    )

    parts.append(
        f"Цена {position} EMA200 M5. "
        f"RSI H1: {r1:.1f}."
    )

    mode = best["mode"]

    if mode == "LIQUIDITY SWEEP":

        parts.append(
            "Обнаружено снятие ликвидности "
            "с последующим BOS и ретестом."
        )

    elif mode == "TREND CONTINUATION":

        parts.append(
            "Вход на продолжение тренда "
            "после структурного ретеста."
        )

    elif mode == "MOMENTUM BREAKOUT":

        parts.append(
            "Импульсный пробой структуры "
            "подтвержден закрытием свечи."
        )

    else:

        parts.append(
            "Обнаружен разворотный сетап "
            "после снятия ликвидности."
        )

    if best["fvg"]:

        parts.append("Обнаружен FVG.")

    if best["ob"]:

        parts.append(
            "Подтвержден ретест Order Block."
        )

    if best["choch"]:

        parts.append("Обнаружен CHOCH.")

    parts.append(
        "SL расположен за структурой "
        "с запасом по ATR. "
        "TP рассчитаны по историческим "
        "рыночным уровням."
    )

    return " ".join(parts)


# ==========================================
# MAIN ANALYSIS
# ==========================================

def main():

    broker = NOW + timedelta(hours=2)

    minutes = (
        broker.hour*60
        + broker.minute
    )

    if (
        broker.weekday() >= 5
        or not 61 <= minutes < (
            1437
            if broker.weekday() == 4
            else 1438
        )
    ):

        log("Market closed")

        return

    m5 = candles("5min", 5)

    reconcile(m5)

    if state["active"]:

        log(
            "Active model signal: "
            "new entries blocked"
        )

        return

    if TS-state.get(
        "last_signal_ts", 0
    ) < COOLDOWN:

        log("Cooldown")

        return

    entry = round(
        m5[-1]["c"], 2
    )

    age = TS-m5[-1]["t"]-300

    log("Market data OK")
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

    log(f"H4: {t4}")
    log(f"H1: {t1}")

    ssl = sweep(m15, "BUY")
    bsl = sweep(m15, "SELL")

    log(
        "SSL sweep: "
        + mark(bool(ssl))
    )

    log(
        "BSL sweep: "
        + mark(bool(bsl))
    )

    if not t4 or t1 != t4:

        log("Waiting H4/H1")

        return

    e200 = ema(
        [x["c"] for x in m5],
        200
    )

    r1 = rsi(h1)
    r15 = rsi(m15)
    r5 = rsi(m5)

    k5, d5 = stochastic(m5)
    k15, d15 = stochastic(m15)

    log(f"EMA200: {e200:.2f}")

    log(
        f"RSI H1/M15/M5: "
        f"{r1:.1f}/{r15:.1f}/{r5:.1f}"
    )

    log(
        f"STOCH M5: {k5:.1f}/{d5:.1f}"
    )

    log(
        f"STOCH M15: {k15:.1f}/{d15:.1f}"
    )

    log(
        f"ATR M15: {atr(m15):.2f}"
    )

    candidates = []

    sides = [t4]

    if ENABLE_LIQUIDITY_REVERSAL:

        sides.append(
            "SELL"
            if t4 == "BUY"
            else "BUY"
        )

    for side in sides:

        buy = side == "BUY"

        reversal = side != t4

        swept = ssl if buy else bsl

        eo = (
            entry > e200
            if buy else
            entry < e200
        )

        ro = (
            r1 > 50
            if buy else
            r1 < 50
        )

        r15o = (
            45 <= r15 <= 75
            if buy else
            25 <= r15 <= 55
        )

        r5o = (
            45 <= r5 <= 80
            if buy else
            20 <= r5 <= 55
        )

        st = (
            k5 > d5 and k15 > d15
            if buy else
            k5 < d5 and k15 < d15
        )

        mo = (
            50 <= r15 <= 75
            and 55 <= r5 <= 70
            if buy else
            25 <= r15 <= 50
            and 30 <= r5 <= 45
        )

        ch = (
            choch(m15, side)
            or choch(m5, side)
        )

        log(f"Analysis side: {side}")
        log(f"CHOCH: {mark(ch)}")
        log(f"EMA filter: {mark(eo)}")
        log(f"Stochastic: {mark(st)}")

        setups = []

        # STRATEGY 1: LIQUIDITY SWEEP

        if reversal:

            if swept and ch and st:

                result = setup(
                    m5, side, swept
                )

                if result:

                    setups.append((
                        "LIQUIDITY REVERSAL",
                        result
                    ))

        else:

            if (
                ENABLE_LIQUIDITY_SWEEP
                and swept
            ):

                result = setup(
                    m5, side, swept
                )

                if result:

                    setups.append((
                        "LIQUIDITY SWEEP",
                        result
                    ))

            # STRATEGY 2: TREND CONTINUATION

            if (
                ENABLE_TREND_CONTINUATION
                and eo and ro and r15o
            ):

                result = setup(
                    m5, side
                )

                if result:

                    setups.append((
                        "TREND CONTINUATION",
                        result
                    ))

            # STRATEGY 3: MOMENTUM BREAKOUT

            if ENABLE_MOMENTUM_BREAKOUT:

                result = momentum(
                    m5,
                    side,
                    eo and ro and mo
                )

                if result:

                    setups.append((
                        "MOMENTUM BREAKOUT",
                        result
                    ))

        if not setups:

            log(
                f"{side}: no strategy setup"
            )

            continue

        targets = smart_targets(
            entry, side,
            m5, m15, h1, h4
        )

        if len(targets) != MAX_TARGETS:

            log(
                "Rejected: no valid "
                "5-target combination"
            )

            continue

        for i, target in enumerate(
            targets, 1
        ):

            log(
                f"TP{i}: {target['price']:.2f}"
                f" | {target['label']}"
                f" | Strength="
                f"{target['strength']}"
                f" | ${target['profit']:.2f}"
            )

        for mode, result in setups:

            mom = (
                mode == "MOMENTUM BREAKOUT"
            )

            score = 2 + sum([
                eo,
                ro,
                r15o,
                r5o,
                st,
                ch,
                result["fvg"],
                True if mom else result["ob"]
            ])

            if reversal:

                score = 2 + sum([
                    bool(swept),
                    ch,
                    st,
                    r5o,
                    result["fvg"],
                    result["ob"],
                    bool(targets),
                    True
                ])

            log(f"{mode}: {score}/10")

            if score < MIN_SCORE:

                log("Rejected: score")

                continue

            sid = datetime.fromtimestamp(
                m5[result["i"]]["t"],
                timezone.utc
            ).strftime(
                "%Y%m%d%H%M"
            ) + side

            sweep_id = None

            if mode in (
                "LIQUIDITY SWEEP",
                "LIQUIDITY REVERSAL"
            ):

                sweep_id = (
                    datetime.fromtimestamp(
                        swept["t"],
                        timezone.utc
                    ).strftime(
                        "%Y%m%d%H%M"
                    ) + side
                )

            if (
                sid in state["signals"]
                or sweep_id in state["signals"]
            ):

                log("Rejected: duplicate")

                continue

            if mode in (
                "LIQUIDITY SWEEP",
                "LIQUIDITY REVERSAL"
            ):

                structure = [
                    swept
                ] + m5[result["i"]:]

            elif mom:

                structure = m5[-3:]

            else:

                structure = m5[
                    max(0, result["i"]-6):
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

            distance = abs(entry-sl)

            lot = len(targets)*LOT

            risk = round(
                lot*distance*CONTRACT,
                2
            )

            profit = round(
                sum(
                    x["profit"]
                    for x in targets
                ),
                2
            )

            if risk <= 0:

                log("Rejected: invalid risk")

                continue

            if risk > MAX_RISK:

                log("Rejected: risk limit")

                continue

            if not (
                MIN_TARGET_PROFIT
                <= profit
                <= MAX_TARGET_PROFIT
            ):

                log("Rejected: profit range")

                continue

            # RR is informational only.

            rr = profit/risk

            log(f"Risk: ${risk:.2f}")
            log(f"Profit: ${profit:.2f}")
            log(f"RR: 1:{rr:.2f}")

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
                "sweep": bool(swept)
            })

    if not candidates:

        log("No valid setup")

        return

    best = max(
        candidates,
        key=lambda x: (
            x["score"],
            x["rr"]
        )
    )

    side = best["side"]

    icon = (
        "🟢"
        if side == "BUY"
        else "🔴"
    )

    local = NOW + timedelta(hours=5)

    reason = explanation(
        best,
        entry,
        e200,
        r1,
        t4,
        t1
    )

    # Check signal freshness again
    # before sending to Telegram.

    current_ts = datetime.now(
        timezone.utc
    ).timestamp()

    if (
        current_ts-m5[-1]["t"]-300
        > MAX_AGE
    ):

        log("Rejected: signal expired")

        return

    # ======================================
    # TELEGRAM SIGNAL FORMAT
    # ======================================

    lines = [
        "🏆 " + VERSION,
        "⚡ SMART MONEY PRO",
        "",
        f"{icon} {side} XAUUSD",
        f"🚀 ENTRY: {entry:.2f}",
        f"SL: {best['sl']:.2f}",
        "",
        "STRATEGY: " + best["mode"],
        ""
    ]

    for i, target in enumerate(
        best["targets"], 1
    ):

        tp = target["price"]

        profit = target["profit"]

        lines.append(
            f"TP{i}: {tp:.2f}"
            f" | {LOT:.2f} lot"
            f" | ${profit:.2f}"
        )

        lines.append(
            f"{target['label']}"
            f" | Strength: "
            f"{target['strength']}"
        )

    lines += [
        "",
        f"TOTAL LOT: "
        f"{len(best['targets'])*LOT:.2f}",

        f"🔴 RISK: ${best['risk']:.2f}",

        f"RISK %: "
        f"{best['risk']/BALANCE*100:.2f}%",

        f"🟢 ALL TP TARGET: "
        f"${best['profit']:.2f}",

        f"Weighted RR: "
        f"1:{best['rr']:.2f}",

        "",
        f"H4/H1: {t4}/{t1}",
        f"EMA200: {e200:.2f}",

        f"RSI H1: {r1:.1f}",
        f"RSI M15: {r15:.1f}",
        f"RSI M5: {r5:.1f}",

        f"STOCH M5: {k5:.1f}/{d5:.1f}",

        f"STOCH M15: "
        f"{k15:.1f}/{d15:.1f}",

        f"BSL SWEEP: {mark(bool(bsl))}",
        f"SSL SWEEP: {mark(bool(ssl))}",

        "BOS: YES",

        f"CHOCH: {mark(best['choch'])}",
        f"FVG: {mark(best['fvg'])}",
        f"ORDER BLOCK: {mark(best['ob'])}",

        f"SETUP SCORE: {best['score']}/10",

        "",
        "SMART TARGETS: YES",
        "STRUCTURE SL: YES",
        "PROFIT FILTER: $500-$700",
        "ANTI DUPLICATE: ON",
        "",
        "📋 ПРИЧИНА ВХОДА:",
        reason,
        ""
    ]

    if ENABLE_BREAKEVEN:

        lines += [
            "🛡 После TP1 перенести "
            "SL в безубыток.",
            "Перенести SL вручную в MT5.",
            ""
        ]

    lines += [
        local.strftime("%d.%m.%Y %H:%M")
        + " Астана",
        f"ID: {best['sid']}",
        "",
        "DEMO SIGNAL - Twelve Data",
        "Проверь цену и спред Vantage.",
        "Прибыль и риск расчетные."
    ]

    signal = {
        "id": best["sid"],
        "side": side,
        "entry": entry,
        "sl": best["sl"],
        "initial_sl": best["sl"],
        "risk": best["risk"],
        "initial_count": len(
            best["targets"]
        ),
        "remaining": [
            x["price"]
            for x in best["targets"]
        ],
        "cursor": (
            int(current_ts)//300+1
        )*300,
        "hits": 0,
        "be": False,
        "uncertain": False,
        "closed": False
    }

    # Save before sending to reduce
    # duplicate Telegram messages.

    state["active"].append(signal)

    state["signals"].append(
        best["sid"]
    )

    if best["sweep_id"]:

        state["signals"].append(
            best["sweep_id"]
        )

    state["signals"] = (
        state["signals"][-500:]
    )

    state["last_signal_ts"] = current_ts

    state["stats"]["signals"] += 1

    save()

    try:

        send("\n".join(lines))

    except Exception:

        signal["uncertain"] = True
        signal["delivery_uncertain"] = True

        state["stats"]["uncertain"] += 1

        save()

        raise

    log("Signal sent")


# ==========================================
# HEARTBEAT / STATISTICS
# ==========================================

def heartbeat():

    hour = NOW.strftime(
        "%Y-%m-%d-%H"
    )

    if state.get("heartbeat") == hour:

        return

    stats = state["stats"]

    net = (
        stats["profit"]
        - stats["loss"]
    )

    local = NOW + timedelta(hours=5)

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
        local.strftime("%d.%m.%Y %H:%M")
        + " Астана",
        "",
        diagnostics,
        "",
        "📊 MODEL STATISTICS",
        f"Signals: {stats['signals']}",
        f"Closed: {stats['closed']}",
        f"TP hits: {stats['tp_hits']}",
        f"SL hits: {stats['sl_hits']}",
        f"BE hits: {stats['be_hits']}",
        f"Uncertain: {stats['uncertain']}",
        f"Gross profit: ${stats['profit']:.2f}",
        f"Gross loss: ${stats['loss']:.2f}",
        f"Model net: ${net:.2f}",
        "",
        f"API: {state.get('requests', 0)}"
        f"/{API_LIMIT}",
        "",
        "TARGET PROFIT: $500-$700",
        "MAX RISK: $375",
        "DEMO SIGNALS",
        "Statistics are simulated"
    ]

    send("\n".join(lines))

    state["heartbeat"] = hour

    save()


# ==========================================
# START / ERROR HANDLING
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

        hour = NOW.strftime(
            "%Y-%m-%d-%H"
        )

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
