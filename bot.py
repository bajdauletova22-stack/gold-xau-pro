"""GOLD XAU PRO V15.0 | Python 3.9+ | Только Telegram DEMO.
python bot.py --once          один проход для планировщика
python bot.py --loop          самостоятельный запуск
python bot.py --once --dry    API без Telegram
python bot.py --test          без сети и записи состояния
Переменные V14: TWELVE_DATA_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
Запускайте одну копию. Журнал и состояние рядом со скриптом.
"""

import argparse, json, logging, math, os, time
from datetime import datetime, timezone, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent
DB = ROOT / "gold15_state.json"

UTC = timezone.utc
ASTANA = timezone(timedelta(hours=5))

TF = {
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240
}

BALANCE = 10000
CONTRACT = 100
LOT_STEP = 0.01

MAX_RISK = BALANCE * 0.01

MIN_SCORE = 4
MIN_RR = 2.0
MAX_DAY = 3
COOLDOWN = 30

API_MINUTE_LIMIT = 6
API_DAILY_LIMIT = 700

log = logging.getLogger("gold15")


class Skip(Exception):
    pass


def now():
    return datetime.now(UTC)


def save(s):
    tmp = DB.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(s, allow_nan=False),
        encoding="utf8"
    )
    tmp.replace(DB)


# ==========================================
# API PROTECTION
# ==========================================

def reserve(s, t):
    day = t.date().isoformat()
    ts = t.timestamp()

    if s.get("utc") != day:
        s.update(utc=day, used=0)

    recent = [
        v for v in s.get("calls", [])
        if ts - v < 60
    ]

    if ts < s.get("blocked", 0):
        raise Skip("пауза API после 429")

    if (
        len(recent) >= API_MINUTE_LIMIT
        or s["used"] >= API_DAILY_LIMIT
    ):
        raise Skip("лимит API за минуту или сутки")

    s.update(
        calls=recent + [ts],
        used=s["used"] + 1
    )


def api(s, route, interval):
    reserve(s, now())
    save(s)

    args = dict(
        symbol="XAU/USD",
        interval=interval,
        timezone="UTC",
        apikey=os.environ["TWELVE_DATA_API_KEY"],
    )

    if route == "time_series":
        args["outputsize"] = 300

    try:
        with urlopen(
            "https://api.twelvedata.com/"
            + route + "?" + urlencode(args),
            timeout=15
        ) as r:
            obj = json.load(r)

    except HTTPError as e:
        obj = {
            "code": e.code,
            "status": "error"
        }

    if str(obj.get("code")) == "429":
        s["blocked"] = time.time() + 300
        save(s)
        raise Skip("API 429, пауза 5 минут")

    if obj.get("status") == "error":
        raise Skip(
            "Twelve Data "
            + route + " "
            + interval + " код "
            + str(obj.get("code"))
        )

    return obj


# ==========================================
# MARKET DATA
# ==========================================

def candles(s, tf, t):
    n = TF[tf]
    step = timedelta(minutes=n)
    saved = s.get(tf, [])

    if (
        saved
        and 0 <= t.timestamp()
        - saved[-1][0] - 60 * n < 60 * n
    ):
        return saved

    rows = api(
        s,
        "time_series",
        str(n) + "min" if n < 60
        else str(n // 60) + "h"
    )

    out = {}

    for r in rows.get("values", []):
        dt = datetime.fromisoformat(
            r["datetime"].replace("Z", "+00:00")
        )

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)

        if dt + step > t:
            continue

        o, h, l, c = [
            float(r[x])
            for x in (
                "open",
                "high",
                "low",
                "close"
            )
        ]

        if (
            not all(
                math.isfinite(v)
                for v in (o, h, l, c)
            )
            or not 0 < l <= min(o, c)
            <= max(o, c) <= h
        ):
            raise Skip(tf + " неверная свеча")

        out[dt.timestamp()] = [
            dt.timestamp(), o, h, l, c
        ]

    bars = [
        out[k] for k in sorted(out)
    ]

    if (
        len(bars) < 205
        or t.timestamp() - bars[-1][0]
        >= 120 * n
    ):
        raise Skip(
            tf + " нет свежих закрытых свечей"
        )

    s[tf] = bars
    save(s)

    return bars


def quote(obj, t):
    if (
        not obj.get("close")
        or not obj.get("timestamp")
    ):
        raise Skip("нет котировки")

    p = float(obj["close"])
    stamp = int(obj["timestamp"])

    if str(
        obj.get("is_market_open")
    ).lower() == "false":
        raise Skip("рынок закрыт")

    if (
        not math.isfinite(p)
        or p <= 0
        or not -10 <= t.timestamp()
        - stamp <= 120
    ):
        raise Skip(
            "устаревшая или неверная котировка"
        )

    return round(p, 2), stamp


# ==========================================
# INDICATORS
# ==========================================

def smooth(seq, n=14, ema=False):
    x = sum(seq[:n]) / n

    alpha = (
        2 / (n + 1)
        if ema else 1 / n
    )

    yield x

    for v in seq[n:]:
        x += alpha * (v - x)
        yield x


