import math, os, json, urllib.request, urllib.parse, urllib.error, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

VERSION = 'GOLD XAU PRO V12.2 AI TREND'
MAX_LOT, CONTRACT, BALANCE = .03, 100, 2000
MAX_RISK = BALANCE * .03
LOT_STEP = .01
MIN_RR = 1.5
STATE = Path('signal_state.json')
NOW = datetime.now(timezone.utc)

CACHE = Path('market_cache.json')

class ProviderLimit(Exception): pass

def load_cache():
    try: return json.loads(CACHE.read_text())
    except (OSError, ValueError): return {}

cache = load_cache()

def save_cache():
    tmp = CACHE.with_suffix('.tmp')
    tmp.write_text(json.dumps(cache))
    tmp.replace(CACHE)

def reserve_credit():
    now = time.time()
    day = datetime.now(timezone.utc).date().isoformat()
    budget = cache.setdefault('budget', {})
    if budget.get('day') != day:
        budget.update(day=day, count=0)
    recent = [t for t in cache.get('requests', []) if now-t<60]
    if len(recent)>=6 or budget['count']>=700:
        raise ProviderLimit('Local API budget reached')
    if now < cache.get('blocked_until', 0):
        raise ProviderLimit('API cooldown active')
    cache['requests'] = recent+[now]
    budget['count'] += 1
    save_cache()

def request(url, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={'Content-Type':'application/json'})
    market = url.startswith('https://api.twelvedata.com/')
    if market: reserve_credit()
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            obj = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 429 and market:
            cache['blocked_until'] = time.time()+300
            save_cache()
            raise ProviderLimit('Twelve Data HTTP 429; wait 5 minutes') from None
        raise RuntimeError(f'HTTP {e.code} from '+('Twelve Data' if market else 'Telegram')) from None
    if market and str(obj.get('code')) == '429':
        cache['blocked_until'] = time.time()+300
        save_cache()
        raise ProviderLimit('Twelve Data quota response; wait 5 minutes')
    if obj.get('status') == 'error' or obj.get('ok') is False:
        raise RuntimeError('Provider rejected request')
    return obj

def send(msg):
    request(
        'https://api.telegram.org/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/sendMessage',
        {
            'chat_id':os.environ['TELEGRAM_CHAT_ID'],
            'text':msg
        }
    )

def candles(interval, minutes):
    q = urllib.parse.urlencode(dict(
        symbol='XAU/USD',
        interval=interval,
        outputsize=240,
        timezone='UTC',
        apikey=os.environ['TWELVE_DATA_API_KEY']
    ))
    slot = int(NOW.timestamp())//(minutes*60)
    saved = cache.get(interval, {})
    if saved.get('slot') == slot and saved.get('rows'):
        rows = saved['rows']
        print(f'{interval}: cache hit')
    else:
        rows = request('https://api.twelvedata.com/time_series?'+q)['values']
        cache[interval] = {'slot':slot,'rows':rows}
        save_cache()
        print(f'{interval}: API refresh')
    out=[]
    for r in reversed(rows):
        t=datetime.fromisoformat(r['datetime']).replace(tzinfo=timezone.utc)
        if t+timedelta(minutes=minutes)<=NOW:
            out.append((t,*[float(r[k]) for k in ('open','high','low','close')]))
    if len(out)<205:
        raise RuntimeError('Insufficient candles')
    return out

def ema(v,n):
    a=v[0]
    for x in v[1:]:
        a += 2/(n+1)*(x-a)
    return a

def rsi(v,n=14):
    d=[b-a for a,b in zip(v,v[1:])]
    g=sum(max(x,0) for x in d[:n])/n
    l=sum(max(-x,0) for x in d[:n])/n
    for x in d[n:]:
        g=(g*(n-1)+max(x,0))/n
        l=(l*(n-1)+max(-x,0))/n
    return 100*g/(g+l) if g+l else 50

def atr(c):
    return sum(
        max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4]))
        for a,b in zip(c[-15:-1],c[-14:])
    )/14

def levels(c,side):
    i=2 if side==1 else 3
    return [
        r[i] for j,r in enumerate(c[2:-2],2)
        if all((r[i]-x[i])*side>=0 for x in c[j-2:j+3])
    ]

