
import os
import json
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone, timedelta

# ==========================================
# GOLD XAU PRO V8
# MOMENTUM PRO
# ==========================================

VERSION = "GOLD XAU PRO V8"

BALANCE = 2000
CONTRACT = 100
FIXED_LOT = 0.03
MAX_RISK = 500

RR = [0.5, 1.0, 2.0, 3.0, 3.5]

MIN_SCORE = 7
API_LIMIT = 800
SWEEP_LOOKBACK = 8

MOMENTUM_ATR = 1.0
MOMENTUM_BODY = 0.70
MAX_IMPULSE_ATR = 2.5
MAX_BREAKOUT_DISTANCE = 1.5
MOMENTUM_MAX_AGE = 420

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API_KEY = os.environ["TWELVE_DATA_API_KEY"]

NOW = datetime.now(timezone.utc)
STATE = Path("signal_state.json")

try:
    state = json.loads(STATE.read_text())
    if not isinstance(state, dict):
        state = {}
except (OSError, ValueError):
    state = {}

state.setdefault("cache", {})
state.setdefault("signals", [])

day = NOW.strftime("%Y-%m-%d")

if state.get("day") != day:
    state["day"] = day
    state["requests"] = 0

report = []


# ==========================================
# STATE / TELEGRAM
# ==========================================

def save():
    temp = STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(state))
    temp.replace(STATE)


def log(message):
    print(message)
    report.append(str(message))


def mark(value):
    return "YES" if value else "NO"


def send(message):
    url = (
        f"https://api.telegram.org/"
        f"bot{TOKEN}/sendMessage"
    )

    data = json.dumps({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json"
        }
    )

    with urllib.request.urlopen(
        req, timeout=30
    ) as r:
        result = json.load(r)

    if not result.get("ok"):
        raise RuntimeError("Telegram error")


def heartbeat():
    hour = NOW.strftime("%Y-%m-%d-%H")

    if state.get("heartbeat") == hour:
        return

    local = NOW + timedelta(hours=5)

    lines = [
        VERSION,
        "🟢 Проверка работы бота",
        "",
        local.strftime("%d.%m.%Y %H:%M")
        + " Астана",
        "",
        *report,
        "",
        f"API: {state.get('requests', 0)}/{API_LIMIT}",
        "Режим: DEMO SIGNALS"
    ]

    send("\n".join(lines))

    state["heartbeat"] = hour
    save()


# ==========================================
# MARKET DATA
# ==========================================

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

        state["requests"] = (
            state.get("requests", 0) + 1
        )

        save()

        url = (
            "https://api.twelvedata.com/time_series?"
            + params
        )

        with urllib.request.urlopen(
            url, timeout=30
        ) as r:
            data = json.load(r)

        if "values" not in data:
            raise RuntimeError("Market data unavailable")

        rows = []

        for v in reversed(data["values"]):

            dt = datetime.fromisoformat(
                v["datetime"]
            )

            if dt.tzinfo is None:
                dt = dt.replace(
                    tzinfo=timezone.utc
                )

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
        raise RuntimeError(
            "Stale market data: " + interval
        )

    return rows


# ==========================================
# INDICATORS
# ==========================================

def ema(values, period):
    result = sum(values[:period]) / period
    k = 2 / (period + 1)

    for value in values[period:]:
        result = (
            value * k
            + result * (1 - k)
        )

    return result


def rsi(rows, period=14):
    c = [x["c"] for x in rows]

    changes = [
        b - a for a, b in zip(c, c[1:])
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    g = sum(gains[:period]) / period
    l = sum(losses[:period]) / period

    for a, b in zip(
        gains[period:],
        losses[period:]
    ):
        g = (g * (period - 1) + a) / period
        l = (l * (period - 1) + b) / period

    if l == 0:
        return 100 if g else 50

    return 100 - 100 / (1 + g / l)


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
            100 * (rows[i]["c"] - lo) / (hi - lo)
            if hi > lo else 50
        )

    k = [
        sum(raw[i-2:i+1]) / 3
        for i in range(2, len(raw))
    ]

    d = sum(k[-3:]) / 3

    return k[-1], d


