import argparse, json, logging, math, os, time
from datetime import datetime, timezone, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'gold15_state.json'
UTC = timezone.utc
ASTANA = timezone(timedelta(hours=5))

TF = {'M15': 15, 'M30': 30, 'H1': 60, 'H4': 240}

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

log = logging.getLogger('gold15')


class Skip(Exception):
    pass


def now():
    return datetime.now(UTC)


def save(s):
    tmp = DB.with_suffix('.tmp')
    tmp.write_text(json.dumps(s, allow_nan=False), encoding='utf8')
    tmp.replace(DB)


def reserve(s, t):
    day = t.date().isoformat()
    ts = t.timestamp()

    if s.get('utc') != day:
        s.update(utc=day, used=0)

    recent = [v for v in s.get('calls', []) if ts - v < 60]

    if ts < s.get('blocked', 0):
        raise Skip('пауза API после 429')

    if len(recent) >= API_MINUTE_LIMIT or s['used'] >= API_DAILY_LIMIT:
        raise Skip('лимит API за минуту или сутки')

    s.update(calls=recent + [ts], used=s['used'] + 1)


def api(s, route, interval):
    reserve(s, now())
    save(s)

    args = dict(
        symbol='XAU/USD',
        interval=interval,
        timezone='UTC',
        apikey=os.environ['TWELVE_DATA_API_KEY']
    )

    if route == 'time_series':
        args['outputsize'] = 300

    try:
        with urlopen(
            'https://api.twelvedata.com/' + route + '?' + urlencode(args),
            timeout=15
        ) as r:
            obj = json.load(r)

    except HTTPError as e:
        obj = {'code': e.code, 'status': 'error'}

    if str(obj.get('code')) == '429':
        s['blocked'] = time.time() + 300
        save(s)
        raise Skip('API 429, пауза 5 минут')

    if obj.get('status') == 'error':
        raise Skip(
            'Twelve Data ' + route + ' ' +
            interval + ' код ' + str(obj.get('code'))
        )

    return obj


def candles(s, tf, t):
    n = TF[tf]
    step = timedelta(minutes=n)
    saved = s.get(tf, [])

    if saved and 0 <= t.timestamp() - saved[-1][0] - 60 * n < 60 * n:
        return saved

    rows = api(
        s,
        'time_series',
        str(n) + 'min' if n < 60 else str(n // 60) + 'h'
    )

    out = {}

    for r in rows.get('values', []):
        dt = datetime.fromisoformat(
            r['datetime'].replace('Z', '+00:00')
        )

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)

        if dt + step > t:
            continue

        o, h, l, c = [
            float(r[x]) for x in ('open', 'high', 'low', 'close')
        ]

        if (
            not all(math.isfinite(v) for v in (o, h, l, c))
            or not 0 < l <= min(o, c) <= max(o, c) <= h
        ):
            raise Skip(tf + ' неверная свеча')

        out[dt.timestamp()] = [dt.timestamp(), o, h, l, c]

    bars = [out[k] for k in sorted(out)]

    if len(bars) < 205 or t.timestamp() - bars[-1][0] >= 120 * n:
        raise Skip(tf + ' нет свежих закрытых свечей')

    s[tf] = bars
    save(s)

    return bars


def quote(obj, t):
    if not obj.get('close') or not obj.get('timestamp'):
        raise Skip('нет котировки')

    p = float(obj['close'])
    stamp = int(obj['timestamp'])

    if str(obj.get('is_market_open')).lower() == 'false':
        raise Skip('рынок закрыт')

    if (
        not math.isfinite(p)
        or p <= 0
        or not -10 <= t.timestamp() - stamp <= 120
    ):
        raise Skip('устаревшая или неверная котировка')

    return round(p, 2), stamp


def smooth(seq, n=14, ema=False):
    x = sum(seq[:n]) / n
    alpha = 2 / (n + 1) if ema else 1 / n

    yield x

    for v in seq[n:]:
        x += alpha * (v - x)
        yield x


