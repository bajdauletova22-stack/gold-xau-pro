
import math
import os
import json
import urllib.request
import urllib.parse
import urllib.error
import time

from datetime import datetime, timezone, timedelta
from pathlib import Path
from itertools import combinations

# ==========================================
# GOLD XAU PRO V13
# SMART MONEY ENGINE
# ==========================================

VERSION = 'GOLD XAU PRO V13 SMART MONEY ENGINE'

BALANCE = 10000
CONTRACT = 100
MAX_LOT = 0.03
LOT_STEP = 0.01
MAX_RISK = BALANCE * 0.03

TARGET_COUNT = 5
MIN_RR = 1.5

API_MINUTE_LIMIT = 6
API_DAILY_LIMIT = 700
COOLDOWN = 30

SWING_LEN = 10
INTERNAL_LEN = 5
EQ_TOLERANCE = 0.25
FVG_MIN_ATR = 0.50
SWEEP_WINDOW = 10
SL_BUFFER_ATR = 0.35
TP_GAP_ATR = 0.30

ENABLE_BOS = True
ENABLE_CHOCH = True
ENABLE_OB = True
ENABLE_FVG = True
ENABLE_IFVG = True
ENABLE_SWEEP = True
ENABLE_OTE = True
ENABLE_BREAKOUT = True
ENABLE_REVERSAL = True
ENABLE_CONTINUATION = True

STATE = Path('signal_state.json')
CACHE = Path('market_cache.json')

NOW = datetime.now(timezone.utc)

# ==========================================
# STORAGE
# ==========================================

def load(path):

    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save(path, data):

    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


cache = load(CACHE)
state = load(STATE)

# ==========================================
# API PROTECTION
# ==========================================

class ProviderLimit(Exception):
    pass


def reserve_credit():

    now = time.time()
    day = datetime.now(timezone.utc).date().isoformat()

    budget = cache.setdefault('budget', {})

    if budget.get('day') != day:
        budget.update(day=day, count=0)

    recent = [
        t for t in cache.get('requests', [])
        if now - t < 60
    ]

    if now < cache.get('blocked_until', 0):
        raise ProviderLimit('API cooldown active')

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

    data = (
        None if payload is None
        else json.dumps(payload).encode()
    )

    req = urllib.request.Request(
        url,
        data=data,
        headers={
            'Content-Type': 'application/json'
        }
    )

    try:

        with urllib.request.urlopen(
            req, timeout=25
        ) as response:

            obj = json.load(response)

    except urllib.error.HTTPError as e:

        if e.code == 429 and market:

            try:
                wait = int(
                    e.headers.get('Retry-After', 300)
                )
            except (TypeError, ValueError):
                wait = 300

            cache['blocked_until'] = (
                time.time() + max(60, wait)
            )

            save(CACHE, cache)

            raise ProviderLimit(
                'Twelve Data HTTP 429'
            ) from None

        raise RuntimeError(
            f'HTTP {e.code} from ' +
            ('Twelve Data' if market else 'Telegram')
        ) from None

    if market and str(obj.get('code')) == '429':

        cache['blocked_until'] = time.time() + 300

        save(CACHE, cache)

        raise ProviderLimit('API quota exceeded')

    if (
        obj.get('status') == 'error'
        or obj.get('ok') is False
    ):
        raise RuntimeError('Provider rejected request')

    return obj


# ==========================================
# TELEGRAM
# ==========================================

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

    slot = int(NOW.timestamp()) // (minutes * 60)

    saved = cache.get(interval, {})

    if saved.get('slot') == slot and saved.get('rows'):

        rows = saved['rows']

        print(f'{interval}: cache hit')

    else:

        query = urllib.parse.urlencode({
            'symbol': 'XAU/USD',
            'interval': interval,
            'outputsize': 300,
            'timezone': 'UTC',
            'apikey': os.environ['TWELVE_DATA_API_KEY']
        })

        rows = request(
            'https://api.twelvedata.com/time_series?'
            + query
        )['values']

        cache[interval] = {
            'slot': slot,
            'rows': rows
        }

        save(CACHE, cache)

        print(f'{interval}: API refresh')

    out = []

    for r in rows:

        t = datetime.fromisoformat(r['datetime'])

        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        else:
            t = t.astimezone(timezone.utc)

        if t + timedelta(minutes=minutes) <= NOW:

            out.append((
                t,
                float(r['open']),
                float(r['high']),
                float(r['low']),
                float(r['close']),
                float(r.get('volume') or 0)
            ))

    out = sorted(
        {r[0]: r for r in out}.values(),
        key=lambda r: r[0]
    )

    if len(out) < 205:
        raise RuntimeError('Insufficient candles')

    return out