def frame(b):
    v = [x[4] for x in b]

    tr, up, dn, delta = [], [], [], []

    for x, y in zip(b, b[1:]):
        tr.append(
            max(y[2], x[4])
            - min(y[3], x[4])
        )

        u = y[2] - x[2]
        d = x[3] - y[3]

        up.append(
            u if u > max(0, d) else 0
        )

        dn.append(
            d if d > max(0, u) else 0
        )

        delta.append(y[4] - x[4])

    dx = []

    for a, u, d in zip(
        smooth(tr),
        smooth(up),
        smooth(dn)
    ):
        dx.append(
            100 * abs(u - d) / (u + d)
            if u + d else 0
        )

    if a <= 0:
        raise Skip("ATR равен нулю")

    gain = list(
        smooth([max(0, x) for x in delta])
    )[-1]

    loss = list(
        smooth([max(0, -x) for x in delta])
    )[-1]

    e, f, g = [
        list(smooth(v, n, True))[-1]
        for n in (20, 50, 200)
    ]

    return dict(
        atr=a,
        ema=e,
        trend=(f > g) - (f < g),
        mom=100 * (v[-1] / v[-13] - 1),
        adx=list(smooth(dx))[-1],
        plus=100 * u / a,
        minus=100 * d / a,
        rsi=(
            100 * gain / (gain + loss)
            if gain + loss else 50
        ),
    )


# ==========================================
# SUPPORT AND RESISTANCE
# ==========================================

def pivots(b, d, n=5):
    k = 2 if d == 1 else 3

    return [
        b[i][k]
        for i in range(n, len(b) - n)
        if all(
            d * (b[i][k] - b[j][k]) > 0
            for j in range(i - n, i + n + 1)
            if j != i
        )
    ]


# ==========================================
# ORDER BLOCK / FVG / IFVG
# ==========================================

def zones(b, a):
    z = []

    for i in range(
        max(5, len(b) - 100),
        len(b)
    ):
        _, o, h, l, p = b[i]

        keep = []

        for d, lo, hi, name, j in z:
            broken = (
                p < lo if d == 1
                else p > hi
            )

            if broken:
                if name == "FVG":
                    keep.append(
                        (-d, lo, hi, "IFVG", i)
                    )

            elif (
                name != "FVG"
                or (
                    l > lo if d == 1
                    else h < hi
                )
            ):
                keep.append(
                    (d, lo, hi, name, j)
                )

        z = keep

        if l - b[i - 2][2] >= 0.35 * a:
            z.append(
                (1, b[i - 2][2], l, "FVG", i)
            )

        if b[i - 2][3] - h >= 0.35 * a:
            z.append(
                (-1, h, b[i - 2][3], "FVG", i)
            )

        d = 1 if p > o else -1

        if (
            abs(p - o) >= a
            and d * p > max(
                d * x[2 if d == 1 else 3]
                for x in b[i - 5:i]
            )
        ):
            for x in reversed(b[i - 5:i]):
                if d * (x[4] - x[1]) < 0:
                    if (
                        x[3] <= p <= x[2]
                        or d * (p - x[4]) > 0
                    ):
                        z.append(
                            (d, x[3], x[2], "OB", i)
                        )
                    break

    return z


# ==========================================
# LIQUIDITY SWEEP
# ==========================================

def sweep(b, d, a):
    k = 3 if d == 1 else 2

    for i in range(len(b) - 3, len(b)):
        edge = min(
            d * x[k] for x in b[i - 20:i]
        )

        if (
            d * b[i][k] < edge - 0.05 * a
            and min(
                d * x[4] for x in b[i:]
            ) > edge
        ):
            return True

    return False


# ==========================================
# BREAKOUT AND RETEST
# ==========================================

def retest(b, d, a, level=None, start=0):
    for i in range(
        len(b) - 6,
        len(b) - 1
    ):
        if b[i][0] < start:
            continue

        ref = (
            level
            if level is not None
            else max(
                d * x[2 if d == 1 else 3]
                for x in b[i - 20:i]
            ) * d
        )

        if (
            d * (b[i - 1][4] - ref) <= 0
            and d * (b[i][4] - ref) > 0.1 * a
            and min(
                d * (x[4] - ref)
                for x in b[i + 1:]
            ) >= -0.15 * a
            and 0.05 * a
            <= d * (b[-1][4] - ref)
            <= 1.5 * a
            and abs(
                b[-1][3 if d == 1 else 2]
                - ref
            ) <= 0.35 * a
        ):
            return True

    return False


# ==========================================
# SESSION ORB
# ==========================================

def orb(b, d, a, t):
    start = t.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    ).timestamp()

    if not 6 <= t.hour < 16:
        return False

    rows = [
        x for x in b
        if start <= x[0] < start + 21600
    ]

    if [x[0] for x in rows] != [
        start + 900 * i for i in range(24)
    ]:
        return False

    edge = max(
        d * x[2 if d == 1 else 3]
        for x in rows
    ) * d

    return retest(
        b, d, a, edge, start + 21600
    )


# ==========================================
# STRATEGIES AND SCORE
# ==========================================

def setup(data, f, z, t):
    b = data["M15"]

    m, r, h, q = [f[k] for k in TF]

    a = m["atr"]

    _, o, high, low, p = b[-1]

    d = 1 if p > o else -1

    if (
        abs(p -