def frame(b):
    v = [x[4] for x in b]
    tr, up, dn, delta = [], [], [], []

    for x, y in zip(b, b[1:]):
        tr.append(max(y[2], x[4]) - min(y[3], x[4]))

        u, d = y[2] - x[2], x[3] - y[3]

        up.append(u if u > max(0, d) else 0)
        dn.append(d if d > max(0, u) else 0)
        delta.append(y[4] - x[4])

    dx = []

    for a, u, d in zip(smooth(tr), smooth(up), smooth(dn)):
        dx.append(
            100 * abs(u - d) / (u + d) if u + d else 0
        )

    if a <= 0:
        raise Skip('ATR равен нулю')

    gain = list(smooth([max(0, x) for x in delta]))[-1]
    loss = list(smooth([max(0, -x) for x in delta]))[-1]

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
        rsi=100 * gain / (gain + loss) if gain + loss else 50
    )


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


def zones(b, a):
    z = []

    for i in range(max(5, len(b) - 100), len(b)):
        _, o, h, l, p = b[i]

        keep = []

        for d, lo, hi, name, j in z:
            broken = p < lo if d == 1 else p > hi

            if broken:
                if name == 'FVG':
                    keep.append((-d, lo, hi, 'IFVG', i))

            elif name != 'FVG' or (l > lo if d == 1 else h < hi):
                keep.append((d, lo, hi, name, j))

        z = keep

        if l - b[i - 2][2] >= 0.35 * a:
            z.append((1, b[i - 2][2], l, 'FVG', i))

        if b[i - 2][3] - h >= 0.35 * a:
            z.append((-1, h, b[i - 2][3], 'FVG', i))

        d = 1 if p > o else -1

        if abs(p - o) >= a and d * p > max(
            d * x[2 if d == 1 else 3]
            for x in b[i - 5:i]
        ):
            for x in reversed(b[i - 5:i]):
                if d * (x[4] - x[1]) < 0:
                    if x[3] <= p <= x[2] or d * (p - x[4]) > 0:
                        z.append((d, x[3], x[2], 'OB', i))
                    break

    return z


def sweep(b, d, a):
    k = 3 if d == 1 else 2

    for i in range(len(b) - 3, len(b)):
        edge = min(d * x[k] for x in b[i - 20:i])

        if (
            d * b[i][k] < edge - 0.05 * a
            and min(d * x[4] for x in b[i:]) > edge
        ):
            return True

    return False


def retest(b, d, a, level=None, start=0):
    for i in range(len(b) - 6, len(b) - 1):
        if b[i][0] < start:
            continue

        ref = (
            level if level is not None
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
            and 0.05 * a <= d * (b[-1][4] - ref) <= 1.5 * a
            and abs(b[-1][3 if d == 1 else 2] - ref) <= 0.35 * a
        ):
            return True

    return False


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

    return retest(b, d, a, edge, start + 21600)