# ==========================================
# INDICATORS
# ==========================================

def ema(values, n):

    result = values[0]

    for x in values[1:]:
        result += 2 / (n + 1) * (x - result)

    return result


def rsi(values, n=14):

    d = [
        b - a
        for a, b in zip(values, values[1:])
    ]

    g = sum(max(x, 0) for x in d[:n]) / n
    l = sum(max(-x, 0) for x in d[:n]) / n

    for x in d[n:]:

        g = (g * (n - 1) + max(x, 0)) / n
        l = (l * (n - 1) + max(-x, 0)) / n

    return 100 * g / (g + l) if g + l else 50


def atr_series(c, n=14):

    tr = [c[0][2] - c[0][3]]

    for prev, bar in zip(c, c[1:]):

        tr.append(max(
            bar[2] - bar[3],
            abs(bar[2] - prev[4]),
            abs(bar[3] - prev[4])
        ))

    result = []

    for i, x in enumerate(tr):

        if i < n:
            value = sum(tr[:i+1]) / (i+1)
        else:
            value = (
                result[-1] * (n-1) + x
            ) / n

        result.append(value)

    return result


def stochastic(c, n=14):

    hi = max(r[2] for r in c[-n:])
    lo = min(r[3] for r in c[-n:])

    return (
        100 * (c[-1][4] - lo) / (hi - lo)
        if hi > lo else 50
    )


def pivot(c, j, n, side):

    if j < n or j + n >= len(c):
        return False

    col = 2 if side == 1 else 3

    value = c[j][col]

    return all(
        side * (value - c[k][col]) > 0
        for k in range(j-n, j+n+1)
        if k != j
    )


# ==========================================
# SMART MONEY STRUCTURE
# ==========================================