# ==========================================
# TREND H4 / H1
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
# LIQUIDITY SWEEP
# ==========================================

def sweep(rows, side):
    for i in range(
        len(rows) - 1,
        len(rows) - SWEEP_LOOKBACK - 1,
        -1
    ):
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


# ==========================================
# CHOCH
# ==========================================

def pivots(rows):
    highs = []
    lows = []

    for i in range(2, len(rows) - 2):

        others = (
            rows[i-2:i]
            + rows[i+1:i+3]
        )

        if all(
            rows[i]["h"] > x["h"]
            for x in others
        ):
            highs.append(rows[i]["h"])

        if all(
            rows[i]["l"] < x["l"]
            for x in others
        ):
            lows.append(rows[i]["l"])

    return highs, lows


def choch(rows, side):
    for i in range(
        len(rows) - 8,
        len(rows)
    ):
        highs, lows = pivots(rows[i-40:i])

        if len(highs) < 2 or len(lows) < 2:
            continue

        a = rows[i-1]
        b = rows[i]

        if side == "BUY":
            if (
                highs[-1] < highs[-2]
                and lows[-1] < lows[-2]
                and a["c"] <= highs[-1] < b["c"]
            ):
                return True

        else:
            if (
                highs[-1] > highs[-2]
                and lows[-1] > lows[-2]
                and a["c"] >= lows[-1] > b["c"]
            ):
                return True

    return False


# ==========================================
# BOS
# ==========================================

def bos_at(rows, i, side):
    previous = rows[i-6:i]

    if len(previous) < 6:
        return False

    b = rows[i]

    if side == "BUY":
        level = max(
            x["h"] for x in previous
        )

        return b["c"] > level

    level = min(
        x["l"] for x in previous
    )

    return b["c"] < level


# ==========================================
# RETEST FVG / ORDER BLOCK
# ==========================================

def retest(rows, i, lo, hi, side):
    last = rows[-1]

    if lo >= hi:
        return False

    touched = (
        last["l"] <= hi
        and last["h"] >= lo
    )

    if not touched:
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
# SMC SETUP
# ==========================================

def setup(rows, side, swept=None):
    bos_found = False

    for i in range(
        len(rows) - 2,
        len(rows) - 10,
        -1
    ):
        b = rows[i]

        if swept is not None:
            if b["t"] < swept["t"] + 900:
                continue

        if not bos_at(rows, i, side):
            continue

        bos_found = True
        previous = rows[i-6:i]

        fvg = False
        ob = False

        if side == "BUY":

            lo = rows[i-2]["h"]
            hi = b["l"]

            fvg = retest(
                rows, i, lo, hi, side
            )

            for x in reversed(previous):
                if x["c"] < x["o"]:
                    ob = retest(
                        rows,
                        i,
                        x["l"],
                        x["h"],
                        side
                    )
                    break

        else:

            lo = b["h"]
            hi = rows[i-2]["l"]

            fvg = retest(
                rows, i, lo, hi, side
            )

            for x in reversed(previous):
                if x["c"] > x["o"]:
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
                "fvg": fvg,
                "ob": ob,
                "bos_time": b["t"],
                "bos_index": i
            }, True

    return None, bos_found


# ==========================================
# MOMENTUM BREAKOUT
# ==========================================