def setup(data, f, z, t):
    b = data['M15']
    m, r, h, q = [f[k] for k in TF]

    a = m['atr']
    _, o, high, low, p = b[-1]

    d = 1 if p > o else -1

    if abs(p - o) < 0.2 * a or d * (p - b[-2][4]) <= 0:
        raise Skip('нет подтверждения M15')

    if (m['rsi'] >= 75 if d == 1 else m['rsi'] <= 25):
        raise Skip('крайнее значение RSI M15')

    sw = sweep(b, d, a)
    sw30 = sweep(data['M30'], d, r['atr'])

    trend = h['trend'] == d
    macro = q['mom'] * d > 0
    impulse = r['mom'] * d > 0

    di = d * (h['plus'] - h['minus']) > 0
    strong = h['adx'] >= 25

    pull = any(
        abs(x[4] - m['ema']) <= 0.35 * a
        for x in b[-5:-1]
    )

    above = d * (p - m['ema']) > 0

    names = []

    if trend and macro and strong and di and impulse and above and pull:
        names.append('QUANT MOMENTUM')

    if impulse and h['adx'] >= 20 and retest(b, d, a):
        names.append('DONCHIAN BREAKOUT')

    if impulse and orb(b, d, a, t):
        names.append('SESSION ORB')

    if sw or sw30:
        names.append('LIQUIDITY SWEEP')

    touch = []

    for tf in TF:
        for side, lo, hi, kind, i in z[tf]:
            if side != d or data[tf][i][0] + 60 * TF[tf] > b[-1][0]:
                continue

            if low <= hi and high >= lo and (p > hi if d == 1 else p < lo):
                touch.append(f'{tf} {kind} {lo:.2f}-{hi:.2f}')

                names.append(
                    kind + (' REJECTION' if kind == 'OB' else ' RETEST')
                )

    def structure(rows):
        highs = pivots(rows, 1, 3)
        lows = pivots(rows, -1, 3)

        if min(len(highs), len(lows)) < 2:
            return 0, None

        changes = [x[-1] - x[-2] for x in (highs, lows)]

        direction = (
            1 if min(changes) > 0
            else -1 if max(changes) < 0
            else 0
        )

        return direction, highs[-1] if d == 1 else lows[-1]

    prior, edge = structure(b[:-1])

    flip = (
        prior == -d
        and d * (b[-2][4] - edge) <= 0 < d * (p - edge)
    )

    if flip:
        names.append('CHOCH REVERSAL')

    old, edge = structure(b[:-6])

    bos = old == d and retest(b, d, a, edge)

    if bos:
        names.append('BOS RETEST')

    if trend and impulse and di and above and (pull or touch):
        names.append('TREND CONTINUATION')

    checks = dict(
        H1=trend,
        H4=macro,
        M30=impulse,
        DI=di,
        ADX=strong,
        EMA20=above,
        body=abs(p - o) >= 0.5 * a,
        sweep15=sw,
        sweep30=sw30,
        structure=bool(
            touch or flip or bos
            or retest(b, d, a)
            or 'SESSION ORB' in names
        )
    )

    score = sum(checks.values())

    log.info(
        '%s %s/10 %s | нет: %s',
        'BUY' if d == 1 else 'SELL',
        score,
        ', '.join(dict.fromkeys(names)) or 'нет стратегии',
        ', '.join(k for k, v in checks.items() if not v)
    )

    if not names:
        raise Skip('нет стратегии')

    if score < MIN_SCORE:
        raise Skip(f'оценка {score}/10 ниже порога')

    return d, score, list(dict.fromkeys(names)), touch, checks
    
def protect(d, p, risk, z, data):
    for tf in TF:
        for side, lo, hi, kind, _ in z[tf]:
            if side == -d and (
                lo <= p <= hi
                or 0 < d * ((lo if d == 1 else hi) - p) < 0.5 * risk
            ):
                raise Skip(
                    f'встречная зона {tf} {kind} {lo:.2f}-{hi:.2f}'
                )

        b = data[tf][-100:]
        k = 2 if d == 1 else 3

        for i in range(3, len(b) - 3):
            x = d * b[i][k]

            if 0 < x - d * p < 0.5 * risk and x > max(
                d * v[k] for v in b[i - 3:i] + b[i + 1:]
            ):
                liquidity = 'BSL' if d == 1 else 'SSL'

                raise Skip(
                    f'близко {tf} {liquidity} {d*x:.2f}'
                )


def targets(d, p, dist, a, prices):
    levels = []

    for x in sorted(
        set(round(x - d * 0.1 * a, 2) for x in prices),
        reverse=d < 0
    ):
        if (
            0.75 * dist <= d * (x - p) <= 5 * dist
            and (
                not levels
                or abs(x - levels[-1]) >= 0.30 * a
            )
        ):
            levels.append(x)

    for n in range(min(5, len(levels)), 2, -1):
        units = math.floor(
            MAX_RISK / (dist * CONTRACT * n * LOT_STEP)
        )

        lot = round(units * LOT_STEP, 2)
        risk = dist * CONTRACT * n * lot

        if lot < LOT_STEP or risk > MAX_RISK:
            continue

        for i in range(n - 1, len(levels)):
            subset = levels[i - n + 1:i + 1]

            if sum(abs(x - p) for x in subset) < MIN_RR * n * dist:
                continue

            chosen = []

            for left in range(n - 1, 0, -1):
                tail = levels[i - left + 1:i + 1]

                start = (
                    levels.index(chosen[-1]) + 1
                    if chosen else 0
                )

                for x in levels[start:i - left + 1]:
                    if (
                        sum(abs(y - p) for y in chosen + [x] + tail)
                        >= MIN_RR * n * dist
                    ):
                        chosen.append(x)
                        break

            tp = chosen + [levels[i]]

            profit = sum(
                abs(x - p) for x in tp
            ) * lot * CONTRACT

            if len(tp) == n and profit / risk >= MIN_RR:
                return tp, lot, risk, profit

    raise Skip(
        f'нет 3–5 целей с нужным RR и лотом, уровней {len(levels)}'
    )