def smart_money(c):

    atrs = atr_series(c)

    swing = {
        'trend': 0,
        'high': None,
        'low': None,
        'hb': False,
        'lb': False
    }

    internal = dict(swing)

    highs = []
    lows = []
    events = []
    pools = []
    zones = []

    sweeps = {1: -1000, -1: -1000}

    trail_hi = None
    trail_lo = None

    closes = [r[4] for r in c]

    for i in range(len(c)):

        t, o, h, l, p, vol = c[i]

        a = atrs[i]

        # ==================================
        # CONFIRMED SWING / INTERNAL PIVOTS
        # ==================================

        for n, structure, kind in (
            (SWING_LEN, swing, 'SWING'),
            (INTERNAL_LEN, internal, 'INTERNAL')
        ):

            j = i - n

            if j < n:
                continue

            for side in (1, -1):

                if not pivot(c, j, n, side):
                    continue

                key = 'high' if side == 1 else 'low'
                broken = 'hb' if side == 1 else 'lb'

                value = c[j][2 if side == 1 else 3]

                previous = structure[key]

                structure[key] = (value, j)
                structure[broken] = False

                if kind != 'SWING':
                    continue

                collection = highs if side == 1 else lows

                collection.append((value, j))

                if (
                    previous is not None
                    and abs(value - previous[0])
                    <= a * EQ_TOLERANCE
                ):

                    level = (
                        max(value, previous[0])
                        if side == 1
                        else min(value, previous[0])
                    )

                    # Check pivot confirmation delay.
                    dead = False

                    for k in range(j+1, i):

                        old = c[k]

                        wick = old[2 if side == 1 else 3]

                        if side * (old[4] - level) > 0:
                            dead = True
                            break

                        if side * (wick - level) > 0:

                            sweeps[-side] = max(
                                sweeps[-side], k
                            )

                            dead = True
                            break

                    if not dead:

                        match = next((
                            z for z in pools
                            if z['side'] == side
                            and abs(z['level'] - level)
                            <= a * EQ_TOLERANCE
                        ), None)

                        if match:

                            match['level'] = (
                                max(match['level'], level)
                                if side == 1
                                else min(match['level'], level)
                            )

                        else:

                            pools.append({
                                'side': side,
                                'level': level
                            })

        # ==================================
        # LIQUIDITY SWEEP
        # ==================================

        for pool in pools[:]:

            side = pool['side']
            level = pool['level']

            wick = h if side == 1 else l

            if side * (p - level) > 0:

                pools.remove(pool)

            elif side * (wick - level) > 0:

                direction = -side

                sweeps[direction] = i

                events.append({
                    'i': i,
                    'side': direction,
                    'type': (
                        'BSL SWEEP'
                        if side == 1
                        else 'SSL SWEEP'
                    ),
                    'level': level
                })

                pools.remove(pool)

        pools = pools[-6:]

        # ==================================
        # FVG DETECTION
        # ==================================

        if i >= 2:

            if l - c[i-2][2] > a * FVG_MIN_ATR:

                zones.append({
                    'type': 'FVG',
                    'side': 1,
                    'top': l,
                    'bottom': c[i-2][2],
                    'i': i,
                    'grade': 'B',
                    'touched': False
                })

            if c[i-2][3] - h > a * FVG_MIN_ATR:

                zones.append({
                    'type': 'FVG',
                    'side': -1,
                    'top': c[i-2][3],
                    'bottom': h,
                    'i': i,
                    'grade': 'B',
                    'touched': False
                })

        # ==================================
        # ZONE RETEST / INVALIDATION / IFVG
        # ==================================

        for z in zones[:]:

            if z['i'] == i:
                continue

            side = z['side']

            top = z['top']
            bottom = z['bottom']

            crossed = (
                p < bottom
                if side == 1
                else p > top
            )

            filled = (
                l <= bottom
                if side == 1
                else h >= top
            )

            if z['type'] == 'FVG' and filled:

                zones.remove(z)

                # IFVG requires a confirmed close
                # through the original zone.
                if ENABLE_IFVG and crossed:

                    zones.append({
                        'type': 'IFVG',
                        'side': -side,
                        'top': top,
                        'bottom': bottom,
                        'i': i,
                        'grade': 'B',
                        'touched': False
                    })

                continue

            if z['type'] == 'OB' and filled:

                zones.remove(z)
                continue

            if z['type'] == 'IFVG' and crossed:

                zones.remove(z)
                continue

            overlap = l <= top and h >= bottom

            if overlap and not z['touched']:

                z['touched'] = True

                events.append({
                    'i': i,
                    'side': side,
                    'type': z['type'] + ' RETEST',
                    'level': (top + bottom) / 2,
                    'grade': z['grade']
                })

        # ==================================
        # BOS / CHOCH
        # ==================================

        for structure, kind in (
            (swing, 'SWING'),
            (internal, 'INTERNAL')
        ):

            for side in (1, -1):

                key = 'high' if side == 1 else 'low'
                broken = 'hb' if side == 1 else 'lb'

                level = structure[key]

                if (
                    level is None
                    or structure[broken]
                    or i < 50
                    or side * (p - level[0]) <= 0
                ):
                    continue

                event_type = (
                    'CHOCH'
                    if structure['trend'] == -side
                    else 'BOS'
                )

                structure['trend'] = side
                structure[broken] = True

                events.append({
                    'i': i,
                    'side': side,
                    'type': kind + ' ' + event_type,
                    'level': level[0]
                })

                if kind != 'SWING':
                    continue

                opposite = structure[
                    'low' if side == 1 else 'high'
                ]

                if side == 1:

                    trail_lo = (
                        opposite[0] if opposite else l
                    )

                    trail_hi = h

                else:

                    trail_hi = (
                        opposite[0] if opposite else h
                    )

                    trail_lo = l

                # ==========================
                # ORDER BLOCK
                # ==========================

                if not ENABLE_OB:
                    continue

                start = max(
                    0,
                    i-30,
                    opposite[1] if opposite else 0
                )

                for k in range(i-1, start-1, -1):

                    old = c[k]

                    if side * (old[4] - old[1]) >= 0:
                        continue

                    top = old[2]
                    bottom = old[3]

                    score = 0

                    fvg_overlap = any(
                        z['type'] == 'FVG'
                        and z['side'] == side
                        and bottom <= z['top']
                        and top >= z['bottom']
                        for z in zones
                    )

                    if fvg_overlap:
                        score += 1

                    if i - sweeps[side] <= SWEEP_WINDOW:
                        score += 1

                    if i >= 20:

                        volumes = [
                            x[5] for x in c[i-20:i]
                        ]

                        baseline = sum(volumes) / 20

                        if baseline > 0 and vol > baseline * 1.5:
                            score += 1

                    if side * (
                        p - ema(closes[:i+1], 50)
                    ) > 0:

                        score += 1

                    grade = (
                        'A' if score >= 2
                        else 'B' if score == 1
                        else 'C'
                    )

                    invalid = (
                        l < bottom
                        if side == 1
                        else h > top
                    )

                    if not invalid:

                        zones.append({
                            'type': 'OB',
                            'side': side,
                            'top': top,
                            'bottom': bottom,
                            'i': i,
                            'grade': grade,
                            'touched': False
                        })

                    break

        # ==================================
        # TRAILING EXTREMES
        # ==================================

        if swing['trend'] == 1:

            trail_hi = (
                h if trail_hi is None
                else max(trail_hi, h)
            )

        elif swing['trend'] == -1:

            trail_lo = (
                l if trail_lo is None
                else min(trail_lo, l)
            )

        # Limit active zones by type.

        zones = [
            z for kind in ('OB', 'FVG', 'IFVG')
            for z in [
                item for item in zones
                if item['type'] == kind
            ][-5:]
        ]

    # ======================================
    # FIBONACCI OTE
    # ======================================

    ote = None

    if (
        trail_hi is not None
        and trail_lo is not None
        and trail_hi > trail_lo
        and swing['trend'] != 0
    ):

        width = trail_hi - trail_lo

        if swing['trend'] == 1:

            ote = (
                trail_hi - width * 0.786,
                trail_hi - width * 0.618
            )

        else:

            ote = (
                trail_lo + width * 0.618,
                trail_lo + width * 0.786
            )

    return {
        'trend': swing['trend'],
        'internal': internal['trend'],
        'highs': highs,
        'lows': lows,
        'zones': zones,
        'pools': pools,
        'events': events,
        'sweeps': sweeps,
        'ote': ote,
        'trail_hi': trail_hi,
        'trail_lo': trail_lo,
        'atr': atrs[-1],
        'index': len(c)-1
    }


