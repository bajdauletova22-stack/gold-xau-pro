import math, os, json, urllib.request, urllib.parse, urllib.error, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from itertools import combinations

VERSION = 'GOLD XAU PRO V13.7 DATA FIX PRO'
BALANCE = 10000
CONTRACT = 100
LOT_STEP = 0.01
MAX_RISK = BALANCE * 0.03

MIN_TARGET_COUNT = 3
MAX_TARGET_COUNT = 5
MIN_RR = 2.0
MIN_SCORE = 6

API_MINUTE_LIMIT = 6
API_DAILY_LIMIT = 700
COOLDOWN = 30

SWING_LEN = 10
INTERNAL_LEN = 5
EQ_TOLERANCE = .25
FVG_MIN_ATR = .50
SWEEP_WINDOW = 10
SL_BUFFER_ATR = .35
TP_GAP_ATR = .30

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
ENABLE_ZONE_REJECTION = True

STATE = Path('signal_state.json')
CACHE = Path('market_cache.json')
NOW = datetime.now(timezone.utc)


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


class ProviderLimit(Exception):
    pass


class StaleData(RuntimeError):
    pass


def reserve_credit():
    now = time.time()
    day = datetime.now(timezone.utc).date().isoformat()
    budget = cache.setdefault('budget', {})

    if budget.get('day') != day:
        budget.update(day=day, count=0)

    recent = [
        t for t in cache.get('requests', [])
        if now-t < 60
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
            f'HTTP {e.code} from '
            + ('Twelve Data' if market else 'Telegram')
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
# MARKET DATA FIX
# ==========================================

def candles(interval, minutes):
    slot = int(NOW.timestamp()) // (minutes * 60)
    saved = cache.get(interval, {})

    def parse(rows):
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

        return sorted(
            {r[0]: r for r in out}.values(),
            key=lambda r: r[0]
        )

    def valid(out):
        if len(out) < 205:
            print(f'{interval}: insufficient candles')
            return False

        close_time = (
            out[-1][0] + timedelta(minutes=minutes)
        )

        age = (
            NOW - close_time
        ).total_seconds() / 60

        print(
            f'{interval}: '
            f'OPEN={out[-1][0].isoformat()} '
            f'CLOSE={close_time.isoformat()} '
            f'AGE={age:.1f} min'
        )

        return 0 <= age <= minutes + 7

    if saved.get('slot') == slot and saved.get('rows'):
        print(f'{interval}: cache hit')
        out = parse(saved['rows'])

        if valid(out):
            return out

        print(f'{interval}: stale cache; refreshing API')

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

    out = parse(rows)

    if not valid(out):
        raise StaleData(
            f'{interval}: stale or insufficient provider candles'
        )

    return out


# ==========================================
# INDICATORS
# ==========================================

def ema(values, n):
    result = values[0]

    for x in values[1:]:
        result += 2 / (n+1) * (x-result)

    return result


def rsi(values, n=14):
    d = [
        b-a for a, b in zip(values, values[1:])
    ]

    g = sum(max(x, 0) for x in d[:n]) / n
    l = sum(max(-x, 0) for x in d[:n]) / n

    for x in d[n:]:
        g = (g*(n-1)+max(x, 0))/n
        l = (l*(n-1)+max(-x, 0))/n

    return 100*g/(g+l) if g+l else 50


def atr_series(c, n=14):
    tr = [c[0][2]-c[0][3]]

    tr += [
        max(
            b[2]-b[3],
            abs(b[2]-p[4]),
            abs(b[3]-p[4])
        )
        for p, b in zip(c, c[1:])
    ]

    result = []

    for i, x in enumerate(tr):
        result.append(
            sum(tr[:i+1])/(i+1)
            if i < n
            else (result[-1]*(n-1)+x)/n
        )

    return result


def stochastic(c, n=14):
    hi = max(r[2] for r in c[-n:])
    lo = min(r[3] for r in c[-n:])

    return (
        100*(c[-1][4]-lo)/(hi-lo)
        if hi > lo else 50
    )


def pivot(c, j, n, side):
    if j < n or j+n >= len(c):
        return False

    col = 2 if side == 1 else 3

    return all(
        side*(c[j][col]-c[k][col]) > 0
        for k in range(j-n, j+n+1)
        if k != j
    )


# ==========================================
# SMART MONEY ENGINE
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

    highs, lows, events, pools, zones = [], [], [], [], []

    sweeps = {1: -1000, -1: -1000}
    trail_hi = trail_lo = None

    closes = [r[4] for r in c]

    for i, (t, o, h, l, p, vol) in enumerate(c):
        a = atrs[i]

        for n, structure, kind in (
            (SWING_LEN, swing, 'SWING'),
            (INTERNAL_LEN, internal, 'INTERNAL')
        ):
            j = i-n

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

                (highs if side == 1 else lows).append(
                    (value, j)
                )

                if (
                    previous is not None
                    and abs(value-previous[0])
                    <= a*EQ_TOLERANCE
                ):
                    level = (
                        max(value, previous[0])
                        if side == 1
                        else min(value, previous[0])
                    )

                    dead = False

                    for k in range(j+1, i):
                        old = c[k]
                        wick = old[2 if side == 1 else 3]

                        if side*(old[4]-level) > 0:
                            dead = True
                            break

                        if side*(wick-level) > 0:
                            sweeps[-side] = max(
                                sweeps[-side], k
                            )
                            dead = True
                            break

                    if not dead:
                        match = next((
                            z for z in pools
                            if z['side'] == side
                            and abs(z['level']-level)
                            <= a*EQ_TOLERANCE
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

        for pool in pools[:]:
            side = pool['side']
            level = pool['level']
            wick = h if side == 1 else l

            if side*(p-level) > 0:
                pools.remove(pool)

            elif side*(wick-level) > 0:
                sweeps[-side] = i

                events.append({
                    'i': i,
                    'side': -side,
                    'type': (
                        'BSL SWEEP'
                        if side == 1
                        else 'SSL SWEEP'
                    ),
                    'level': level
                })

                pools.remove(pool)

        pools = pools[-6:]

        if i >= 2:
            if l-c[i-2][2] > a*FVG_MIN_ATR:
                zones.append(dict(
                    type='FVG',
                    side=1,
                    top=l,
                    bottom=c[i-2][2],
                    i=i,
                    grade='B',
                    touched=False
                ))

            if c[i-2][3]-h > a*FVG_MIN_ATR:
                zones.append(dict(
                    type='FVG',
                    side=-1,
                    top=c[i-2][3],
                    bottom=h,
                    i=i,
                    grade='B',
                    touched=False
                ))

        for z in zones[:]:
            if z['i'] == i:
                continue

            side = z['side']
            top = z['top']
            bottom = z['bottom']

            crossed = (
                p < bottom if side == 1 else p > top
            )

            filled = (
                l <= bottom if side == 1 else h >= top
            )

            if z['type'] == 'FVG' and filled:
                zones.remove(z)

                if ENABLE_IFVG and crossed:
                    zones.append(dict(
                        type='IFVG',
                        side=-side,
                        top=top,
                        bottom=bottom,
                        i=i,
                        grade='B',
                        touched=False
                    ))

                continue

            if (
                (z['type'] == 'OB' and filled)
                or (z['type'] == 'IFVG' and crossed)
            ):
                zones.remove(z)
                continue

            if (
                l <= top
                and h >= bottom
                and not z['touched']
            ):
                z['touched'] = True

                events.append(dict(
                    i=i,
                    side=side,
                    type=z['type']+' RETEST',
                    level=(top+bottom)/2,
                    grade=z['grade']
                ))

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
                    or side*(p-level[0]) <= 0
                ):
                    continue

                event_type = (
                    'CHOCH'
                    if structure['trend'] == -side
                    else 'BOS'
                )

                structure['trend'] = side
                structure[broken] = True

                events.append(dict(
                    i=i,
                    side=side,
                    type=kind+' '+event_type,
                    level=level[0]
                ))

                if kind != 'SWING':
                    continue

                opposite = structure[
                    'low' if side == 1 else 'high'
                ]

                if side == 1:
                    trail_lo = opposite[0] if opposite else l
                    trail_hi = h
                else:
                    trail_hi = opposite[0] if opposite else h
                    trail_lo = l

                if not ENABLE_OB:
                    continue

                start = max(
                    0, i-30,
                    opposite[1] if opposite else 0
                )

                for k in range(i-1, start-1, -1):
                    old = c[k]

                    if side*(old[4]-old[1]) >= 0:
                        continue

                    top, bottom = old[2], old[3]

                    score = int(any(
                        z['type'] == 'FVG'
                        and z['side'] == side
                        and bottom <= z['top']
                        and top >= z['bottom']
                        for z in zones
                    ))

                    score += int(
                        i-sweeps[side] <= SWEEP_WINDOW
                    )

                    if i >= 20:
                        baseline = sum(
                            x[5] for x in c[i-20:i]
                        ) / 20

                        score += int(
                            baseline > 0
                            and vol > baseline*1.5
                        )

                    score += int(
                        side*(p-ema(closes[:i+1], 50)) > 0
                    )

                    grade = (
                        'A' if score >= 2
                        else 'B' if score == 1
                        else 'C'
                    )

                    if not (
                        l < bottom if side == 1 else h > top
                    ):
                        zones.append(dict(
                            type='OB',
                            side=side,
                            top=top,
                            bottom=bottom,
                            i=i,
                            grade=grade,
                            touched=False
                        ))

                    break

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

        zones = [
            z
            for kind in ('OB', 'FVG', 'IFVG')
            for z in [
                item for item in zones
                if item['type'] == kind
            ][-5:]
        ]

    ote = None

    if (
        trail_hi is not None
        and trail_lo is not None
        and trail_hi > trail_lo
        and swing['trend'] != 0
    ):
        width = trail_hi-trail_lo

        ote = (
            (
                trail_hi-width*.786,
                trail_hi-width*.618
            )
            if swing['trend'] == 1
            else (
                trail_lo+width*.618,
                trail_lo+width*.786
            )
        )

    return dict(
        trend=swing['trend'],
        internal=internal['trend'],
        highs=highs,
        lows=lows,
        zones=zones,
        pools=pools,
        events=events,
        sweeps=sweeps,
        ote=ote,
        trail_hi=trail_hi,
        trail_lo=trail_lo,
        atr=atrs[-1],
        index=len(c)-1
    )


def recent_events(s, side, text, age=3):
    return [
        e for e in s['events']
        if e['side'] == side
        and text in e['type']
        and s['index']-e['i'] <= age
    ]


# ==========================================
# ENTRY ENGINE M15
# ==========================================

def entry_setup(side, frames, m, quote):
    s15, s30, h1, h4 = (
        frames[k]
        for k in ('M15', 'M30', 'H1', 'H4')
    )

    p, previous = m[-1][4], m[-2][4]
    a = s15['atr']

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
        side*(p-m[-1][1]) > 0
        and side*(p-previous) > 0
    )

    body = abs(p-m[-1][1])

    bos = recent_events(s15, side, 'BOS', 2)
    choch = recent_events(s15, side, 'CHOCH', 3)

    fresh_break = any(
        e['i'] == s15['index']
        for e in bos+choch
    )

    swept = all(
        s['index']-s['sweeps'][side] <= 5
        for s in (s15, s30)
    )

    touched = []

    for tf in ('M15', 'M30', 'H1', 'H4'):
        s = frames[tf]

        for z in s['zones']:
            if z['side'] != side:
                continue

            if not {
                'OB': ENABLE_OB,
                'FVG': ENABLE_FVG,
                'IFVG': ENABLE_IFVG
            }[z['type']]:
                continue

            if z['type'] == 'OB' and z['grade'] == 'C':
                continue

            if tf == 'M15' and z['i'] >= s['index']:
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

            edge = (
                z['bottom'] if side == 1 else z['top']
            )

            if hit and valid and side*(quote-edge) >= 0:
                touched.append({**z, 'tf': tf})

    ote_hit = any(
        s['trend'] == side
        and s['ote'] is not None
        and s['ote'][0] <= p <= s['ote'][1]
        for s in (s15, s30)
    )

    broken_levels = []

    for s in (s15, s30):
        levels = s[
            'highs' if side == 1 else 'lows'
        ][-8:]

        for level, j in levels:
            if not any(
                side*(m[k-1][4]-level) <= 0
                and side*(m[k][4]-level) > .05*a
                for k in range(len(m)-6, len(m)-1)
            ):
                continue

            wick = m[-1][3 if side == 1 else 2]

            if (
                abs(wick-level) <= .30*a
                and side*(p-level) > .05*a
            ):
                broken_levels.append(level)

    internal = s15['internal'] == side

    strategies = {
        'BOS CONTINUATION':
            ENABLE_BOS and trend_ok
            and bool(bos) and fresh_break
            and confirmation,

        'CHOCH REVERSAL':
            ENABLE_CHOCH and ENABLE_REVERSAL
            and bool(choch) and swept
            and confirmation and internal,

        'LIQUIDITY SWEEP':
            ENABLE_SWEEP and swept
            and confirmation and bool(bos or choch),

        'ORDER BLOCK RETEST':
            ENABLE_OB and trend_ok
            and confirmation and internal
            and any(z['type'] == 'OB' for z in touched),

        'FVG RETEST':
            ENABLE_FVG and trend_ok
            and confirmation and internal
            and any(z['type'] == 'FVG' for z in touched),

        'IFVG RETEST':
            ENABLE_IFVG and confirmation and internal
            and (trend_ok or (bool(choch) and swept))
            and any(z['type'] == 'IFVG' for z in touched),

        'OTE PULLBACK':
            ENABLE_OTE and trend_ok and ote_hit
            and confirmation and internal,

        (
            'RESISTANCE BREAKOUT'
            if side == 1
            else 'SUPPORT BREAKOUT'
        ):
            ENABLE_BREAKOUT and trend_ok
            and bool(broken_levels)
            and confirmation and body >= .25*a
    }

    values = [r[4] for r in m]

    correction = any(
        side*(values[i]-values[i-1]) < 0
        for i in range(len(values)-5, len(values)-1)
    )

    strategies['TREND CONTINUATION'] = (
        ENABLE_CONTINUATION
        and trend_ok
        and internal
        and correction
        and confirmation
        and body >= .35*a
        and side*(p-ema(values, 20)) > 0
    )

    rejected = []

    for z in touched:
        edge = (
            z['top'] if side == 1 else z['bottom']
        )

        invalid_edge = (
            z['bottom'] if side == 1 else z['top']
        )

        for j in range(len(m)-3, len(m)):
            r = m[j]

            if not (
                r[3] <= z['top']
                and r[2] >= z['bottom']
            ):
                continue

            if any(
                side*(b[4]-invalid_edge) < 0
                for b in m[j:]
            ):
                continue

            if (
                side*(p-edge) < .10*a
                or side*(quote-edge) < 0
            ):
                continue

            if side*(quote-edge) > 1.5*a:
                continue

            if not confirmation or body < .20*a:
                continue

            rejected.append(z)
            break

    rejection = (
        ENABLE_ZONE_REJECTION
        and trend_ok
        and bool(rejected)
    )

    strategies['ZONE REJECTION'] = rejection

    print(
        f'{label}: confirmation={confirmation} '
        f'internal={internal} '
        f'body_ATR={body/a:.2f} '
        f'rejection_zones={len(rejected)}'
    )

    active = [
        name for name, valid in strategies.items()
        if valid
    ]

    print(
        f'{label}: trend={trend_ok} '
        f'BOS={bool(bos)} CHOCH={bool(choch)} '
        f'SWEEP={swept} ZONES={len(touched)} '
        f'OTE={ote_hit}'
    )

    for name, valid in strategies.items():
        print(f'{label}: {name}={valid}')

    if not active:
        return None

    k = stochastic(m)
    strength = rsi(values)

    extreme = (
        (side == -1 and (k < 20 or strength < 30))
        or (side == 1 and (k > 80 or strength > 70))
    )

    if extreme and not (
        broken_levels
        or (touched and internal and confirmation)
        or (swept and choch)
        or rejection
    ):
        print(
            f'{label}: extreme oscillator '
            'without confirmation'
        )
        return None

    score = (
        len(active)*2
        + sum(
            int(s['trend'] == side)
            for s in (h1, h4, s15)
        )
        + int(swept)
        + int(ote_hit)
        + int(any(
            z['type'] == 'OB'
            and z['grade'] == 'A'
            for z in touched
        ))
    )

    if rejection:
        score += int(s30['trend'] == side)
        score += int(any(
            z['tf'] in ('H1', 'H4')
            for z in rejected
        ))

    print(f'{label}: SCORE={score} / {MIN_SCORE}')

    return dict(
        side=side,
        strategies=active,
        score=score,
        zones=touched,
        swept=swept,
        ote=ote_hit
    )


# ==========================================
# RISK AND TARGET ENGINE
# ==========================================

def build_trade(setup, frames, m, quote):
    side = setup['side']
    p = round(quote, 2)
    a = frames['M15']['atr']

    label = 'BUY' if side == 1 else 'SELL'

    if a <= 0:
        return None

    anchors = [
        r[3 if side == 1 else 2]
        for r in m[-6:]
    ]

    for z in setup['zones']:
        level = (
            z['bottom'] if side == 1 else z['top']
        )

        if 0 < side*(p-level) <= 2*a:
            anchors.append(level)

    anchor = (
        min(anchors) if side == 1 else max(anchors)
    )

    sl = round(anchor-side*SL_BUFFER_ATR*a, 2)
    distance = side*(p-sl)

    if distance <= 0:
        return None

    for tf in ('M15', 'M30', 'H1', 'H4'):
        for z in frames[tf]['zones']:
            if (
                z['side'] != -side
                or (
                    z['type'] == 'OB'
                    and z['grade'] == 'C'
                )
            ):
                continue

            if z['bottom'] <= p <= z['top']:
                print(
                    f'{label}: BLOCKED inside '
                    f'opposing {tf} {z["type"]}'
                )
                return None

            edge = (
                z['bottom'] if side == 1 else z['top']
            )

            if 0 < side*(edge-p) < max(.5*a, distance):
                print(
                    f'{label}: BLOCKED near '
                    f'opposing {tf} {z["type"]}'
                )
                return None

    candidates = []

    for tf in ('M15', 'M30', 'H1', 'H4'):
        s = frames[tf]

        candidates.extend(
            x[0] for x in s[
                'highs' if side == 1 else 'lows'
            ][-20:]
        )

        candidates.extend(
            pool['level']
            for pool in s['pools']
            if pool['side'] == side
        )

        candidates.extend(
            z['bottom'] if side == 1 else z['top']
            for z in s['zones']
            if z['side'] == -side
        )

        candidates.append(
            s['trail_hi'] if side == 1 else s['trail_lo']
        )

    candidates = sorted(
        set(
            round(x-side*.10*a, 2)
            for x in candidates
            if x is not None
        ),
        reverse=side == -1
    )

    levels = []

    for x in candidates:
        if (
            .30*a <= side*(x-p) <= 6*distance
            and (
                not levels
                or abs(x-levels[-1]) >= TP_GAP_ATR*a
            )
        ):
            levels.append(x)

    print(f'{label}: {len(levels)} valid target levels')

    for count in range(
        min(MAX_TARGET_COUNT, len(levels)),
        MIN_TARGET_COUNT-1,
        -1
    ):
        units = math.floor(
            MAX_RISK /
            (distance*CONTRACT*count*LOT_STEP)
        )

        lot = round(units*LOT_STEP, 2)
        risk = distance*lot*CONTRACT*count

        while risk > MAX_RISK and lot >= LOT_STEP:
            lot = round(lot-LOT_STEP, 2)
            risk = distance*lot*CONTRACT*count

        if lot < LOT_STEP or risk <= 0:
            continue

        best = None
        best_rank = None

        for targets in combinations(levels[:18], count):
            profit = sum(
                abs(x-p)*lot*CONTRACT
                for x in targets
            )

            rr = profit/risk

            if (
                rr < MIN_RR
                or abs(targets[0]-p)*lot*CONTRACT
                < .20*risk
            ):
                continue

            rank = (
                abs(targets[-1]-p),
                abs(rr-MIN_RR),
                abs(targets[0]-p)
            )

            if best_rank is None or rank < best_rank:
                best_rank = rank

                best = dict(
                    targets=targets,
                    profit=profit,
                    rr=rr
                )

        if best is not None:
            print(
                f'{label}: ENTRY={p:.2f} '
                f'SL={sl:.2f} TARGETS={count} '
                f'LOT={lot:.2f} RISK=${risk:.2f} '
                f'RR=1:{best["rr"]:.2f}'
            )

            return {
                **setup,
                **best,
                'entry': p,
                'sl': sl,
                'lot': lot,
                'risk': risk,
                'target_count': count,
                'total_lot': round(lot*count, 2)
            }

        print(f'{label}: {count} targets failed RR filter')

    print(f'{label}: no valid target combination')
    return None


# ==========================================
# LIVE QUOTE
# ==========================================

def fresh_quote():
    query = urllib.parse.urlencode({
        'symbol': 'XAU/USD',
        'interval': '1min',
        'timezone': 'UTC',
        'apikey': os.environ['TWELVE_DATA_API_KEY']
    })

    obj = request(
        'https://api.twelvedata.com/quote?' + query
    )

    p = float(obj['close'])

    stamp = datetime.fromtimestamp(
        int(obj['timestamp']),
        timezone.utc
    )

    age = (
        datetime.now(timezone.utc)-stamp
    ).total_seconds()

    if (
        not math.isfinite(p)
        or p <= 0
        or not -10 <= age <= 120
    ):
        raise RuntimeError('Quote stale or invalid')

    if str(
        obj.get('is_market_open', 'true')
    ).lower() == 'false':
        raise RuntimeError('Market closed')

    print(
        f'QUOTE: {p:.2f} '
        f'UTC={stamp.isoformat()} '
        f'AGE={age:.0f}s | Twelve Data'
    )

    return p, stamp


# ==========================================
# ZONE REPORT
# ==========================================

def zone_report(frames, p, m):
    for side in (1, -1):
        label = 'BUY' if side == 1 else 'SELL'

        print(f'=== {label} ZONES ===')

        count = 0

        for tf, s in frames.items():
            ordered = sorted(
                s['zones'],
                key=lambda z: max(
                    z['bottom']-p,
                    p-z['top'],
                    0
                )
            )

            for z in ordered:
                if z['side'] != side:
                    continue

                lo, hi = z['bottom'], z['top']

                invalid = (
                    p < lo if side == 1 else p > hi
                )

                inside = lo <= p <= hi
                dist = max(lo-p, p-hi, 0)

                hit = (
                    m[-1][3] <= hi
                    and m[-1][2] >= lo
                )

                reaction = (
                    hit
                    and side*(m[-1][4]-m[-1][1]) > 0
                    and side*(m[-1][4]-m[-2][4]) > 0
                )

                status = (
                    'BREACHED (QUOTE)' if invalid
                    else 'INSIDE' if inside
                    else 'OUTSIDE'
                )

                print(
                    f'{tf} {z["type"]} {z["grade"]}: '
                    f'{lo:.2f}-{hi:.2f} | {status} | '
                    f'DIST={dist:.2f} | '
                    f'M15 REACTION={reaction} | '
                    f'PREVIOUS TOUCH={z["touched"]}'
                )

                count += 1

        print(f'{label} ZONES TOTAL: {count}')


# ==========================================
# MAIN
# ==========================================

def main():
    print(VERSION)

    if NOW.weekday() == 5 or (
        NOW.weekday() == 6 and NOW.hour < 22
    ):
        print('Weekend')
        return

    m = candles('15min', 15)
    bar_time = m[-1][0]

    data = {
        'M15': m,
        'M30': candles('30min', 30),
        'H1': candles('1h', 60),
        'H4': candles('4h', 240)
    }

    frames = {}

    for tf, c in data.items():
        s = frames[tf] = smart_money(c)

        trend = {
            1: 'BUY',
            -1: 'SELL',
            0: 'NEUTRAL'
        }[s['trend']]

        print(
            f'{tf}: TREND={trend} '
            f'OB={sum(z["type"]=="OB" for z in s["zones"])} '
            f'FVG={sum(z["type"]=="FVG" for z in s["zones"])} '
            f'IFVG={sum(z["type"]=="IFVG" for z in s["zones"])} '
            f'LIQ={len(s["pools"])}'
        )

    values = [r[4] for r in m]
    strength = rsi(values)
    k = stochastic(m)

    print(
        f'PRICE: {values[-1]:.2f}\n'
        f'RSI M15: {strength:.2f}\n'
        f'STOCH M15: {k:.2f}\n'
        f'ATR M15: {frames["M15"]["atr"]:.2f}'
    )

    print(
        'PRECHECK: closed M15 price; '
        'not an executable quote'
    )

    zone_report(frames, values[-1], m)

    candidates = []

    for side in (1, -1):
        setup = entry_setup(
            side, frames, m, values[-1]
        )

        label = 'BUY' if side == 1 else 'SELL'

        if setup is None:
            print(
                f'PRECHECK {label}: no qualifying strategy'
            )

        elif setup['score'] < MIN_SCORE:
            print(
                f'PRECHECK {label}: '
                f'SCORE {setup["score"]} < {MIN_SCORE}'
            )

        else:
            candidates.append(side)

            print(
                f'PRECHECK {label}: '
                f'candidate SCORE {setup["score"]}'
            )

    if not candidates:
        print(
            'NO SIGNAL: no qualifying preliminary setup; '
            'quote not requested'
        )
        return

    if state.get('bar') == bar_time.isoformat():
        print('NO SIGNAL: already sent for this bar')
        return

    if state.get('last'):
        last = datetime.fromisoformat(state['last'])

        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)

        if NOW-last < timedelta(minutes=COOLDOWN):
            print('NO SIGNAL: cooldown')
            return

    try:
        quote, quote_time = fresh_quote()

    except (
        RuntimeError,
        KeyError,
        ValueError,
        TypeError,
        ProviderLimit,
        urllib.error.URLError,
        TimeoutError
    ) as e:
        print(
            f'NO SIGNAL: quote unavailable '
            f'({type(e).__name__})'
        )
        return

    print('LIVE QUOTE ZONE RECHECK')

    zone_report(frames, quote, m)

    if (
        abs(quote-values[-1])
        > .35*frames['M15']['atr']
    ):
        print(
            'BLOCKED: quote moved too far '
            'from closed M15 confirmation'
        )
        return

    trades = []

    for side in candidates:
        setup = entry_setup(side, frames, m, quote)

        if setup is None:
            print(
                f'BLOCKED: {side} setup invalid '
                'at fresh quote'
            )
            continue

        if setup['score'] < MIN_SCORE:
            print(
                f'BLOCKED: SCORE '
                f'{setup["score"]} < {MIN_SCORE}'
            )
            continue

        trade = build_trade(setup, frames, m, quote)

        if trade is not None:
            trades.append(trade)

    if not trades:
        print('No qualifying setup')
        return

    if (
        len(trades) == 2
        and trades[0]['score'] == trades[1]['score']
    ):
        print('Conflicting BUY/SELL setups')
        return

    trade = max(
        trades,
        key=lambda x: (x['score'], x['rr'])
    )

    if (
        trade['score'] < MIN_SCORE
        or trade['rr'] < MIN_RR
        or trade['risk'] > MAX_RISK
    ):
        return

    direction = (
        '🟢 BUY'
        if trade['side'] == 1
        else '🔴 SELL'
    )

    p, sl, lot, risk, profit, rr = (
        trade[x]
        for x in (
            'entry', 'sl', 'lot',
            'risk', 'profit', 'rr'
        )
    )

    astana = datetime.now(timezone.utc).astimezone(
        timezone(timedelta(hours=5))
    )

    msg = (
        f'🏆 {VERSION}\n\n'
        f'{direction} XAUUSD\n'
        f'🚀 ENTRY: {p:.2f}\n'
        f'🛑 SL: {sl:.2f}\n\n'
    )

    for i, x in enumerate(trade['targets'], 1):
        msg += (
            f'TP{i}: {x:.2f} | '
            f'{lot:.2f} lot | '
            f'${abs(x-p)*lot*CONTRACT:.2f}\n'
        )

    msg += (
        f'\nTARGETS: {trade["target_count"]}'
        f'\nTOTAL LOT: {trade["total_lot"]:.2f}'
        f'\nRISK: ${risk:.2f}'
        f'\nRISK %: {risk/BALANCE*100:.2f}%'
        f'\nALL TP: ${profit:.2f}'
        f'\nRR: 1:{rr:.2f}'
        f'\nSCORE: {trade["score"]}'
        f'\n\nSTRATEGIES:\n'
    )

    msg += '\n'.join(trade['strategies'])

    msg += (
        f'\n\nRSI M15: {strength:.2f}'
        f'\nSTOCH M15: {k:.2f}'
        f'\nSWEEP: {"YES" if trade["swept"] else "NO"}'
        f'\nOTE: {"YES" if trade["ote"] else "NO"}'
    )

    for z in trade['zones'][:3]:
        msg += (
            f'\n{z["tf"]} {z["type"]} {z["grade"]}: '
            f'{z["bottom"]:.2f}-{z["top"]:.2f}'
        )

    msg += (
        f'\nQUOTE UTC: {quote_time:%H:%M:%S}'
        ' | Twelve Data'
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

    except (ProviderLimit, StaleData) as e:
        print(f'SKIP: {e}')

    except (TimeoutError, urllib.error.URLError) as e:
        print(
            f'SKIP: network error ({type(e).__name__})'
        )

    finally:
        save(CACHE, cache)