def trade(data, f, z, candidate, p, stamp, t):
    d, score, names, touch, checks = candidate

    b = data['M15']
    a = f['M15']['atr']

    if abs(p - b[-1][4]) > 0.35 * a:
        raise Skip('цена ушла более чем на 0.35 ATR')

    anchor = min(
        d * x[3 if d == 1 else 2]
        for x in b[-6:]
    )

    sl = round(
        d * min(anchor - 0.35 * a, d * p - 0.75 * a),
        2
    )

    dist = round(d * (p - sl), 2)

    if not 0 < dist <= 5 * a or sl <= 0:
        raise Skip('недопустимый стоп')

    protect(d, p, dist, z, data)

    tp, lot, risk, profit = targets(
        d, p, dist, a,
        [x for rows in data.values() for x in pivots(rows, d)]
    )

    if not (
        MIN_SCORE <= score <= 10
        and 0 < risk <= MAX_RISK
        and profit / risk >= MIN_RR
    ):
        raise Skip('итоговый фильтр')

    h = f['H1']

    msg = [
        '🏆 GOLD XAU PRO V15.0 • DEMO',
        ('🟢 BUY' if d == 1 else '🔴 SELL') + ' XAUUSD',
        f'ENTRY {p:.2f} | SL {sl:.2f}'
    ]

    for i, x in enumerate(tp, 1):
        msg.append(
            f'TP{i} {x:.2f} | {lot:.2f} lot | '
            f'${abs(x-p)*lot*CONTRACT:.2f}'
        )

    msg.extend([
        f'TOTAL LOT {lot*len(tp):.2f} | '
        f'RISK ${risk:.2f} ({100*risk/BALANCE:.2f}%)',

        f'ALL TP ${profit:.2f} | '
        f'RR 1:{profit/risk:.2f} до издержек',

        f'SCORE {score}/10',

        ', '.join(names),

        *touch[:3],

        f"ADX H1 {h['adx']:.2f} | "
        f"+DI {h['plus']:.2f} | "
        f"-DI {h['minus']:.2f}",

        f"RSI M15 {f['M15']['rsi']:.2f} | "
        f"ATR {a:.2f} | H4 {f['H4']['mom']:.2f}%",

        f"SWEEP M15 {checks['sweep15']} | "
        f"M30 {checks['sweep30']}",

        'После TP1 вручную в безубыток',

        f'Котировка UTC {datetime.fromtimestamp(stamp, UTC):%H:%M:%S}',

        f'Астана {t.astimezone(ASTANA):%d.%m.%Y %H:%M:%S}'
    ])

    return '\n'.join(msg)


def gate(s, t, bar):
    day = t.astimezone(ASTANA).date().isoformat()

    if s.get('day') != day:
        s.update(day=day, count=0)

    if s.get('bar') == bar:
        raise Skip('уже отправлено на этой свече')

    if s['count'] >= MAX_DAY:
        raise Skip('дневной лимит сигналов')

    if t.timestamp() - s.get('last', 0) < COOLDOWN * 60:
        raise Skip('пауза 30 минут')


def send(msg):
    url = (
        'https://api.telegram.org/bot'
        + os.environ['TELEGRAM_BOT_TOKEN']
        + '/sendMessage'
    )

    body = urlencode(
        dict(
            chat_id=os.environ['TELEGRAM_CHAT_ID'],
            text=msg
        )
    ).encode()

    with urlopen(Request(url, data=body), timeout=20) as r:
        if not json.load(r).get('ok'):
            raise Skip('Telegram отклонил сообщение')