# ==========================================
# ENTRY ENGINE
# ==========================================

def recent_events(s, side, text, age=3):

    return [
        e for e in s['events']
        if e['side'] == side
        and text in e['type']
        and s['index'] - e['i'] <= age
    ]


def entry_setup(side, frames, m):

    s5 = frames['M5']
    s15 = frames['M15']
    s30 = frames['M30']
    h1 = frames['H1']
    h4 = frames['H4']

    p = m[-1][4]
    previous = m[-2][4]

    a = s5['atr']

    if a <= 0:
        return None

    label = 'BUY' if side == 1 else 'SELL'

    trend_ok = (
        h1['trend'] == side
        and (
            h4['trend'] == side
            or s30['trend'] == side
        )
    )

    confirmation = (
        side * (p - m[-1][1]) > 0
        and side * (p - previous) > 0
    )

    body = abs(p - m[-1][1])

    bos = recent_events(s5, side, 'BOS', 2)
    choch = recent_events(s5, side, 'CHOCH', 3)

    fresh_break = any(
        e['i'] == s5['index']
        for e in bos + choch
    )

    swept = any(
        s['index'] - s['sweeps'][side] <= 5
        for s in (s5, s15)
    )

    # ======================================
    # ORDER BLOCK / FVG / IFVG
    # ======================================

    touched = []

    for tf in ('M5', 'M15', 'M30'):

        s = frames[tf]

        for z in s['zones']:

            if z['side'] != side:
                continue

            if z['type'] == 'OB' and not ENABLE_OB:
                continue

            if z['type'] == 'FVG' and not ENABLE_FVG:
                continue

            if z['type'] == 'IFVG' and not ENABLE_IFVG:
                continue

            if z['type'] == 'OB' and z['grade'] == 'C':
                continue

            if (
                tf == 'M5'
                and z['i'] >= s['index']
            ):
                continue

            hit = any(
                r[3] <= z['top']
                and r[2] >= z['bottom']
                for r in m[-3:]
            )

            valid = (
                p >= z['bottom']
                if side == 1
                else p <= z['top']
            )

            if hit and valid:

                touched.append({
                    **z,
                    'tf': tf
                })

    ote_hit = any(
        s['trend'] == side
        and s['ote'] is not None
        and s['ote'][0] <= p <= s['ote'][1]
        for s in (s5, s15, s30)
    )

    # ======================================
    # SUPPORT / RESISTANCE BREAKOUT
    # ======================================

    broken_levels = []

    for s in (s15, s30):

        key = 'highs' if side == 1 else 'lows'

        for level, j in s[key][-8:]:

            crossed = (
                side * (previous - level) <= 0
                and side * (p - level) > 0
            )

            if crossed:
                broken_levels.append(level)

    # ======================================
    # INDEPENDENT STRATEGIES
    # ======================================

    strategies = {}

    strategies['BOS CONTINUATION'] = (
        ENABLE_BOS
        and trend_ok
        and bool(bos)
        and fresh_break
        and confirmation
    )

    strategies['CHOCH REVERSAL'] = (
        ENABLE_CHOCH
        and ENABLE_REVERSAL
        and bool(choch)
        and swept
        and confirmation
        and s5['internal'] == side
    )

    strategies['LIQUIDITY SWEEP'] = (
        ENABLE_SWEEP
        and swept
        and confirmation
        and bool(bos or choch)
    )

    strategies['ORDER BLOCK RETEST'] = (
        ENABLE_OB
        and trend_ok
        and confirmation
        and s5['internal'] == side
        and any(
            z['type'] == 'OB'
            for z in touched
        )
    )

    strategies['FVG RETEST'] = (
        ENABLE_FVG
        and trend_ok
        and confirmation
        and s5['internal'] == side
        and any(
            z['type'] == 'FVG'
            for z in touched
        )
    )

    strategies['IFVG RETEST'] = (
        ENABLE_IFVG
        and confirmation
        and s5['internal'] == side
        and (trend_ok or bool(choch))
        and any(
            z['type'] == 'IFVG'
            for z in touched
        )
    )

    strategies['OTE PULLBACK'] = (
        ENABLE_OTE
        and trend_ok
        and ote_hit
        and confirmation
        and s5['internal'] == side
    )

    strategies[
        'RESISTANCE BREAKOUT'
        if side == 1
        else 'SUPPORT BREAKOUT'
    ] = (
        ENABLE_BREAKOUT
        and trend_ok
        and bool(broken_levels)
        and confirmation
        and body >= 0.25 * a
    )

    values = [r[4] for r in m]

    correction = any(
        side * (values[i] - values[i-1]) < 0
        for i in range(len(values)-5, len(values)-1)
    )

    strategies['TREND CONTINUATION'] = (
        ENABLE_CONTINUATION
        and trend_ok
        and s5['internal'] == side
        and correction
        and confirmation
        and body >= 0.35 * a
        and side * (p - ema(values, 20)) > 0
    )

    active = [
        name for name, valid in strategies.items()
        if valid
    ]

    print(f'{label}: trend={trend_ok}')
    print(f'{label}: BOS={bool(bos)}')
    print(f'{label}: CHOCH={bool(choch)}')
    print(f'{label}: SWEEP={swept}')
    print(f'{label}: ZONES={len(touched)}')
    print(f'{label}: OTE={ote_hit}')

    for name, valid in strategies.items():

        print(f'{label}: {name}={valid}')

    if not active:
        return None

    # ======================================
    # CONFLUENCE SCORE
    # ======================================

    score = len(active) * 2

    score += int(h1['trend'] == side)
    score += int(h4['trend'] == side)
    score += int(s15['trend'] == side)
    score += int(swept)
    score += int(ote_hit)

    score += int(any(
        z['type'] == 'OB' and z['grade'] == 'A'
        for z in touched
    ))

    # RSI and Stochastic are informational.
    # They do not block all strategies.

    return {
        'side': side,
        'strategies': active,
        'score': score,
        'zones': touched,
        'swept': swept,
        'ote': ote_hit
    }


