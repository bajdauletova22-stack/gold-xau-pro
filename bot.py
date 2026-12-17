import os
import math
import json
import time
import urllib.request
import urllib.parse
import urllib.error

from pathlib import Path
from datetime import datetime, timezone, timedelta

# ==========================================
# GOLD XAU PRO V14.0 QUANT MOMENTUM
# ==========================================

VERSION = 'GOLD XAU PRO V14.0 QUANT MOMENTUM'

BALANCE = 10000
RISK_PERCENT = 1.0
MAX_RISK = BALANCE * RISK_PERCENT / 100

CONTRACT = 100
LOT_STEP = 0.01

MIN_RR = 2.0
MIN_TARGETS = 3
MAX_TARGETS = 5

EMA_FAST = 50
EMA_SLOW = 200

ADX_PERIOD = 14
ADX_MIN = 25

ATR_PERIOD = 14
RSI_PERIOD = 14
DONCHIAN_PERIOD = 20
MOMENTUM_PERIOD = 12

SL_BUFFER_ATR = 0.35
MAX_SL_ATR = 5.0
MAX_ENTRY_DRIFT_ATR = 0.35

API_MINUTE_LIMIT = 6
API_DAILY_LIMIT = 700

COOLDOWN = 30

ENABLE_MOMENTUM = True
ENABLE_DONCHIAN = True
ENABLE_ORB = True
ENABLE_ZONE_FILTER = True
ENABLE_BREAKEVEN = True

# Session range in UTC
ASIA_START = 0
ASIA_END = 6
ORB_END = 16

STATE = Path('signal_state.json')
CACHE = Path('market_cache.json')

NOW = datetime.now(timezone.utc)
ASTANA = timezone(timedelta(hours=5))


# ==========================================
# STATE AND CACHE
# ==========================================