def run(s, t, dry):
    if t.weekday() == 5 or (t.weekday() == 6 and t.hour < 22):
        raise Skip('выходные')

    bar = int(t.timestamp() // 900 - 1) * 900

    gate(s, t, bar)

    if s.get('checked') == bar and not dry:
        raise Skip('свеча уже проверена')

    if (
        not dry
        and t.timestamp() - s.get('attempt', 0) < 170
        and s.get('attempt_bar') == bar
    ):
        raise Skip('повторная проверка через 3 минуты')

    if not dry:
        s.update(attempt=t.timestamp(), attempt_bar=bar)

    save(s)

    data = {tf: candles(s, tf, t) for tf in TF}

    if data['M15'][-1][0] != bar:
        raise Skip('ожидание M15')

    f = {tf: frame(data[tf]) for tf in TF}

    z = {
        tf: zones(data[tf], f[tf]['atr'])
        for tf in TF
    }

    try:
        candidate = setup(data, f, z, t)

    except Skip:
        if not dry:
            s['checked'] = bar
            save(s)
        raise

    p, stamp = quote(api(s, 'quote', '1min'), now())

    msg = trade(data, f, z, candidate, p, stamp, now())

    t = now()

    if (
        t.timestamp() - stamp > 120
        or int(t.timestamp() // 900 - 1) * 900 != bar
    ):
        raise Skip('обновилась свеча или устарела цена')

    if dry:
        log.info('DRY RUN\n%s', msg)
        return

    gate(s, t, bar)

    send(msg)

    s.update(
        last=t.timestamp(),
        bar=bar,
        count=s['count'] + 1
    )

    save(s)

    log.info(
        'Telegram отправлено %s/%s\n%s',
        s['count'], MAX_DAY, msg
    )


def tests():
    def blocked(fn, *args):
        try:
            fn(*args)
        except Skip:
            return
        raise AssertionError(fn.__name__)

    t = datetime(2026, 12, 24, 8, tzinfo=UTC)
    ts = t.timestamp()

    blocked(quote, {}, t)
    blocked(quote, dict(close=10, timestamp=ts - 121), t)

    blocked(
        quote,
        dict(close=10, timestamp=ts, is_market_open=False),
        t
    )

    assert quote(dict(close=10, timestamp=ts), t) == (10, ts)

    blocked(gate, dict(bar=1), t, 1)
    blocked(gate, dict(last=ts - 1799), t, 1)

    s = {}

    gate(s, t, 1)
    s['count'] = 3
    blocked(gate, s, t, 2)

    gate(s, t.replace(hour=19), 2)

    for _ in range(6):
        reserve(s, t)

    blocked(reserve, s, t)

    s['used'] = 700
    blocked(reserve, s, t + timedelta(minutes=2))

    empty = {k: [] for k in TF}

    for d in (1, -1):
        b = [
            [ts - (300 - i) * 900, 100, 101, 99, 100]
            for i in range(300)
        ]

        assert frame(b)['atr'] == 2

        b[-2][4] = 100 + 1.4 * d
        b[-2][2 if d == 1 else 3] = 100 + 1.6 * d

        b[-1][1:] = (
            [100 + d, 102.5, 100.8, 102]
            if d == 1 else [99, 99.2, 97.5, 98]
        )

        assert retest(b, d, 2)

        data = {k: b for k in TF}

        blocked(
            protect, d, 100, 2,
            dict(empty, H1=[(-d, 99, 101, 'OB', 0)]),
            data
        )

        blocked(
            protect, d, 100, 3, empty,
            dict.fromkeys(
                TF,
                [[0, 100, 100.4, 99.6, 100]] * 3
                + [[0, 100, 101, 99, 100]]
                + [[0, 100, 100.4, 99.6, 100]] * 3
            )
        )

        tp, lot, risk, profit = targets(
            d, 100, 3, 2,
            [100 + d * i for i in range(3, 16)]
        )

        assert risk <= 100
        assert profit / risk >= 2
        assert len(tp) == 5

        blocked(targets, d, 100, 3, 2, [100 + d * 4])

        f = {
            k: dict(
                atr=2, trend=d, mom=d,
                adx=21, plus=20, minus=20,
                rsi=50, ema=100
            )
            for k in TF
        }

        assert setup(data, f, empty, t)[1] == 6

        f['H1']['trend'] = -d
        f['H4']['mom'] = -d

        assert setup(data, f, empty, t)[1] == 4

        f['M15']['ema'] = 100 + 3 * d

        blocked(setup, data, f, empty, t)

        f['M15']['ema'] = 100
        f['H1']['trend'] = d
        f['H4']['mom'] = d
        f['H1']['plus'] = 20 + 10 * d

        candidate = setup(data, f, empty, t)

        assert candidate[1] == 7
        assert 'DONCHIAN BREAKOUT' in candidate[2]

        import copy

        history = copy.deepcopy(b)

        for i in range(10, 130, 15):
            history[i][2 if d == 1 else 3] = (
                102 + d * (6 + i / 12)
                if d == 1 else 98 + d * (6 + i / 12)
            )

        message = trade(
            dict(data, H4=history),
            f, empty, candidate,
            100 + 2 * d, ts, t
        )

        assert 'SCORE 7/10' in message
        assert 'TP3' in message

        assert 'SCORE 4/10' in trade(
            dict(data, H4=history),
            f, empty, (d, 4, *candidate[2:]),
            100 + 2 * d, ts, t
        )

        blocked(
            trade,
            dict(data, H4=history),
            f, empty, (d, 3, *candidate[2:]),
            100 + 2 * d, ts, t
        )

        b[-1][1:] = (
            [103, 105, 103, 104]
            if d == 1 else [97, 97, 95, 96]
        )

        assert any(
            x[0] == d and x[3] == 'FVG'
            for x in zones(b, 2)
        )

        b.append([ts, 100, 101, 99, 100])

        assert any(
            x[0] == -d and x[3] == 'IFVG'
            for x in zones(b, 2)
        )

    print('OK: котировки, лимиты, BUY/SELL, зоны, RR, 3/4, FVG/IFVG')


def main():
    parser = argparse.ArgumentParser(description=__doc__)

    group = parser.add_mutually_exclusive_group()

    for name in ('once', 'loop', 'test'):
        group.add_argument('--' + name, action='store_true')

    parser.add_argument('--dry', action='store_true')

    args = parser.parse_args()

    if args.test:
        tests()
        return

    logging.basicConfig(
        level=logging.INFO,
        format='%(message)s',
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(
                ROOT / 'gold15.log',
                maxBytes=2000000,
                backupCount=3,
                encoding='utf8'
            )
        ]
    )

    for key in ['TWELVE_DATA_API_KEY'] + (
        [] if args.dry else [
            'TELEGRAM_BOT_TOKEN',
            'TELEGRAM_CHAT_ID'
        ]
    ):
        if not os.getenv(key):
            raise SystemExit('Нет переменной ' + key)

    s = (
        json.loads(DB.read_text(encoding='utf8'))
        if DB.exists() else {}
    )

    while True:
        t = now()

        log.info(
            'Астана %s | API UTC %s/700',
            t.astimezone(ASTANA).isoformat(timespec='seconds'),
            s.get('used', 0)
        )

        try:
            run(s, t, args.dry)

        except Skip as e:
            log.info('WAIT %s', e)

        except HTTPError as e:
            log.error('HTTP %s', e.code)

        except (
            OSError, ValueError, KeyError,
            TypeError, AttributeError, OverflowError
        ) as e:
            log.error(
                'Сбой %s, проверьте сеть, данные и запись состояния',
                type(e).__name__
            )

            if not args.loop:
                raise SystemExit(1)

        if not args.loop:
            break

        delay = 900 - time.time() % 900 + 8

        if s.get('checked') != int(t.timestamp() // 900 - 1) * 900:
            delay = min(delay, 180)

        time.sleep(max(8, delay))


if __name__ == '__main__':
    main()
