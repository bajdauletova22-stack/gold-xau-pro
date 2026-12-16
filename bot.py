import math
import os
import json
import urllib.request
import urllib.parse
import urllib.error
import time

from datetime import datetime, timezone, timedelta
from pathlib import Path

# ==========================================
# GOLD XAU PRO V12.3
# TREND BREAKOUT
# ==========================================

VERSION = 'GOLD XAU PRO V12.3 TREND BREAKOUT'

BALANCE = 2000
CONTRACT = 100
MAX_LOT = 0.03
LOT_STEP = 0.01
MAX_RISK = BALANCE * 0.03
MIN_RR = 1.5

API_MINUTE_LIMIT = 6
API_DAILY_LIMIT = 700
COOLDOWN = 30

STATE = Path('signal_state.json')
CACHE = Path('market_cache.json')

NOW = datetime.now(timezone.utc)

# ==========================================
# API PROTECTION
# ==========================================

class ProviderLimit(Exception):
    pass


def load_cache():
    try:
        return json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}


cache = load_cache()


def save_cache():
    tmp = CACHE.with_suffix('.tmp')
    tmp.write_text(json.dumps(cache))
    tmp.replace(CACHE)


def reserve_credit():
    now = time.time()

    day = datetime.now(
        timezone.utc
    ).date().isoformat()

    budget = cache.setdefault('budget', {})

    if budget.get('day') != day:
        budget.update(day=day, count=0)

    recent = [
        t for t in cache.get('requests', [])
        if now - t < 60
    ]

    if len(recent) >= API_MINUTE_LIMIT:
        raise ProviderLimit('Minute API limit')

    if budget['count'] >= API_DAILY_LIMIT:
        raise ProviderLimit('Daily API limit')

    if now < cache.get('blocked_until', 0):
        raise ProviderLimit('API cooldown active')

    cache['requests'] = recent + [now]

    budget['count'] += 1

    save_cache()


def request(url, payload=None):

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

    market = url.startswith(
        'https://api.twelvedata.com/'
    )

    if market:
        reserve_credit()

    try:
        with urllib.request.urlopen(
            req, timeout=25
        ) as r:
            obj = json.load(r)

    except urllib.error.HTTPError as e:

        if e.code == 429 and market:

            cache['blocked_until'] = (
                time.time() + 300
            )

            save_cache()

            raise ProviderLimit(
                'Twelve Data HTTP 429'
            ) from None

        raise RuntimeError(
            f'HTTP {e.code} from ' +
            ('Twelve Data' if market else 'Telegram')
        ) from None

    if market and str(obj.get('code')) == '429':

        cache['blocked_until'] = time.time() + 300

        save_cache()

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

    q = urllib.parse.urlencode(dict(
        symbol='XAU/USD',
        interval=interval,
        outputsize=240,
        timezone='UTC',
        apikey=os.environ['TWELVE_DATA_API_KEY']
    ))

    slot = int(NOW.timestamp()) // (minutes * 60)

    saved = cache.get(interval, {})

    if saved.get('slot') == slot and saved.get('rows'):

        rows = saved['rows']

        print(f'{interval}: cache hit')

    else:

        rows = request(
            'https://api.twelvedata.com/time_series?' + q
        )['values']

        cache[interval] = {
            'slot': slot,
            'rows': rows
        }

        save_cache()

        print(f'{interval}: API refresh')

    out = []

    for r in reversed(rows):

        t = datetime.fromisoformat(
            r['datetime']
        ).replace(tzinfo=timezone.utc)

        if t + timedelta(minutes=minutes) <= NOW:

            out.append((
                t,
                *[
                    float(r[k])
                    for k in (
                        'open', 'high', 'low', 'close'
                    )
                ]
            ))

    if len(out) < 205:
        raise RuntimeError('Insufficient candles')

    return out


# ==========================================
# INDICATORS
# ==========================================

def ema(v, n):

    a = v[0]

    for x in v[1:]:
        a += 2 / (n + 1) * (x - a)

    return a


def rsi(v, n=14):

    d = [
        b - a
        for a, b in zip(v, v[1:])
    ]

    g = sum(max(x, 0) for x in d[:n]) / n
    l = sum(max(-x, 0) for x in d[:n]) / n

    for x in d[n:]:

        g = (g * (n - 1) + max(x, 0)) / n
        l = (l * (n - 1) + max(-x, 0)) / n

    return 100 * g / (g + l) if g + l else 50