def main():
    if NOW.weekday()==5 or (NOW.weekday()==6 and NOW.hour<22):
        return

    state=json.loads(STATE.read_text()) if STATE.exists() else {}
    state['version']=VERSION

    m=candles('5min',5)

    if NOW-m[-1][0]>timedelta(minutes=12):
        print('Stale market')
        return

    if state.get('bar')==m[-1][0].isoformat():
        print('Signal already sent for this bar')
        return

    h1=candles('1h',60)
    h4=candles('4h',240)
    m30=candles('30min',30)
    m15=candles('15min',15)

    v=[r[4] for r in m]
    p=v[-1]
    a=atr(m15)

    if a<=0:
        return

    for side in (1,-1):

        def trend(c):
            x=[r[4] for r in c]
            return side*(ema(x,20)-ema(x,50))>0

        label = 'BUY' if side==1 else 'SELL'

        print(f'{label}: H1={trend(h1)} H4={trend(h4)} M30={trend(m30)}')

        if not trend(h1) or not (trend(h4) or trend(m30)):
            print(f'{label}: trend filter')
            continue

        strength=rsi(v)
        lo=min(r[3] for r in m[-14:])
        hi=max(r[2] for r in m[-14:])
        k=100*(p-lo)/(hi-lo) if hi>lo else 50

        print(f'{label}: RSI={strength:.2f} Stoch={k:.2f}')

        if not (40<=strength<=75 and k>=35 if side==1 else 25<=strength<=60 and k<=65):
            print(f'{label}: momentum filter')
            continue

        breakout=side*(p-(
            max(r[2] for r in m[-7:-1])
            if side==1 else
            min(r[3] for r in m[-7:-1])
        ))>0

        pullback=(
            side*(p-ema(v,20))>0
            and any(
                side*(r[4]-ema(v[:j],20))<=0
                for j,r in enumerate(m[-5:-1],len(m)-4)
            )
            and side*(p-v[-2])>0
        )

        if not (breakout or pullback):
            print(f'{label}: no breakout or pullback')
            continue

        sl=round((
            min(r[3] for r in m[-8:])
            if side==1 else
            max(r[2] for r in m[-8:])
        )-side*.35*a,2)

        distance=side*(p-sl)

        if distance<=0:
            print(f'{label}: invalid SL')
            continue

        lot=round(min(
            MAX_LOT,
            math.floor(
                MAX_RISK/(distance*CONTRACT*4*LOT_STEP)
            )*LOT_STEP
        ),2)

        risk=distance*lot*CONTRACT*4

        print(f'{label}: entry={p:.2f} SL={sl:.2f} distance={distance:.2f} lot={lot:.2f} risk={risk:.2f}')

        if lot<LOT_STEP or risk>MAX_RISK:
            print(f'{label}: minimum lot exceeds risk budget')
            continue

        candidates=sorted(
            set(
                round(x,2)
                for c in (m15,m30,h1,h4)
                for x in levels(c,side)
                if side*(x-p)>0
            ),
            reverse=side==-1
        )

        targets=[]

        for x in candidates:
            if side*(x-(targets[-1] if targets else p))>=.5*a:
                targets.append(x)

        if len(targets)<4:
            print(f'{label}: only {len(targets)} target levels')
            continue

        targets=[
            targets[round(i*(len(targets)-1)/3)]
            for i in range(4)
        ]

        profit=sum(abs(x-p)*lot*CONTRACT for x in targets)

        print(f'{label}: profit={profit:.2f} RR={profit/risk:.2f}')

        if profit/risk<MIN_RR:
            print(f'{label}: RR filter')
            continue

        if state.get('last') and NOW-datetime.fromisoformat(state['last'])<timedelta(minutes=30):
            print('Cooldown')
            return

        msg=f'{VERSION}\n'+(
            '🟢 BUY' if side==1 else '🔴 SELL'
        )+f' XAUUSD\nENTRY: {p:.2f}\nSL: {sl:.2f}\n'

        msg+='\n'.join(
            f'TP{i}: {x:.2f} | {lot:.2f} lot'
            for i,x in enumerate(targets,1)
        )

        msg+=(
            f'\nTotal lot: {lot*4:.2f}'
            f'\nRisk: ${risk:.2f} ({risk/BALANCE*100:.2f}%)'
            f'\nAll TP: ${profit:.2f}'
            '\nAfter TP1: manually move remaining SL to entry.'
            '\nSetup: '+('BREAKOUT' if breakout else 'PULLBACK')+
            '\nDEMO / untested strategy; verify broker quote.'
        )

        send(msg)

        state.update(
            last=NOW.isoformat(),
            bar=m[-1][0].isoformat()
        )

        STATE.write_text(json.dumps(state))
        return

    print('No qualifying setup')

if __name__=='__main__':
    try:
        main()
    except ProviderLimit as e:
        print(f'SKIP: {e}')
    except (TimeoutError, urllib.error.URLError) as e:
        print(f'SKIP: network error ({type(e).__name__})')
    finally:
        save_cache()