def load(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


state = load(STATE)
cache = load(CACHE)


class ProviderLimit(Exception):
    pass


class StaleData(Exception):
    pass


# ==========================================
# API PROTECTION
# ==========================================

def reserve_credit():
    now = time.time()
    day = datetime.now(timezone.utc).date().isoformat()

    budget = cache.setdefault('budget', {})

    if budget.get('day') != day:
        budget.update(day=day, count=0)

    recent = [
        t for t in cache.get('requests', [])
        if 0 <= now-t < 60
    ]

    if now < cache.get('blocked_until', 0):
        raise ProviderLimit('API cooldown')

    if len(recent) >= API_MINUTE_LIMIT:
        raise ProviderLimit('Minute API limit')

    if budget.get('count', 0) >= API_DAILY_LIMIT:
        raise ProviderLimit('Daily API limit')

    cache['requests'] = recent + [now]
    budget['count'] = budget.get('count', 0) + 1

    save(CACHE, cache)


def request(url, payload=None):
    market = url.startswith(
        'https://api.twelvedata.com/'
    )

    if market:
        reserve_credit()

    req = urllib.request.Request(
        url,
        data=None if payload is None
        else json.dumps(payload).encode(),
        headers={'Content-Type': 'application/json'}
    )

    try:
        with urllib.request.urlopen(
            req, timeout=25
        ) as response:
            obj = json.load(response)

    except urllib.error.HTTPError as e:
        if market and e.code == 429:
            cache['blocked_until'] = time.time()+300
            save(CACHE, cache)
            raise ProviderLimit('HTTP 429') from None

        raise RuntimeError(
            f'HTTP error {e.code}'
        ) from None

    if market and str(obj.get('code')) == '429':
        cache['blocked_until'] = time.time()+300
        save(CACHE, cache)
        raise ProviderLimit('API quota exceeded')

    if (
        obj.get('status') == 'error'
        or obj.get('ok') is False
    ):
        raise RuntimeError('Provider rejected request')

    return obj


def send(msg):
    request(
        'https://api.telegram.org/bot'
        + os.environ['TELEGRAM_BOT_TOKEN']
        + '/sendMessage',
        {
            'chat_id': os.environ['TELEGRAM_CHAT_ID'],
            'text': msg
        }
    )


# ==========================================
# MARKET DATA
# ==========================================

def candles(interval, minutes):
    slot = int(NOW.timestamp()) // (minutes*60)

    key = 'v14_' + interval
    saved = cache.get(key, {})

    def parse(rows):
        out = []

        for r in rows:
            t = datetime.fromisoformat(r['datetime'])

            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            else:
                t = t.astimezone(timezone.utc)

            if t + timedelta(minutes=minutes) > NOW:
                continue

            o = float(r['open'])
            h = float(r['high'])
            l = float(r['low'])
            c = float(r['close'])

            if not all(
                math.isfinite(x) and x > 0
                for x in (o, h, l, c)
            ):
                continue

            if h < max(o, c) or l > min(o, c):
                continue

            out.append((t, o, h, l, c))

        return sorted(
            {r[0]: r for r in out}.values(),
            key=lambda r: r[0]
        )

    def valid(rows):
        if len(rows) < 205:
            return False

        closed = (
            rows[-1][0]
            + timedelta(minutes=minutes)
        )

        age = (NOW-closed).total_seconds()/60

        print(
            f'{interval}: '
            f'CLOSE={closed.isoformat()} '
            f'AGE={age:.1f} min'
        )

        return 0 <= age <= minutes+7

    if saved.get('slot') == slot and saved.get('rows'):
        out = parse(saved['rows'])

        if valid(out):
            print(f'{interval}: cache hit')
            return out

        print(f'{interval}: stale cache')

    query = urllib.parse.urlencode({
        'symbol': 'XAU/USD',
        'interval': interval,
        'outputsize': 300,
        'timezone': 'UTC',
        'apikey': os.environ['TWELVE_DATA_API_KEY']
    })

    obj = request(
        'https://api.twelvedata.com/time_series?'
        + query
    )

    rows = obj['values']

    cache[key] = {
        'slot': slot,
        'rows': rows
    }

    save(CACHE, cache)

    out = parse(rows)

    if not valid(out):
        raise StaleData(
            f'{interval}: stale provider candles'
        )

    print(f'{interval}: API refresh')

    return out


def fresh_quote():
    query = urllib.parse.urlencode({
        'symbol': 'XAU/USD',
        'interval': '1min',
        'timezone': 'UTC',
        'apikey': os.environ['TWELVE_DATA_API_KEY']
    })

    obj = request(
        'https://api.twelvedata.com/quote?'
        + query
    )

    price = float(obj['close'])

    stamp = datetime.fromtimestamp(
        int(obj['timestamp']),
        timezone.utc
    )

    age = (
        datetime.now(timezone.utc)-stamp
    ).total_seconds()

    if not math.isfinite(price) or price <= 0:
        raise StaleData('Invalid quote')

    if not -10 <= age <= 120:
        raise StaleData('Stale quote')

    if str(
        obj.get('is_market_open', 'true')
    ).lower() == 'false':
        raise StaleData('Market closed')

    print(f'LIVE QUOTE: {price:.2f} AGE={age:.0f}s')

    return price, stamp


# ==========================================
# QUANT INDICATORS
# ==========================================

def ema(values, period):
    result = sum(values[:period])/period
    alpha = 2/(period+1)

    for value in values[period:]:
        result += alpha*(value-result)

    return result


def wilder(values, period):
    if len(values) < period:
        return []

    result = [sum(values[:period])/period]

    for value in values[period:]:
        result.append(
            (result[-1]*(period-1)+value)/period
        )

    return result


def atr(c, period=ATR_PERIOD):
    tr = []

    for i in range(1, len(c)):
        h, l = c[i][2], c[i][3]
        previous = c[i-1][4]

        tr.append(max(
            h-l,
            abs(h-previous),
            abs(l-previous)
        ))

    return wilder(tr, period)[-1]


def rsi(values, period=RSI_PERIOD):
    changes = [
        b-a for a, b in zip(values, values[1:])
    ]

    gains = wilder(
        [max(x, 0) for x in changes],
        period
    )[-1]

    losses = wilder(
        [max(-x, 0) for x in changes],
        period
    )[-1]

    if gains+losses == 0:
        return 50

    return 100*gains/(gains+losses)


def adx(c, period=ADX_PERIOD):
    tr, plus, minus = [], [], []

    for i in range(1, len(c)):
        h, l = c[i][2], c[i][3]

        ph = c[i-1][2]
        pl = c[i-1][3]
        pc = c[i-1][4]

        up = h-ph
        down = pl-l

        plus.append(
            up if up > down and up > 0 else 0
        )

        minus.append(
            down if down > up and down > 0 else 0
        )

        tr.append(max(
            h-l,
            abs(h-pc),
            abs(l-pc)
        ))

    smooth_tr = wilder(tr, period)
    smooth_plus = wilder(plus, period)
    smooth_minus = wilder(minus, period)

    dx = []
    pdi = mdi = 0

    for t, p, m in zip(
        smooth_tr, smooth_plus, smooth_minus
    ):
        pdi = 100*p/t if t else 0
        mdi = 100*m/t if t else 0

        total = pdi+mdi

        dx.append(
            100*abs(pdi-mdi)/total
            if total else 0
        )

    return wilder(dx, period)[-1], pdi, mdi


def momentum(c, period=MOMENTUM_PERIOD):
    return 100*(
        c[-1][4]/c[-1-period][4]-1
    )


def donchian(c, period=DONCHIAN_PERIOD):
    previous = c[-period-1:-1]

    return (
        max(x[2] for x in previous),
        min(x[3] for x in previous)
    )


def frame(c):
    values = [x[4] for x in c]

    fast = ema(values, EMA_FAST)
    slow = ema(values, EMA_SLOW)

    strength, pdi, mdi = adx(c)

    return {
        'price': values[-1],
        'ema20': ema(values, 20),
        'ema50': fast,
        'ema200': slow,
        'trend': 1 if fast > slow else -1,
        'adx': strength,
        'pdi': pdi,
        'mdi': mdi,
        'atr': atr(c),
        'rsi': rsi(values),
        'momentum': momentum(c)
    }


# ==========================================
# SUPPORT AND RESISTANCE
# ==========================================

def pivots(c, n=5):
    highs, lows = [], []

    for i in range(n, len(c)-n):
        window = c[i-n:i+n+1]

        if all(
            c[i][2] > x[2]
            for j, x in enumerate(window)
            if j != n
        ):
            highs.append(c[i][2])

        if all(
            c[i][3] < x[3]
            for j, x in enumerate(window)
            if j != n
        ):
            lows.append(c[i][3])

    return highs, lows


# ==========================================
# FVG / IFVG ZONES
# ==========================================

def market_zones(c):
    zones = []
    a = atr(c)

    for i in range(max(2, len(c)-100), len(c)):
        o, h, l, p = c[i][1:]

        for z in zones[:]:
            side = z['side']

            crossed = (
                p < z['low']
                if side == 1
                else p > z['high']
            )

            filled = (
                l <= z['low']
                if side == 1
                else h >= z['high']
            )

            if z['type'] == 'FVG' and filled:
                zones.remove(z)

                if crossed:
                    zones.append({
                        **z,
                        'side': -side,
                        'type': 'IFVG'
                    })

            elif z['type'] == 'IFVG' and crossed:
                zones.remove(z)

        if l-c[i-2][2] >= .35*a:
            zones.append({
                'type': 'FVG',
                'side': 1,
                'low': c[i-2][2],
                'high': l
            })

        if c[i-2][3]-h >= .35*a:
            zones.append({
                'type': 'FVG',
                'side': -1,
                'low': h,
                'high': c[i-2][3]
            })

        zones = zones[-20:]

    return zones


# ==========================================
# LIQUIDITY SWEEP
# ==========================================

def liquidity_sweep(c, side):
    a = atr(c)

    for i in range(len(c)-3, len(c)):
        previous = c[i-20:i]

        if side == 1:
            level = min(x[3] for x in previous)

            if (
                c[i][3] < level-.05*a
                and c[i][4] > level
            ):
                return True

        else:
            level = max(x[2] for x in previous)

            if (
                c[i][2] > level+.05*a
                and c[i][4] < level
            ):
                return True

    return False


# ==========================================
# SESSION ORB
# ==========================================

def asia_range(c):
    today = NOW.date()

    start = datetime(
        today.year, today.month, today.day,
        ASIA_START, tzinfo=timezone.utc
    )

    end = datetime(
        today.year, today.month, today.day,
        ASIA_END, tzinfo=timezone.utc
    )

    if NOW < end or NOW.hour >= ORB_END:
        return None

    session = [
        x for x in c
        if start <= x[0] < end
    ]

    expected = (ASIA_END-ASIA_START)*4

    if len(session) != expected:
        return None

    return (
        max(x[2] for x in session),
        min(x[3] for x in session),
        end
    )


# ==========================================
# BREAKOUT AND RETEST
# ==========================================

def breakout_retest(c, side, level, a, start=None):
    p = c[-1][4]
    o = c[-1][1]

    if side*(p-o) <= 0:
        return False

    if side*(p-level) < .05*a:
        return False

    if side*(p-level) > 1.5*a:
        return False

    wick = c[-1][3 if side == 1 else 2]

    if abs(wick-level) > .35*a:
        return False

    for i in range(len(c)-6, len(c)-1):
        if start and c[i][0] < start:
            continue

        if (
            side*(c[i-1][4]-level) <= 0
            and side*(c[i][4]-level) > .10*a
        ):
            if all(
                side*(x[4]-level) >= -.15*a
                for x in c[i+1:]
            ):
                return True

    return False


# ==========================================
# THREE INDEPENDENT STRATEGIES
# ==========================================

def entry_setup(side, data, frames):
    m = data['M15']

    f15 = frames['M15']
    f30 = frames['M30']
    h1 = frames['H1']
    h4 = frames['H4']

    a = f15['atr']
    p = m[-1][4]
    o = m[-1][1]

    if a <= 0:
        return None

    label = 'BUY' if side == 1 else 'SELL'

    confirmation = (
        side*(p-o) > 0
        and side*(p-m[-2][4]) > 0
        and abs(p-o) >= .20*a
    )

    trend = (
        h1['trend'] == side
        and side*h4['momentum'] > 0
    )

    di_ok = (
        side*(h1['pdi']-h1['mdi']) > 0
    )

    strong = h1['adx'] >= ADX_MIN

    pullback = any(
        side*(x[4]-f15['ema20']) <= .35*a
        for x in m[-5:-1]
    )

    oscillator_ok = (
        f15['rsi'] < 75
        if side == 1
        else f15['rsi'] > 25
    )

    strategies = {}

    # STRATEGY 1: QUANT MOMENTUM

    strategies['QUANT MOMENTUM'] = (
        ENABLE_MOMENTUM
        and trend
        and strong
        and di_ok
        and confirmation
        and pullback
        and oscillator_ok
        and side*f30['momentum'] > 0
        and side*(p-f15['ema20']) > 0
    )

    # STRATEGY 2: DONCHIAN BREAKOUT

    reference = m[:-6]

    upper, lower = donchian(reference)

    level = upper if side == 1 else lower

    strategies['DONCHIAN BREAKOUT'] = (
        ENABLE_DONCHIAN
        and confirmation
        and h1['adx'] >= 20
        and side*f30['momentum'] > 0
        and breakout_retest(
            m, side, level, a
        )
    )

    # STRATEGY 3: SESSION ORB

    session = asia_range(m)

    orb = False

    if session:
        upper, lower, end = session

        level = upper if side == 1 else lower

        orb = (
            confirmation
            and side*f30['momentum'] > 0
            and breakout_retest(
                m, side, level, a, end
            )
        )

    strategies['SESSION ORB'] = (
        ENABLE_ORB and orb
    )

    # ADDITIONAL LIQUIDITY INFORMATION

    sweep15 = liquidity_sweep(m, side)

    sweep30 = liquidity_sweep(
        data['M30'], side
    )

    active = [
        name for name, valid in strategies.items()
        if valid
    ]

    print(f'=== {label} ===')
    print(f'TREND ALIGNMENT: {trend}')
    print(f'ADX FILTER: {strong}')
    print(f'DI FILTER: {di_ok}')
    print(f'CONFIRMATION: {confirmation}')
    print(f'SWEEP M15: {sweep15}')
    print(f'SWEEP M30: {sweep30}')

    for name, valid in strategies.items():
        print(f'{name}: {valid}')

    if not active:
        return None

    score = (
        len(active)*2
        + int(trend)
        + int(strong)
        + int(di_ok)
        + int(sweep15)
        + int(sweep30)
    )

    return {
        'side': side,
        'strategies': active,
        'score': score,
        'sweep15': sweep15,
        'sweep30': sweep30
    }


# ==========================================
# RISK AND TARGETS
# ==========================================

def build_trade(setup, data, frames, quote):
    side = setup['side']
    p = round(quote, 2)

    m = data['M15']
    a = frames['M15']['atr']

    if a <= 0:
        return None

    anchor = (
        min(x[3] for x in m[-6:])
        if side == 1
        else max(x[2] for x in m[-6:])
    )

    sl = round(
        anchor-side*SL_BUFFER_ATR*a, 2
    )

    distance = side*(p-sl)

    if distance < .75*a:
        sl = round(p-side*.75*a, 2)
        distance = side*(p-sl)

    if distance <= 0 or distance > MAX_SL_ATR*a:
        print('BLOCKED: invalid stop distance')
        return None

    # Opposing zone protection

    if ENABLE_ZONE_FILTER:
        for tf in ('M30', 'H1', 'H4'):
            for z in market_zones(data[tf]):
                if z['side'] != -side:
                    continue

                if z['low'] <= p <= z['high']:
                    print(
                        f'BLOCKED: opposing {tf} '
                        f'{z["type"]}'
                    )
                    return None

                edge = (
                    z['low']
                    if side == 1
                    else z['high']
                )

                if 0 < side*(edge-p) < .5*distance:
                    print(
                        f'BLOCKED: near opposing {tf} zone'
                    )
                    return None

    # Structural targets

    candidates = []

    for tf in ('M15', 'M30', 'H1', 'H4'):
        highs, lows = pivots(data[tf])

        candidates.extend(
            highs if side == 1 else lows
        )

    candidates = sorted(
        set(
            round(x-side*.10*a, 2)
            for x in candidates
            if .75*distance <= side*(x-p) <= 5*distance
        ),
        reverse=side == -1
    )

    levels = []

    for x in candidates:
        if (
            not levels
            or abs(x-levels[-1]) >= .30*a
        ):
            levels.append(x)

    # Select 3-5 structural targets.
    # No fabricated distant targets.

    from itertools import combinations

    for count in range(
        min(MAX_TARGETS, len(levels)),
        MIN_TARGETS-1,
        -1
    ):
        units = math.floor(
            MAX_RISK /
            (distance*CONTRACT*count*LOT_STEP)
        )

        lot = round(units*LOT_STEP, 2)

        risk = distance*CONTRACT*lot*count

        while risk > MAX_RISK and lot >= LOT_STEP:
            lot = round(lot-LOT_STEP, 2)
            risk = distance*CONTRACT*lot*count

        if lot < LOT_STEP or risk <= 0:
            continue

        best = None
        best_rank = None

        for targets in combinations(
            levels[:18], count
        ):
            profit = sum(
                abs(x-p)*CONTRACT*lot
                for x in targets
            )

            rr = profit/risk

            if rr < MIN_RR:
                continue

            rank = (
                abs(targets[-1]-p),
                abs(rr-MIN_RR)
            )

            if best_rank is None or rank < best_rank:
                best_rank = rank

                best = {
                    'targets': targets,
                    'profit': profit,
                    'rr': rr
                }

        if best:
            return {
                **setup,
                **best,
                'entry': p,
                'sl': sl,
                'lot': lot,
                'risk': risk,
                'total_lot': round(lot*count, 2)
            }

    print('BLOCKED: insufficient structural targets or RR')

    return None


# ==========================================
# TELEGRAM SIGNAL
# ==========================================

def signal_message(trade, frames, stamp):
    side = trade['side']

    direction = (
        '🟢 BUY' if side == 1 else '🔴 SELL'
    )

    p = trade['entry']
    lot = trade['lot']

    msg = (
        f'🏆 {VERSION}\n\n'
        f'{direction} XAUUSD\n'
        f'🚀 ENTRY: {p:.2f}\n'
        f'🛑 SL: {trade["sl"]:.2f}\n\n'
    )

    for i, target in enumerate(
        trade['targets'], 1
    ):
        profit = abs(target-p)*lot*CONTRACT

        msg += (
            f'TP{i}: {target:.2f} | '
            f'{lot:.2f} lot | ${profit:.2f}\n'
        )

    msg += (
        f'\nTOTAL LOT: {trade["total_lot"]:.2f}'
        f'\nRISK: ${trade["risk"]:.2f}'
        f'\nRISK %: {trade["risk"]/BALANCE*100:.2f}%'
        f'\nALL TP: ${trade["profit"]:.2f}'
        f'\nRR: 1:{trade["rr"]:.2f}'
        f'\nSCORE: {trade["score"]}'
        '\n\nSTRATEGIES:\n'
    )

    msg += '\n'.join(trade['strategies'])

    h1 = frames['H1']
    h4 = frames['H4']
    f15 = frames['M15']

    msg += (
        f'\n\nADX H1: {h1["adx"]:.2f}'
        f'\n+DI H1: {h1["pdi"]:.2f}'
        f'\n-DI H1: {h1["mdi"]:.2f}'
        f'\nRSI M15: {f15["rsi"]:.2f}'
        f'\nATR M15: {f15["atr"]:.2f}'
        f'\nMOMENTUM H4: {h4["momentum"]:.2f}%'
        f'\nSWEEP M15: {trade["sweep15"]}'
        f'\nSWEEP M30: {trade["sweep30"]}'
    )

    if ENABLE_BREAKEVEN:
        msg += '\n\nПосле TP1: вручную в безубыток'

    astana = datetime.now(
        timezone.utc
    ).astimezone(ASTANA)

    msg += (
        f'\nQUOTE UTC: {stamp:%H:%M:%S}'
        '\n\nDEMO / TEST SIGNAL'
        f'\nАстана: {astana:%d.%m.%Y %H:%M}'
    )

    return msg


# ==========================================
# MAIN ENGINE
# ==========================================

def main():
    print(VERSION)

    print(f'BALANCE: ${BALANCE}')
    print(f'MAX RISK: ${MAX_RISK}')
    print(f'MIN RR: 1:{MIN_RR}')

    if NOW.weekday() == 5:
        print('Weekend')
        return

    if NOW.weekday() == 6 and NOW.hour < 22:
        print('Weekend')
        return

    data = {
        'M15': candles('15min', 15),
        'M30': candles('30min', 30),
        'H1': candles('1h', 60),
        'H4': candles('4h', 240)
    }

    frames = {
        tf: frame(c)
        for tf, c in data.items()
    }

    for tf, f in frames.items():
        trend = (
            'BUY' if f['trend'] == 1 else 'SELL'
        )

        print(
            f'{tf}: TREND={trend} '
            f'PRICE={f["price"]:.2f} '
            f'ADX={f["adx"]:.2f} '
            f'RSI={f["rsi"]:.2f} '
            f'MOMENTUM={f["momentum"]:.2f}%'
        )

        for z in market_zones(data[tf]):
            label = (
                'BUY' if z['side'] == 1 else 'SELL'
            )

            print(
                f'{tf} {label} {z["type"]}: '
                f'{z["low"]:.2f}-{z["high"]:.2f}'
            )

    candidates = []

    for side in (1, -1):
        setup = entry_setup(
            side, data, frames
        )

        if setup:
            candidates.append(setup)

    if not candidates:
        print('NO SIGNAL: waiting for quant setup')
        return

    bar = data['M15'][-1][0].isoformat()

    if state.get('bar') == bar:
        print('NO SIGNAL: already sent for this bar')
        return

    if state.get('last'):
        last = datetime.fromisoformat(state['last'])

        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)

        if NOW-last < timedelta(minutes=COOLDOWN):
            print('NO SIGNAL: cooldown')
            return

    quote, stamp = fresh_quote()

    close = data['M15'][-1][4]
    a = frames['M15']['atr']

    if abs(quote-close) > MAX_ENTRY_DRIFT_ATR*a:
        print('BLOCKED: quote moved too far')
        return

    trades = []

    for setup in candidates:
        trade = build_trade(
            setup, data, frames, quote
        )

        if trade:
            trades.append(trade)

    if not trades:
        print('NO SIGNAL: risk or target filter')
        return

    if (
        len(trades) == 2
        and trades[0]['score'] == trades[1]['score']
    ):
        print('BLOCKED: conflicting directions')
        return

    trade = max(
        trades,
        key=lambda x: (x['score'], x['rr'])
    )

    if (
        trade['risk'] > MAX_RISK
        or trade['rr'] < MIN_RR
    ):
        print('BLOCKED: final risk check')
        return

    msg = signal_message(
        trade, frames, stamp
    )

    send(msg)

    state.update(
        version=VERSION,
        bar=bar,
        last=datetime.now(timezone.utc).isoformat()
    )

    # Signal count, not realized profit statistics.

    stats = state.setdefault(
        'v14_signal_stats', {}
    )

    for strategy in trade['strategies']:
        stats[strategy] = stats.get(strategy, 0)+1

    save(STATE, state)

    print('TELEGRAM SIGNAL SENT')
    print(f'SIGNAL COUNTS: {stats}')


# ==========================================
# START
# ==========================================

if __name__ == '__main__':
    try:
        main()

    except (ProviderLimit, StaleData) as e:
        print(f'SKIP: {e}')

    except (
        TimeoutError,
        urllib.error.URLError
    ) as e:
        print(
            f'SKIP: network error '
            f'({type(e).__name__})'
        )

    except (
        RuntimeError,
        ValueError,
        KeyError,
        TypeError
    ) as e:
        print(
            f'ERROR: {type(e).__name__}'
        )
        raise SystemExit(1)

    finally:
        save(CACHE, cache)