def atr(c):

    return sum(
        max(
            b[2] - b[3],
            abs(b[2] - a[4]),
            abs(b[3] - a[4])
        )
        for a, b in zip(c[-15:-1], c[-14:])
    ) / 14


def levels(c, side):

    i = 2 if side == 1 else 3

    return [
        r[i]
        for j, r in enumerate(c[2:-2], 2)
        if all(
            (r[i] - x[i]) * side >= 0
            for x in c[j-2:j+3]
        )
    ]


# ==========================================
# MAIN ANALYSIS
# ==========================================

def main():

    print(VERSION)

    if (
        NOW.weekday() == 5
        or (
            NOW.weekday() == 6
            and NOW.hour < 22
        )
    ):
        print('Weekend')
        return

    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}

    state['version'] = VERSION

    m = candles('5min', 5)

    if NOW - m[-1][0] > timedelta(minutes=12):

        print('Stale market')
        return

    if state.get('bar') == m[-1][0].isoformat():

        print('Signal already sent for this bar')
        return

    h1 = candles('1h', 60)
    h4 = candles('4h', 240)
    m30 = candles('30min', 30)
    m15 = candles('15min', 15)

    v = [r[4] for r in m]

    p = v[-1]

    a = atr(m15)

    if a <= 0:
        return

    print(f'PRICE: {p:.2f}')
    print(f'ATR M15: {a:.2f}')

    # BUY AND SELL

    for side in (1, -1):

        def trend(c):

            x = [r[4] for r in c]

            return side * (
                ema(x, 20) - ema(x, 50)
            ) > 0

        label = 'BUY' if side == 1 else 'SELL'

        print(
            f'{label}: H1={trend(h1)} '
            f'H4={trend(h4)} '
            f'M30={trend(m30)}'
        )

        if not trend(h1) or not (
            trend(h4) or trend(m30)
        ):

            print(f'{label}: trend filter')
            continue

        strength = rsi(v)

        lo = min(r[3] for r in m[-14:])
        hi = max(r[2] for r in m[-14:])

        k = (
            100 * (p - lo) / (hi - lo)
            if hi > lo else 50
        )

        print(
            f'{label}: RSI={strength:.2f} '
            f'Stoch={k:.2f}'
        )

        momentum_ok = (
            40 <= strength <= 75 and k >= 35
            if side == 1
            else 25 <= strength <= 60 and k <= 65
        )

        if not momentum_ok:

            print(f'{label}: momentum filter')
            continue

        # ==================================
        # STRATEGY 1: BREAKOUT
        # ==================================

        breakout = side * (
            p - (
                max(r[2] for r in m[-7:-1])
                if side == 1
                else min(r[3] for r in m[-7:-1])
            )
        ) > 0

        # ==================================
        # STRATEGY 2: PULLBACK
        # ==================================

        pullback = (
            side * (p - ema(v, 20)) > 0

            and any(
                side * (
                    r[4] - ema(v[:j], 20)
                ) <= 0

                for j, r in enumerate(
                    m[-5:-1], len(m)-4
                )
            )

            and side * (p - v[-2]) > 0
        )

        # ==================================
        # STRATEGY 3 / 4:
        # SUPPORT / RESISTANCE BREAKOUT
        # ==================================

        structure_break = False

        for tf in (m15, m30):

            history = [
                r for r in tf
                if r[0] < (
                    m[-1][0] - timedelta(minutes=30)
                )
            ][-40:]

            for level in levels(history, side):

                crossed = (
                    side * (v[-2] - level) <= 0

                    and side * (p - level) > 0
                )

                if crossed:

                    structure_break = True

                    print(
                        f'{label}: LEVEL BREAK '
                        f'{level:.2f}'
                    )

                    break

        support_breakout = (
            side == -1 and structure_break
        )

        resistance_breakout = (
            side == 1 and structure_break
        )

        # ==================================
        # STRATEGY 5: TREND CONTINUATION
        # ==================================

        correction = any(
            side * (v[i] - v[i-1]) < 0
            for i in range(len(v)-5, len(v)-1)
        )

        body = abs(m[-1][4] - m[-1][1])

        continuation = (
            trend(h1)

            and trend(m30)

            and correction

            and side * (p - m[-1][1]) > 0

            and side * (p - v[-2]) > 0

            and side * (p - ema(v, 20)) > 0

            and body >= 0.20 * atr(m)
        )

        # ==================================
        # STRATEGY SELECTION
        # ==================================

        setups = {
            'BREAKOUT': breakout,
            'PULLBACK': pullback,
            'SUPPORT BREAKOUT': support_breakout,
            'RESISTANCE BREAKOUT': resistance_breakout,
            'TREND CONTINUATION': continuation
        }

        active = [
            name
            for name, valid in setups.items()
            if valid
        ]

        for name, valid in setups.items():

            print(f'{label}: {name} = {valid}')

        if not active:

            print(f'{label}: no entry setup')
            continue

        strategy = ' + '.join(active)

        print(f'{label}: SETUP FOUND: {strategy}')

        # ==================================
        # STOP LOSS
        # ==================================

        sl = round(
            (
                min(r[3] for r in m[-8:])
                if side == 1
                else max(r[2] for r in m[-8:])
            ) - side * 0.35 * a,
            2
        )

        distance = side * (p - sl)

        if distance <= 0:

            print(f'{label}: invalid SL')
            continue

        # ==================================
        # DYNAMIC LOT
        # ==================================

        lot = round(
            min(
                MAX_LOT,

                math.floor(
                    MAX_RISK /
                    (
                        distance *
                        CONTRACT *
                        4 *
                        LOT_STEP
                    )
                ) * LOT_STEP
            ),
            2
        )

        risk = distance * lot * CONTRACT * 4

        print(
            f'{label}: ENTRY={p:.2f} '
            f'SL={sl:.2f} '
            f'LOT={lot:.2f} '
            f'RISK=${risk:.2f}'
        )

        if lot < LOT_STEP or risk > MAX_RISK:

            print(f'{label}: risk filter')
            continue

        # ==================================
        # TAKE PROFIT LEVELS
        # ==================================

        candidates = sorted(
            set(
                round(x, 2)

                for c in (m15, m30, h1, h4)

                for x in levels(c, side)

                if side * (x - p) > 0
            ),
            reverse=side == -1
        )

        targets = []

        for x in candidates:

            if side * (
                x - (targets[-1] if targets else p)
            ) >= 0.5 * a:

                targets.append(x)

        if len(targets) < 4:

            print(
                f'{label}: only '
                f'{len(targets)} target levels'
            )

            continue

        targets = [
            targets[
                round(i * (len(targets)-1) / 3)
            ]
            for i in range(4)
        ]

        profit = sum(
            abs(x - p) * lot * CONTRACT
            for x in targets
        )

        rr = profit / risk

        print(
            f'{label}: PROFIT=${profit:.2f} '
            f'RR={rr:.2f}'
        )

        if rr < MIN_RR:

            print(f'{label}: RR filter')
            continue

        # ==================================
        # SIGNAL COOLDOWN
        # ==================================

        if state.get('last'):

            last = datetime.fromisoformat(
                state['last']
            )

            if NOW - last < timedelta(
                minutes=COOLDOWN
            ):

                print('Cooldown')
                return

        # ==================================
        # TELEGRAM SIGNAL
        # ==================================

        direction = (
            '🟢 BUY' if side == 1
            else '🔴 SELL'
        )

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

        for i, x in enumerate(targets, 1):

            tp_profit = (
                abs(x - p) * lot * CONTRACT
            )

            msg += (
                f'TP{i}: {x:.2f} | '
                f'{lot:.2f} lot | '
                f'${tp_profit:.2f}\n'
            )

        msg += (
            f'\nTOTAL LOT: {lot*4:.2f}'
            f'\nRISK: ${risk:.2f}'
            f'\nRISK %: {risk/BALANCE*100:.2f}%'
            f'\nALL TP: ${profit:.2f}'
            f'\nRR: 1:{rr:.2f}'
            f'\n\nSTRATEGY: {strategy}'
            f'\nRSI M5: {strength:.2f}'
            f'\nSTOCH M5: {k:.2f}'
            '\n\nПосле TP1: вручную в безубыток'
            '\n\nDEMO / TEST SIGNAL'
            f'\nАстана: {astana:%d.%m.%Y %H:%M}'
        )

        send(msg)

        state.update(
            last=NOW.isoformat(),
            bar=m[-1][0].isoformat()
        )

        STATE.write_text(json.dumps(state))

        print('TELEGRAM SIGNAL SENT')

        return

    print('No qualifying setup')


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

        save_cache()