# ==========================================
# STOP LOSS / LOT / TARGETS
# ==========================================

def build_trade(setup, frames, m):

    side = setup['side']

    p = round(m[-1][4], 2)

    a = frames['M15']['atr']

    label = 'BUY' if side == 1 else 'SELL'

    if a <= 0:
        return None

    # SL behind recent structure.

    anchors = [
        r[3 if side == 1 else 2]
        for r in m[-6:]
    ]

    for z in setup['zones']:

        level = (
            z['bottom'] if side == 1
            else z['top']
        )

        if 0 < side * (p - level) <= 2 * a:

            anchors.append(level)

    anchor = (
        min(anchors) if side == 1
        else max(anchors)
    )

    sl = round(
        anchor - side * SL_BUFFER_ATR * a,
        2
    )

    distance = side * (p - sl)

    if distance <= 0:
        return None

    # Dynamic lot for all five orders.

    units = math.floor(
        MAX_RISK / (
            distance
            * CONTRACT
            * TARGET_COUNT
            * LOT_STEP
        )
    )

    lot = round(
        min(MAX_LOT, units * LOT_STEP),
        2
    )

    risk = (
        distance * lot * CONTRACT * TARGET_COUNT
    )

    print(
        f'{label}: ENTRY={p:.2f} '
        f'SL={sl:.2f} '
        f'LOT={lot:.2f} '
        f'RISK=${risk:.2f}'
    )

    if lot < LOT_STEP or risk > MAX_RISK:

        print(f'{label}: risk filter')
        return None

    # ======================================
    # REAL STRUCTURE TARGETS
    # ======================================

    candidates = []

    for tf in ('M15', 'M30', 'H1', 'H4'):

        s = frames[tf]

        key = 'highs' if side == 1 else 'lows'

        candidates.extend(
            x[0] for x in s[key][-20:]
        )

        for pool in s['pools']:

            if pool['side'] == side:
                candidates.append(pool['level'])

        for z in s['zones']:

            if z['side'] == -side:

                candidates.append(
                    z['bottom']
                    if side == 1
                    else z['top']
                )

        extreme = (
            s['trail_hi'] if side == 1
            else s['trail_lo']
        )

        if extreme is not None:
            candidates.append(extreme)

    # Targets slightly before the level.

    candidates = sorted(
        set(
            round(x - side * 0.10 * a, 2)
            for x in candidates
            if x is not None
        ),
        reverse=side == -1
    )

    levels = []

    for x in candidates:

        d = side * (x - p)

        if not 0.30 * a <= d <= 6 * distance:
            continue

        if not levels or abs(x - levels[-1]) >= TP_GAP_ATR * a:

            levels.append(x)

    if len(levels) < TARGET_COUNT:

        print(
            f'{label}: only {len(levels)} '
            'valid target levels'
        )

        return None

    # Search five actual levels with adequate RR.
    # Prefer the nearest combination meeting MIN_RR.

    best = None
    best_rank = None

    for targets in combinations(levels[:18], TARGET_COUNT):

        profit = sum(
            abs(x - p) * lot * CONTRACT
            for x in targets
        )

        rr = profit / risk

        if rr < MIN_RR:
            continue

        rank = (
            abs(targets[-1] - p),
            abs(rr - MIN_RR),
            abs(targets[0] - p)
        )

        if best_rank is None or rank < best_rank:

            best_rank = rank

            best = {
                'targets': targets,
                'profit': profit,
                'rr': rr
            }

    if best is None:

        print(f'{label}: RR filter')
        return None

    return {
        **setup,
        **best,
        'entry': p,
        'sl': sl,
        'lot': lot,
        'risk': risk
    }