def momentum(rows, side, filters_ok):

    i = len(rows) - 1
    b = rows[i]

    previous = rows[i-6:i]

    a5 = atr(rows[:-1])

    if a5 <= 0:
        log("Momentum ATR: INVALID")
        return None

    body = abs(b["c"] - b["o"])
    candle_range = b["h"] - b["l"]

    body_ratio = (
        body / candle_range
        if candle_range > 0 else 0
    )

    body_atr = body / a5

    bos_ok = bos_at(rows, i, side)

    if side == "BUY":

        level = max(
            x["h"] for x in previous
        )

        direction_ok = b["c"] > b["o"]

        breakout_distance = (
            b["c"] - level
        )

        fvg = b["l"] > rows[i-2]["h"]

    else:

        level = min(
            x["l"] for x in previous
        )

        direction_ok = b["c"] < b["o"]

        breakout_distance = (
            level - b["c"]
        )

        fvg = b["h"] < rows[i-2]["l"]

    impulse_ok = (
        MOMENTUM_ATR <= body_atr
        <= MAX_IMPULSE_ATR
    )

    body_ok = (
        body_ratio >= MOMENTUM_BODY
    )

    distance_ok = (
        0 < breakout_distance
        <= MAX_BREAKOUT_DISTANCE * a5
    )

    age = (
        NOW.timestamp()
        - b["t"]
        - 300
    )

    fresh_ok = (
        0 <= age <= MOMENTUM_MAX_AGE
    )

    log(f"Momentum BOS: {mark(bos_ok)}")

    log(
        f"Impulse ATR: {body_atr:.2f} "
        + mark(impulse_ok)
    )

    log(
        f"Impulse body: {body_ratio*100:.0f}% "
        + mark(body_ok)
    )

    log(
        "Breakout distance: "
        + mark(distance_ok)
    )

    log(
        "Momentum freshness: "
        + mark(fresh_ok)
    )

    log(
        "Momentum filters: "
        + mark(filters_ok)
    )

    if not all([
        filters_ok,
        bos_ok,
        direction_ok,
        impulse_ok,
        body_ok,
        distance_ok,
        fresh_ok
    ]):
        return None

    return {
        "fvg": fvg,
        "ob": False,
        "bos_time": b["t"],
        "bos_index": i,
        "impulse": True
    }


# ==========================================
# MAIN ANALYSIS
# ==========================================