# ==========================================
# MAIN
# ==========================================

def main():

    print(VERSION)

    if NOW.weekday() == 5:

        print('Weekend')
        return

    if NOW.weekday() == 6 and NOW.hour < 22:

        print('Weekend')
        return

    m = candles('5min', 5)

    bar_time = m[-1][0]

    if NOW - bar_time > timedelta(minutes=12):

        print('Stale M5 market data')
        return

    if state.get('bar') == bar_time.isoformat():

        print('Signal already sent for this bar')
        return

    if state.get('last'):

        last = datetime.fromisoformat(state['last'])

        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)

        if NOW - last < timedelta(minutes=COOLDOWN):

            print('Signal cooldown')
            return

    data = {
        'M5': m,
        'M15': candles('15min', 15),
        'M30': candles('30min', 30),
        'H1': candles('1h', 60),
        'H4': candles('4h', 240)
    }

    frames = {}

    for tf, c in data.items():

        frames[tf] = smart_money(c)

        s = frames[tf]

        trend = {
            1: 'BUY',
            -1: 'SELL',
            0: 'NEUTRAL'
        }[s['trend']]

        print(
            f'{tf}: TREND={trend} '
            f'OB={sum(z["type"] == "OB" for z in s["zones"])} '
            f'FVG={sum(z["type"] == "FVG" for z in s["zones"])} '
            f'IFVG={sum(z["type"] == "IFVG" for z in s["zones"])} '
            f'LIQ={len(s["pools"])}'
        )

    values = [r[4] for r in m]

    strength = rsi(values)
    k = stochastic(m)

    print(f'PRICE: {values[-1]:.2f}')
    print(f'RSI M5: {strength:.2f}')
    print(f'STOCH M5: {k:.2f}')
    print(f'ATR M15: {frames["M15"]["atr"]:.2f}')

    trades = []

    # BUY and SELL are checked independently.

    for side in (1, -1):

        setup = entry_setup(side, frames, m)

        if setup is None:
            continue

        trade = build_trade(setup, frames, m)

        if trade is not None:
            trades.append(trade)

    if not trades:

        print('No qualifying setup')
        return

    # Avoid conflicting simultaneous signals.

    if len(trades) == 2:

        if trades[0]['score'] == trades[1]['score']:

            print('Conflicting BUY/SELL setups')
            return

    trade = max(
        trades,
        key=lambda x: (x['score'], x['rr'])
    )

    side = trade['side']

    direction = '🟢 BUY' if side == 1 else '🔴 SELL'

    p = trade['entry']
    sl = trade['sl']
    lot = trade['lot']
    risk = trade['risk']
    profit = trade['profit']
    rr = trade['rr']

    astana = NOW.astimezone(
        timezone(timedelta(hours=5))
    )

    msg = (
        '🏆 ' + VERSION
        + '\n\n'
        + direction + ' XAUUSD'
        + f'\n🚀 ENTRY: {p:.2f}'
        + f'\n🛑 SL: {sl:.2f}'
        + '\n\n'
    )

    for i, x in enumerate(trade['targets'], 1):

        tp_profit = abs(x - p) * lot * CONTRACT

        msg += (
            f'TP{i}: {x:.2f} | '
            f'{lot:.2f} lot | '
            f'${tp_profit:.2f}\n'
        )

    msg += (
        f'\nTOTAL LOT: {lot*TARGET_COUNT:.2f}'
        f'\nRISK: ${risk:.2f}'
        f'\nRISK %: {risk/BALANCE*100:.2f}%'
        f'\nALL TP: ${profit:.2f}'
        f'\nRR: 1:{rr:.2f}'
        f'\nSCORE: {trade["score"]}'
        '\n\nSTRATEGIES:\n'
        + '\n'.join(trade['strategies'])
    )

    msg += (
        f'\n\nRSI M5: {strength:.2f}'
        f'\nSTOCH M5: {k:.2f}'
        f'\nSWEEP: {"YES" if trade["swept"] else "NO"}'
        f'\nOTE: {"YES" if trade["ote"] else "NO"}'
    )

    for z in trade['zones'][:3]:

        msg += (
            f'\n{z["tf"]} {z["type"]} '
            f'{z["grade"]}: '
            f'{z["bottom"]:.2f}-{z["top"]:.2f}'
        )

    msg += (
        '\n\nПосле TP1: вручную в безубыток'
        '\n\nDEMO / TEST SIGNAL'
        f'\nАстана: {astana:%d.%m.%Y %H:%M}'
    )

    send(msg)

    state.update(
        version=VERSION,
        last=NOW.isoformat(),
        bar=bar_time.isoformat()
    )

    save(STATE, state)

    print('TELEGRAM SIGNAL SENT')


# ==========================================
# START
# ==========================================

if __name__ == '__main__':

    try:

        main()

    except ProviderLimit as e:

        print(f'SKIP: {e}')

    except (
        TimeoutError,
        urllib.error.URLError
    ) as e:

        print(
            f'SKIP: network error '
            f'({type(e).__name__})'
        )

    finally:

        save(CACHE, cache)