def main():

    # Approximate broker schedule
    broker = NOW + timedelta(hours=2)

    minutes = (
        broker.hour * 60
        + broker.minute
    )

    close = (
        1437
        if broker.weekday() == 4
        else 1438
    )

    if (
        broker.weekday() >= 5
        or not 61 <= minutes < close
    ):
        log("Рынок закрыт по расписанию")
        return

    m5 = candles("5min", 5)
    m15 = candles("15min", 15)
    h1 = candles("1h", 60)
    h4 = candles("4h", 240)

    log("Market data OK")

    entry = round(m5[-1]["c"], 2)

    t4 = trend(h4)
    t1 = trend(h1)

    log(f"XAUUSD: {entry:.2f}")
    log(f"H4: {t4 or 'FLAT'}")
    log(f"H1: {t1 or 'FLAT'}")

    side = t4

    if not side or t1 != side:
        log("Ожидание совпадения H4/H1")
        return

    # ======================================
    # INDICATORS
    # ======================================

    e200 = ema(
        [x["c"] for x in m5],
        200
    )

    r1 = rsi(h1)
    r15 = rsi(m15)
    r5 = rsi(m5)

    k5, d5 = stochastic(m5)
    k15, d15 = stochastic(m15)

    if side == "BUY":

        ema_ok = entry > e200

        r1_ok = r1 > 50
        r15_ok = 45 <= r15 <= 75
        r5_ok = 45 <= r5 <= 80

        stoch = (
            k5 > d5
            and k15 > d15
        )

        momentum_rsi = (
            50 <= r15 <= 75
            and 55 <= r5 <= 80
        )

    else:

        ema_ok = entry < e200

        r1_ok = r1 < 50
        r15_ok = 25 <= r15 <= 55
        r5_ok = 20 <= r5 <= 55

        stoch = (
            k5 < d5
            and k15 < d15
        )

        momentum_rsi = (
            25 <= r15 <= 50
            and 20 <= r5 <= 45
        )

    log(
        f"EMA200: {e200:.2f} "
        + mark(ema_ok)
    )

    log(
        f"RSI H1: {r1:.1f} "
        + mark(r1_ok)
    )

    log(
        f"RSI M15: {r15:.1f} "
        + mark(r15_ok)
    )

    log(
        f"RSI M5: {r5:.1f} "
        + mark(r5_ok)
    )

    log(f"STOCH: {mark(stoch)}")

    # ======================================
    # STRATEGY 1: LIQUIDITY SWEEP
    # ======================================

    swept = sweep(m15, side)

    log(
        "Liquidity sweep: "
        + mark(bool(swept))
    )

    liquidity_side = (
        "SSL — снизу"
        if side == "BUY"
        else "BSL — сверху"
    )

    log(f"Liquidity side: {liquidity_side}")

    sweep_result = None
    sweep_bos = False

    if swept:
        sweep_result, sweep_bos = setup(
            m5, side, swept
        )

    log(f"Sweep BOS: {mark(sweep_bos)}")

    log(
        "Sweep Retest: "
        + mark(bool(sweep_result))
    )

    # ======================================
    # STRATEGY 2: TREND CONTINUATION
    # ======================================

    trend_result = None
    trend_bos = False

    continuation_ok = (
        ema_ok
        and r1_ok
        and r15_ok
    )

    if continuation_ok:

        trend_result, trend_bos = setup(
            m5, side
        )

    log(f"Trend BOS: {mark(trend_bos)}")

    log(
        "Trend Retest: "
        + mark(bool(trend_result))
    )

    # ======================================
    # STRATEGY 3: MOMENTUM BREAKOUT
    # ======================================

    momentum_filters = (
        ema_ok
        and r1_ok
        and momentum_rsi
    )

    momentum_result = momentum(
        m5,
        side,
        momentum_filters
    )

    log(
        "Momentum setup: "
        + mark(bool(momentum_result))
    )

    # ======================================
    # CANDIDATES
    # ======================================

    candidates = []

    if sweep_result:
        candidates.append((
            "LIQUIDITY SWEEP",
            sweep_result
        ))

    if trend_result:
        candidates.append((
            "TREND CONTINUATION",
            trend_result
        ))

    if momentum_result:
        candidates.append((
            "MOMENTUM BREAKOUT",
            momentum_result
        ))

    if not candidates:
        log("Ожидание торгового сетапа")
        return

    # ======================================
    # CHOCH / ATR
    # ======================================

    ch = (
        choch(m15, side)
        or choch(m5, side)
    )

    a = atr(m15)

    if a <= 0:
        log("Invalid ATR")
        return

    # ======================================
    # SCORE / SIGNAL SELECTION
    # ======================================

    for mode, result in candidates:

        fvg = result["fvg"]
        ob = result["ob"]

        if mode == "MOMENTUM BREAKOUT":

            score = 2 + sum([
                ema_ok,
                r1_ok,
                r15_ok,
                r5_ok,
                stoch,
                ch,
                fvg,
                result["impulse"]
            ])

        else:

            score = 2 + sum([
                ema_ok,
                r1_ok,
                r15_ok,
                r5_ok,
                stoch,
                ch,
                fvg,
                ob
            ])

        log(f"Strategy: {mode}")
        log("BOS: YES")

        if mode == "MOMENTUM BREAKOUT":
            log("Retest: NOT REQUIRED")
        else:
            log("Retest: YES")

        log(f"CHOCH: {mark(ch)}")
        log(f"FVG: {mark(fvg)}")
        log(f"ORDER BLOCK: {mark(ob)}")
        log(f"SCORE: {score}/10")

        if score < MIN_SCORE:
            log("Недостаточная оценка сигнала")
            continue

        # ==================================
        # STOP LOSS
        # ==================================

        if mode == "LIQUIDITY SWEEP":

            stop_low = swept["l"]
            stop_high = swept["h"]

        elif mode == "MOMENTUM BREAKOUT":

            structure = m5[-3:]

            stop_low = min(
                x["l"] for x in structure
            )

            stop_high = max(
                x["h"] for x in structure
            )

        else:

            start = max(
                0,
                result["bos_index"] - 6
            )

            structure = m5[start:]

            stop_low = min(
                x["l"] for x in structure
            )

            stop_high = max(
                x["h"] for x in structure
            )

        if side == "BUY":

            sl = round(
                stop_low - 0.5 * a,
                2
            )

            distance = round(
                entry - sl,
                2
            )

            direction = 1

        else:

            sl = round(
                stop_high + 0.5 * a,
                2
            )

            distance = round(
                sl - entry,
                2
            )

            direction = -1

        log(f"ATR M15: {a:.2f}")
        log(f"SL distance: {distance:.2f}")

        if mode == "MOMENTUM BREAKOUT":
            min_stop = 1.0 * a
            max_stop = 3.5 * a

        else:
            min_stop = 1.5 * a
            max_stop = 4.0 * a

        if (
            distance <= 0
            or not min_stop <= distance <= max_stop
        ):
            log("Invalid stop distance")
            continue

        # ==================================
        # RISK
        # ==================================

        part = FIXED_LOT
        lot = round(part * 5, 2)

        risk = round(
            lot * distance * CONTRACT,
            2
        )

        risk_percent = (
            risk / BALANCE * 100
        )

        log(f"Risk: ${risk:.2f}")

        if risk > MAX_RISK:
            log("Risk exceeds $500")
            continue

        # ==================================
        # TAKE PROFITS
        # ==================================

        targets = [
            round(
                entry
                + direction * distance * r,
                2
            )
            for r in RR
        ]

        profit = sum(
            abs(tp - entry)
            * part
            * CONTRACT
            for tp in targets
        )

        # ==================================
        # DUPLICATE PROTECTION
        # ==================================

        signal_id = (
            datetime.fromtimestamp(
                result["bos_time"],
                timezone.utc
            ).strftime("%Y%m%d%H%M")
            + side
        )

        sweep_id = None

        if mode == "LIQUIDITY SWEEP":

            sweep_id = (
                datetime.fromtimestamp(
                    swept["t"],
                    timezone.utc
                ).strftime("%Y%m%d%H%M")
                + side
            )

        if (
            signal_id in state["signals"]
            or (
                sweep_id is not None
                and sweep_id in state["signals"]
            )
        ):
            log("Duplicate signal")
            continue

        # ==================================
        # TELEGRAM SIGNAL
        # ==================================

        icon = (
            "🟢"
            if side == "BUY"
            else "🔴"
        )

        local = NOW + timedelta(hours=5)

        lines = [
            "🏆 " + VERSION,
            "⚡ MOMENTUM PRO",
            "",
            f"{icon} {side} XAUUSD",
            f"🚀 ENTRY: {entry:.2f}",
            f"SL: {sl:.2f}",
            "",
            f"STRATEGY: {mode}",
            ""
        ]

        for i, tp in enumerate(targets, 1):

            p = (
                abs(tp - entry)
                * part
                * CONTRACT
            )

            lines.append(
                f"TP{i}: {tp:.2f}"
                f" | {part:.2f} lot"
                f" | ${p:.2f}"
            )

        lines += [
            "",
            f"TOTAL LOT: {lot:.2f}",
            f"RISK: ${risk:.2f}",
            f"RISK %: {risk_percent:.1f}%",
            f"ALL TP TARGET: ${profit:.2f}",
            f"Weighted RR: 1:{profit/risk:.2f}",
            "",
            f"H4/H1: {side}",
            f"EMA200: {e200:.2f}",
            f"RSI H1: {r1:.1f}",
            f"RSI M15: {r15:.1f}",
            f"RSI M5: {r5:.1f}",
            f"STOCH M5: {k5:.1f}/{d5:.1f}",
            f"STOCH M15: {k15:.1f}/{d15:.1f}",
            f"LIQUIDITY SWEEP: {mark(bool(swept))}",
            "BOS: YES",
            f"CHOCH: {mark(ch)}",
            f"FVG: {mark(fvg)}",
            f"ORDER BLOCK: {mark(ob)}",
            f"SETUP SCORE: {score}/10"
        ]

        if mode == "MOMENTUM BREAKOUT":

            lines += [
                "MOMENTUM: YES",
                "RETEST: NOT REQUIRED"
            ]

        else:

            lines.append("RETEST: YES")

        lines += [
            "",
            "🛡 MOVE SL TO BE AFTER TP1",
            "Перенести SL вручную",
            "",
            local.strftime("%d.%m.%Y %H:%M")
            + " Астана",
            f"ID: {signal_id}",
            "",
            "DEMO SIGNAL - Twelve Data",
            "Check Vantage price and spread"
        ]

        send("\n".join(lines))

        state["signals"].append(signal_id)

        if sweep_id and sweep_id != signal_id:
            state["signals"].append(sweep_id)

        state["signals"] = (
            state["signals"][-500:]
        )

        save()

        log("Signal sent: " + signal_id)

        return

    log("Нет сетапа, прошедшего все фильтры")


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
