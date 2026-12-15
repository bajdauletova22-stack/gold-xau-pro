import os, json, math, urllib.request, urllib.parse
from itertools import combinations
from pathlib import Path
from datetime import datetime, timezone, timedelta

VERSION='GOLD XAU PRO V11.0 INDEPENDENT SIGNALS'
BALANCE, CONTRACT, LOT=2000,100,.03
MAX_RISK=375
MIN_TARGET_PROFIT,MAX_TARGET_PROFIT,TARGET_PROFIT=500,700,600
MIN_SCORE,MAX_TARGETS,MIN_RR=7,5,1.5
API_LIMIT,MAX_AGE=800,300
SL_BUFFER_ATR,TP_BUFFER_ATR,TP_GAP_ATR=.50,.15,.30
SWEEP_MEMORY,CHOCH_MEMORY,RETEST_LOOKBACK=180,120,24
EQ_TOLERANCE_ATR=.15

ENABLE_LIQUIDITY_SWEEP=True
ENABLE_TREND_CONTINUATION=True
ENABLE_MOMENTUM_BREAKOUT=True
ENABLE_LIQUIDITY_REVERSAL=True
ENABLE_BREAKEVEN=True
ENABLE_TREND_PULLBACK=True
ENABLE_LEVEL_RECLAIM=True
ENABLE_EARLY_MOMENTUM=True
ENABLE_COUNTER_TREND_MOMENTUM=True

PULLBACK_MAX_MINUTES=60
PULLBACK_TOLERANCE_ATR=.25
COUNTER_MAX_RISK=60
EARLY_CHOCH_MINUTES=30
IMPULSE_MEMORY_MINUTES=15

ENABLE_EQH_EQL=True
ENABLE_HTF_LIQUIDITY=True
ENABLE_SESSION_LIQUIDITY=True

NOW=datetime.now(timezone.utc)
TS=NOW.timestamp()
STATE=Path('signal_state.json')
report=[]

try:
    state=json.loads(STATE.read_text())
except (OSError,ValueError):
    state={}

if not isinstance(state,dict):
    state={}

for k,v in [
    ('cache',{}),
    ('signals',[]),
    ('active',[]),
    ('history',[]),
    ('stats',{}),
    ('sweep_memory',{}),
    ('choch_memory',{}),
    ('impulse_memory',{})
]:
    state.setdefault(k,v)

for k in [
    'signals','closed','tp_hits','sl_hits',
    'be_hits','uncertain','profit','loss'
]:
    state['stats'].setdefault(k,0)

if state.get('day')!=NOW.strftime('%Y-%m-%d'):
    state.update(
        day=NOW.strftime('%Y-%m-%d'),
        requests=0
    )

def save():
    tmp=STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)

def log(s):
    print(s)
    report.append(str(s))

def mark(v):
    return 'YES' if v else 'NO'

def send(message):
    url=(
        'https://api.telegram.org/bot'
        +os.environ['TELEGRAM_BOT_TOKEN']
        +'/sendMessage'
    )

    req=urllib.request.Request(
        url,
        data=json.dumps({
            'chat_id':os.environ['TELEGRAM_CHAT_ID'],
            'text':message[:4096]
        }).encode(),
        headers={'Content-Type':'application/json'}
    )

    with urllib.request.urlopen(req,timeout=25) as r:
        result=json.load(r)

    if not result.get('ok'):
        raise RuntimeError('Telegram error')

def candles(interval,minutes):
    sec=minutes*60
    bucket=int(TS)//sec
    cached=state['cache'].get(interval,{})

    if cached.get('bucket')==bucket:
        rows=cached['rows']
    else:
        if state.get('requests',0)>=API_LIMIT:
            raise RuntimeError('API limit')

        state['requests']=state.get('requests',0)+1
        save()

        params=urllib.parse.urlencode({
            'symbol':'XAU/USD',
            'interval':interval,
            'outputsize':300,
            'timezone':'UTC',
            'apikey':os.environ['TWELVE_DATA_API_KEY']
        })

        with urllib.request.urlopen(
            'https://api.twelvedata.com/time_series?'+params,
            timeout=30
        ) as r:
            data=json.load(r)

        if 'values' not in data:
            raise RuntimeError('Market data unavailable')

        rows=[]

        for v in data['values']:
            dt=datetime.fromisoformat(v['datetime'])

            if not dt.tzinfo:
                dt=dt.replace(tzinfo=timezone.utc)

            t=dt.timestamp()

            if t+sec<=TS:
                row=dict(
                    t=t,
                    o=float(v['open']),
                    h=float(v['high']),
                    l=float(v['low']),
                    c=float(v['close'])
                )

                if all(
                    math.isfinite(row[k])
                    for k in ('o','h','l','c')
                ):
                    rows.append(row)

        rows=sorted(
            {x['t']:x for x in rows}.values(),
            key=lambda x:x['t']
        )

        state['cache'][interval]=dict(
            bucket=bucket,
            rows=rows
        )

        save()

    if len(rows)<220:
        raise RuntimeError('Insufficient candles')

    if not sec<=TS-rows[-1]['t']<=2*sec+180:
        raise RuntimeError('Stale market data '+interval)

    return rows

def ema(values,period):
    result=sum(values[:period])/period
    k=2/(period+1)

    for v in values[period:]:
        result+=(v-result)*k

    return result

def rsi(rows,period=14):
    changes=[
        b['c']-a['c']
        for a,b in zip(rows,rows[1:])
    ]

    gains=[max(x,0) for x in changes]
    losses=[max(-x,0) for x in changes]

    g=sum(gains[:period])/period
    l=sum(losses[:period])/period

    for a,b in zip(gains[period:],losses[period:]):
        g=(g*(period-1)+a)/period
        l=(l*(period-1)+b)/period

    return 100-100/(1+g/l) if l else (100 if g else 50)

def atr(rows,period=14):
    tr=[
        max(
            b['h']-b['l'],
            abs(b['h']-a['c']),
            abs(b['l']-a['c'])
        )
        for a,b in zip(rows,rows[1:])
    ]

    return sum(tr[-period:])/period

def stochastic(rows):
    raw=[]

    for i in range(13,len(rows)):
        w=rows[i-13:i+1]
        hi=max(x['h'] for x in w)
        lo=min(x['l'] for x in w)

        raw.append(
            100*(rows[i]['c']-lo)/(hi-lo)
            if hi>lo else 50
        )

    k=[
        sum(raw[i-2:i+1])/3
        for i in range(2,len(raw))
    ]

    return k[-1],sum(k[-3:])/3

def trend(rows):
    c=[x['c'] for x in rows]
    a,b=ema(c,20),ema(c,50)

    return 'BUY' if a>b else 'SELL' if a<b else None

def swings(rows,depth=2):
    highs=[]
    lows=[]

    for i in range(depth,len(rows)-depth):
        others=rows[i-depth:i]+rows[i+1:i+depth+1]

        if all(rows[i]['h']>x['h'] for x in others):
            highs.append(dict(
                price=rows[i]['h'],
                index=i,
                time=rows[i]['t']
            ))

        if all(rows[i]['l']<x['l'] for x in others):
            lows.append(dict(
                price=rows[i]['l'],
                index=i,
                time=rows[i]['t']
            ))

    return highs,lows

def bos(rows,i,side):
    h,l=swings(rows[max(0,i-60):i])
    a,b=rows[i-1]['c'],rows[i]['c']

    if side=='BUY':
        return bool(h and a<=h[-1]['price']<b)

    return bool(l and a>=l[-1]['price']>b)

def choch(rows,side,minutes,swept=None):
    key=f'{side}_{minutes}'
    memory=state['choch_memory']
    buy=side=='BUY'

    for i in range(
        len(rows)-1,
        max(10,len(rows)-26),
        -1
    ):
        h,l=swings(rows[max(0,i-60):i])

        if len(h)<2 or len(l)<2:
            continue

        h1,h2=h[-2]['price'],h[-1]['price']
        l1,l2=l[-2]['price'],l[-1]['price']
        a,b=rows[i-1]['c'],rows[i]['c']

        valid=(
            h2<h1 and l2<l1 and a<=h2<b
            if buy else
            h2>h1 and l2>l1 and a>=l2>b
        )

        if valid:
            event=dict(
                time=rows[i]['t']+minutes*60,
                level=h2 if buy else l2,
                invalidation=l2 if buy else h2
            )

            if event['time']>memory.get(key,{}).get('time',0):
                memory[key]=event

            break

    event=memory.get(key)

    if not event:
        return None

    invalid=any(
        (
            b['c']<event['invalidation']
            if buy else
            b['c']>event['invalidation']
        )
        for b in rows
        if b['t']>=event['time']
    )

    if not 0<=TS-event['time']<=CHOCH_MEMORY*60 or invalid:
        memory.pop(key,None)
        return None

    if swept and event['time']<swept['t']+900:
        return None

    return event

def liquidity_levels(rows,side,label,minutes):
    h,l=swings(rows)
    source=l if side=='BUY' else h
    levels=[]
    buy=side=='BUY'

    for p in source[-12:]:
        levels.append(dict(
            price=p['price'],
            label=label,
            available=rows[p['index']+2]['t']+minutes*60
        ))

    if ENABLE_EQH_EQL:
        for a,b in zip(source,source[1:]):
            if abs(a['price']-b['price'])<=max(
                .1,atr(rows)*EQ_TOLERANCE_ATR
            ):
                levels.append(dict(
                    price=min(a['price'],b['price'])
                    if buy else max(a['price'],b['price']),
                    label=('EQL ' if buy else 'EQH ')+label,
                    available=rows[b['index']+2]['t']+minutes*60
                ))

    return levels

def sweep(rows,side,h1,h4):
    buy=side=='BUY'
    memory=state['sweep_memory']

    for i in range(len(rows)-1,len(rows)-14,-1):
        b=rows[i]
        previous=rows[:i]

        levels=liquidity_levels(
            previous[-80:],side,'M15',15
        )

        if ENABLE_HTF_LIQUIDITY:
            for source,minutes,label in [
                (h1,60,'H1'),
                (h4,240,'H4')
            ]:
                closed=[
                    x for x in source
                    if x['t']+minutes*60<=b['t']
                ]

                if len(closed)>=20:
                    levels.extend(liquidity_levels(
                        closed[-80:],side,label,minutes
                    ))

        if ENABLE_SESSION_LIQUIDITY:
            day=datetime.fromtimestamp(
                b['t'],timezone.utc
            ).replace(
                hour=0,minute=0,second=0,microsecond=0
            ).timestamp()

            for label,start,end in [
                ('PREVIOUS DAY',-24,0),
                ('ASIA',0,8),
                ('LONDON',8,13),
                ('NEW YORK',13,21)
            ]:
                start,end=day+start*3600,day+end*3600

                if end>b['t']:
                    continue

                bars=[
                    x for x in previous
                    if start<=x['t']<end
                ]

                if len(bars)<(
                    80 if label=='PREVIOUS DAY'
                    else (end-start)/900
                ):
                    continue

                levels.append(dict(
                    price=min(x['l'] for x in bars)
                    if buy else max(x['h'] for x in bars),
                    label=label,
                    available=end
                ))

        matches=[]

        for level in levels:
            p=level['price']

            if level['available']>b['t']:
                continue

            if not (
                b['l']<p<b['c']
                if buy else b['h']>p>b['c']
            ):
                continue

            if any(
                (x['l']<p if buy else x['h']>p)
                for x in previous
                if x['t']>=level['available']
            ):
                continue

            matches.append(level)

        if matches:
            best=min(
                matches,
                key=lambda x:abs(x['price']-b['c'])
            )

            event=dict(
                b,
                level=best['price'],
                source=best['label'],
                liquidity='SSL' if buy else 'BSL'
            )

            if event['t']>memory.get(side,{}).get('t',0):
                memory[side]=event

            break

    event=memory.get(side)

    if not event:
        return None

    age=TS-event['t']-900

    invalid=any(
        (
            x['c']<event['l']
            if buy else x['c']>event['h']
        )
        for x in rows if x['t']>event['t']
    )

    if not 0<=age<=SWEEP_MEMORY*60 or invalid:
        memory.pop(side,None)
        return None

    log(
        f"{event['liquidity']} {event['source']} "
        f"Level: {event['level']:.2f} "
        f"Age: {age/60:.0f} min"
    )

    return event

def retest(rows,i,lo,hi,side):
    last=rows[-1]
    middle=rows[i+1:-1]

    if lo>=hi or last['l']>hi or last['h']<lo:
        return False

    if side=='BUY':
        return (
            last['c']>hi
            and last['c']>last['o']
            and all(x['l']>lo for x in middle)
        )

    return (
        last['c']<lo
        and last['c']<last['o']
        and all(x['h']<hi for x in middle)
    )

def setup(rows,side,swept=None,change=None):
    buy=side=='BUY'

    for i in range(
        len(rows)-2,
        max(10,len(rows)-RETEST_LOOKBACK-1)-1,
        -1
    ):
        b=rows[i]

        if swept and b['t']<swept['t']+900:
            continue

        if change and b['t']+300<change['time']:
            continue

        if not bos(rows,i,side):
            continue

        lo,hi=(
            (rows[i-2]['h'],b['l'])
            if buy else
            (b['h'],rows[i-2]['l'])
        )

        fvg=retest(rows,i,lo,hi,side)
        ob=False

        for x in reversed(rows[i-8:i]):
            if (
                x['c']<x['o']
                if buy else x['c']>x['o']
            ):
                ob=retest(rows,i,x['l'],x['h'],side)
                break

        if fvg or ob:
            return dict(i=i,fvg=fvg,ob=ob)

    log(f'{side}: BOS/RETEST not confirmed')
    return None

def impulse_at(rows,i,side):
    b=rows[i]
    a=atr(rows[:i])
    buy=side=='BUY'

    body=abs(b['c']-b['o'])
    rng=b['h']-b['l']

    h,l=swings(rows[max(0,i-60):i])
    levels=h if buy else l

    if a<=0 or not levels:
        return None,{}

    level=levels[-1]['price']
    dist=(b['c']-level)*(1 if buy else -1)

    checks={
        'BOS':bos(rows,i,side),
        'Direction':b['c']>b['o']
        if buy else b['c']<b['o'],
        'Impulse ATR':1<=body/a<=2.5,
        'Body ratio':rng>0 and body/rng>=.70,
        'Breakout distance':0<dist<=1.5*a
    }

    event=dict(
        t=b['t'],
        level=level,
        atr=a,
        high=b['h'],
        low=b['l'],
        close=b['c']
    )

    return (
        event if all(checks.values()) else None
    ),checks

def momentum(rows,side,filters_ok,change=None):
    memory=state.setdefault('impulse_memory',{})
    last=len(rows)-1
    buy=side=='BUY'
    direction=1 if buy else -1

    event,checks=impulse_at(rows,last,side)

    log(f'Momentum Filters: {mark(filters_ok)}')

    for k,v in checks.items():
        log(f'Momentum {k}: {mark(v)}')

    for i in range(last,max(60,last-4),-1):
        age=TS-rows[i]['t']-300

        if not 0<=age<=IMPULSE_MEMORY_MINUTES*60:
            continue

        candidate,_=impulse_at(rows,i,side)

        if candidate:
            old=memory.get(side)

            if not old or candidate['t']>=old['t']:
                memory[side]=candidate

            break

    event=memory.get(side)

    if not event:
        log('Impulse memory: NO')
        return None

    age=TS-event['t']-300

    indices=[
        i for i,b in enumerate(rows)
        if b['t']==event['t']
    ]

    if not 0<=age<=IMPULSE_MEMORY_MINUTES*60 or not indices:
        memory.pop(side,None)
        log('Impulse memory: expired')
        return None

    i=indices[0]
    future=rows[i+1:]
    b=rows[-1]
    level=event['level']
    a=event['atr']

    if any(
        (x['c']-level)*direction<=0
        or (
            x['l']<=event['low']
            if buy else x['h']>=event['high']
        )
        for x in future
    ):
        memory.pop(side,None)
        log('Impulse memory: invalidated')
        return None

    log(
        f'Impulse memory: YES | Age: {age/60:.1f} min '
        f'| BOS level: {level:.2f}'
    )

    if not filters_ok:
        return None

    if change and event['t']+300<change['time']:
        log('Impulse rejected: before CHOCH')
        return None

    if (
        not 0<(b['c']-level)*direction<=1.5*a
        or (b['c']-event['close'])*direction>a
    ):
        log('Impulse rejected: entry distance')
        return None

    if i!=last:
        directional=(b['c']-b['o'])*direction>0

        touched=(
            b['l']<=level+.25*a
            if buy else b['h']>=level-.25*a
        )

        confirmed=directional and (
            touched
            or (b['c']-event['close'])*direction>0
        )

        log(
            f'Impulse memory confirmation: {mark(confirmed)}'
        )

        if not confirmed:
            return None

    original=rows[i]

    return dict(
        i=i,
        fvg=original['l']>rows[i-2]['h']
        if buy else original['h']<rows[i-2]['l'],
        ob=False
    )

def trend_pullback(rows,side,change,st,r5o):
    buy=side=='BUY'
    b=rows[-1]
    a=atr(rows[:-1])
    i=len(rows)-1

    fresh=bool(
        change
        and 0<=TS-change['time']<=PULLBACK_MAX_MINUTES*60
    )

    log(
        f'Pullback filters: CHOCH={mark(fresh)} '
        f'Stoch={mark(st)} RSI M5={mark(r5o)}'
    )

    if not fresh or not st or not r5o or a<=0:
        return None

    level=change['level']
    tol=a*PULLBACK_TOLERANCE_ATR

    prior=[
        x for x in rows[-13:-1]
        if x['t']>=change['time']
    ]

    departed=any(
        x['c']>level+tol
        if buy else x['c']<level-tol
        for x in prior
    )

    touch=b['l']<=level+tol and b['h']>=level-tol

    reaction=(
        b['c']>level and b['c']>b['o']
        if buy else
        b['c']<level and b['c']<b['o']
    )

    distance=abs(b['c']-level)<=a
    direction=1 if buy else -1

    violations=[
        j for j,x in enumerate(prior)
        if (x['c']-level)*direction < -tol
    ]

    intact=not violations

    checks={
        'Departure':departed,
        'Retest':touch,
        'Reaction':reaction,
        'Entry distance':distance,
        'Level intact':intact
    }

    for k,v in checks.items():
        log(f'Pullback {k}: {mark(v)}')

    if all(checks.values()):
        return dict(
            i=i,fvg=False,ob=False,
            pullback_level=level,reclaimed=False
        )

    if not ENABLE_LEVEL_RECLAIM or intact:
        return None

    after=prior[violations[-1]+1:]

    recovered=next(
        (
            x for x in after
            if (x['c']-level)*direction>tol
        ),
        None
    )

    reclaim_checks={
        'Recovery close':bool(recovered),
        'Separate retest':bool(
            recovered and touch
            and b['t']>recovered['t']
        ),
        'Reaction':reaction,
        'Entry distance':distance,
        'Level restored':bool(
            recovered and all(
                (x['c']-level)*direction>=-tol
                for x in after
                if x['t']>=recovered['t']
            )
        )
    }

    for k,v in reclaim_checks.items():
        log(f'Level Reclaim {k}: {mark(v)}')

    if not all(reclaim_checks.values()):
        return None

    log('Level Reclaim: YES')

    return dict(
        i=i,fvg=False,ob=False,
        pullback_level=level,reclaimed=True
    )

def smart_stop(entry,side,structure,m5,m15,h1):
    a5,a15=atr(m5),atr(m15)
    buy=side=='BUY'

    if min(a5,a15)<=0:
        return None

    buffer=max(.20,a5*.50,a15*SL_BUFFER_ATR)

    def extreme(rows):
        return (
            min(x['l'] for x in rows)
            if buy else max(x['h'] for x in rows)
        )

    levels=[
        extreme(structure),
        extreme(m15[-3:])
    ]

    for tf,rows in [
        ('M15',m15[-40:]),
        ('H1',h1[-30:])
    ]:
        h,l=swings(rows)
        valid=[]

        for p in (l if buy else h):
            price=p['price']
            future=rows[p['index']+1:]

            if (
                (price<entry if buy else price>entry)
                and not any(
                    x['c']<price if buy else x['c']>price
                    for x in future
                )
            ):
                valid.append(price)

        if valid:
            levels.append(valid[-1])
            log(f'SL structure {tf}: {valid[-1]:.2f}')

    sl=(
        math.floor((min(levels)-buffer)*100)/100
        if buy else
        math.ceil((max(levels)+buffer)*100)/100
    )

    distance=entry-sl if buy else sl-entry
    risk=distance*LOT*CONTRACT*MAX_TARGETS

    log(f'Structure SL: {sl:.2f} | Risk: ${risk:.2f}')

    return sl if 0<risk<=MAX_RISK else None

def smart_targets(entry,side,m5,m15,h1,h4):
    buy=side=='BUY'
    direction=1 if buy else -1

    buffer=max(.20,atr(m5)*TP_BUFFER_ATR)
    gap=max(.50,atr(m15)*TP_GAP_ATR)

    levels=[]

    def add(price,label,score):
        if (price-entry)*direction>buffer+gap:
            levels.append(dict(
                price=price,label=label,score=score
            ))

    for tf,rows,weight in [
        ('M5',m5[-120:],1),
        ('M15',m15[-160:],2),
        ('H1',h1[-200:],3),
        ('H4',h4[-250:],4)
    ]:
        h,l=swings(rows)
        source=h if buy else l
        tolerance=max(buffer,atr(rows)*.10)

        for p in source:
            price=p['price']
            i=p['index']
            future=rows[i+1:]

            if any(
                x['c']>price+tolerance
                if buy else x['c']<price-tolerance
                for x in future
            ):
                continue

            touches=0
            touching=False

            for b in future:
                hit=(
                    b['l']<=price+tolerance
                    and b['h']>=price-tolerance
                )

                if hit and not touching:
                    touches+=1

                touching=hit

            freshness=(
                2 if len(rows)-i<=40
                else 1 if len(rows)-i<=100
                else 0
            )

            add(
                price,
                ('RESISTANCE ' if buy else 'SUPPORT ')+tf,
                weight+freshness+min(touches,3)
            )

        for a,b in zip(source,source[1:]):
            if abs(a['price']-b['price'])<=buffer:
                price=(a['price']+b['price'])/2

                if not any(
                    x['c']>price+buffer
                    if buy else x['c']<price-buffer
                    for x in rows[b['index']+1:]
                ):
                    add(
                        price,
                        ('EQH ' if buy else 'EQL ')+tf,
                        weight+2
                    )

    days={}

    for b in m15:
        day=datetime.fromtimestamp(
            b['t'],timezone.utc
        ).date()

        days.setdefault(day,[]).append(b)

    def add_extreme(bars,label,score):
        if not bars:
            return

        price=(
            max(x['h'] for x in bars)
            if buy else min(x['l'] for x in bars)
        )

        if not any(
            (
                x['c']>price+buffer
                if buy else x['c']<price-buffer
            )
            for x in m15
            if x['t']>bars[-1]['t']
        ):
            add(price,label,score)

    prev=sorted(
        d for d in days
        if d<NOW.date() and len(days[d])>=80
    )

    if prev:
        add_extreme(days[prev[-1]],'PREVIOUS DAY',5)

    for label,start,end in [
        ('ASIA',0,8),
        ('LONDON',8,13),
        ('NEW YORK',13,21)
    ]:
        if NOW.hour<end:
            continue

        bars=[
            x for x in days.get(NOW.date(),[])
            if start<=datetime.fromtimestamp(
                x['t'],timezone.utc
            ).hour<end
        ]

        if len(bars)==(end-start)*4:
            add_extreme(bars,label,4)

    levels.sort(key=lambda x:abs(x['price']-entry))
    groups=[]

    for level in levels:
        if groups and abs(
            level['price']-groups[-1][0]['price']
        )<gap:
            groups[-1].append(level)
        else:
            groups.append([level])

    pool=[]

    for group in groups:
        nearest=group[0]['price']
        best=max(group,key=lambda x:x['score'])

        strength=best['score']+min(
            3,len({x['label'] for x in group})-1
        )

        tp=(
            math.floor((nearest-buffer)*100)/100
            if buy else
            math.ceil((nearest+buffer)*100)/100
        )

        distance=(tp-entry)*direction
        profit=round(distance*LOT*CONTRACT,2)

        if (
            distance<=0
            or profit>=MAX_TARGET_PROFIT
            or any(abs(tp-x['price'])<gap for x in pool)
        ):
            continue

        pool.append(dict(
            price=tp,
            label=best['label'],
            strength=strength,
            profit=profit
        ))

    log(f'Structural targets: {len(pool)}')

    best_targets=[]
    best_rank=None

    for tail in combinations(pool[2:],3):
        targets=pool[:2]+list(tail)
        total=round(sum(x['profit'] for x in targets),2)

        if not MIN_TARGET_PROFIT<=total<=MAX_TARGET_PROFIT:
            continue

        rank=(
            sum(x['strength'] for x in targets),
            -abs(total-TARGET_PROFIT),
            -targets[-1]['profit']
        )

        if best_rank is None or rank>best_rank:
            best_rank=rank
            best_targets=targets

    if not best_targets:
        log('Rejected: no structural TP combination for $500-$700')

    return best_targets

def book_result(amount):
    key='profit' if amount>=0 else 'loss'
    state['stats'][key]+=abs(amount)

def finish_signal(s,reason):
    s.update(closed=True,result=reason)
    state['stats']['closed']+=1
    state['history'].append(s)
    state['history']=state['history'][-500:]

    log(
        f"Model signal {s['id']} closed: {reason}"
    )

def reconcile(m5):
    for s in state['active']:
        if s.get('closed'):
            continue

        buy=s['side']=='BUY'

        for b in m5:
            if b['t']<s['cursor']:
                continue

            if b['t']>s['cursor']:
                if not s.get('gap_reported'):
                    state['stats']['uncertain']+=1
                    s['gap_reported']=True

                s['uncertain']=True
                log('History gap: model result uncertain')

            stop_hit=(
                b['l']<=s['sl']
                if buy else b['h']>=s['sl']
            )

            if stop_hit:
                be=s.get('be',False)

                if not s.get('uncertain'):
                    amount=(
                        (s['sl']-s['entry'])
                        *(1 if buy else -1)
                        *len(s['remaining'])
                        *LOT*CONTRACT
                    )

                    book_result(amount)

                    state['stats'][
                        'be_hits' if be else 'sl_hits'
                    ]+=1

                finish_signal(
                    s,
                    'UNCERTAIN' if s.get('uncertain')
                    else 'BE' if be else 'SL'
                )

                break

            while s['remaining']:
                tp=s['remaining'][0]

                hit=(
                    b['h']>=tp
                    if buy else b['l']<=tp
                )

                if not hit:
                    break

                s['remaining'].pop(0)
                s['hits']=s.get('hits',0)+1

                log(
                    f"Model {s['id']} TP{s['hits']}: {tp:.2f}"
                )

                if not s.get('uncertain'):
                    state['stats']['tp_hits']+=1

                    book_result(
                        abs(tp-s['entry'])*LOT*CONTRACT
                    )

                    if ENABLE_BREAKEVEN and s['hits']==1:
                        s['pending_be']=True

            if s.get('pending_be'):
                s.update(
                    sl=s['entry'],
                    be=True,
                    pending_be=False
                )

                log(f"Model {s['id']} SL moved to BE")

            s['cursor']=b['t']+300

            if not s['remaining']:
                finish_signal(
                    s,
                    'UNCERTAIN' if s.get('uncertain')
                    else 'ALL TP'
                )

                break

    state['active']=[
        s for s in state['active']
        if not s.get('closed')
    ]

    save()

def active_risk():
    total=0.0

    for s in state['active']:
        if s.get('closed'):
            continue

        direction=1 if s['side']=='BUY' else -1

        total+=(
            max(0,(s['entry']-s['sl'])*direction)
            *len(s['remaining'])
            *LOT*CONTRACT
        )

    return total

def main():
    broker=NOW+timedelta(hours=2)
    minutes=broker.hour*60+broker.minute

    if (
        broker.weekday()>=5
        or not 61<=minutes<(
            1437 if broker.weekday()==4 else 1438
        )
    ):
        log('Market closed')
        return

    m5=candles('5min',5)

    # Сопровождение всех старых сигналов
    reconcile(m5)

    # V11.0: активные сигналы не блокируют анализ
    log(f"Active model signals: {len(state['active'])}")
    log(f'Total open model risk: ${active_risk():.2f}')
    log('Independent signals: ON')
    log('Continuous market analysis: ON')

    entry=round(m5[-1]['c'],2)
    age=TS-m5[-1]['t']-300

    log('Market data OK')
    log(f'XAUUSD: {entry:.2f}')
    log(f'Data age: {age:.0f}s')

    if not 0<=age<=MAX_AGE:
        log('Stale signal')
        return

    m15=candles('15min',15)
    h1=candles('1h',60)
    h4=candles('4h',240)

    t4,t1=trend(h4),trend(h1)

    ssl=sweep(m15,'BUY',h1,h4)
    bsl=sweep(m15,'SELL',h1,h4)

    log(f'H4: {t4}')
    log(f'H1: {t1}')
    log('SSL sweep: '+mark(ssl))
    log('BSL sweep: '+mark(bsl))

    e200=ema([x['c'] for x in m5],200)

    r1,r15,r5=rsi(h1),rsi(m15),rsi(m5)

    k5,d5=stochastic(m5)
    k15,d15=stochastic(m15)

    log(f'EMA200: {e200:.2f}')
    log(f'RSI H1/M15/M5: {r1:.1f}/{r15:.1f}/{r5:.1f}')
    log(f'STOCH M5: {k5:.1f}/{d5:.1f}')
    log(f'STOCH M15: {k15:.1f}/{d15:.1f}')
    log(f'ATR M15: {atr(m15):.2f}')

    candidates=[]

    for side in ['BUY','SELL']:
        buy=side=='BUY'
        reversal=not(t4==side and t1==side)
        swept=ssl if buy else bsl

        eo=entry>e200 if buy else entry<e200
        ro=r1>50 if buy else r1<50

        r15o=(
            45<=r15<=75 if buy else 25<=r15<=55
        )

        r5o=(
            45<=r5<=80 if buy else 20<=r5<=55
        )

        st=(
            k5>d5 and k15>d15
            if buy else k5<d5 and k15<d15
        )

        mo=(
            50<=r15<=75 and 55<=r5<=70
            if buy else
            25<=r15<=50 and 30<=r5<=45
        )

        changes=[
            choch(m15,side,15,swept if reversal else None),
            choch(m5,side,5,swept if reversal else None)
        ]

        change=max(
            (x for x in changes if x),
            key=lambda x:x['time'],
            default=None
        )

        ch=bool(change)

        log(f'Analysis side: {side}')
        log(f'Reversal mode: {mark(reversal)}')
        log(f'CHOCH: {mark(ch)}')
        log(f'EMA filter: {mark(eo)}')
        log(f'Stochastic: {mark(st)}')

        if change:
            log(
                f"CHOCH level: {change['level']:.2f} "
                f"Age: {(TS-change['time'])/60:.0f} min"
            )

        setups=[]

        # STRATEGY 1: LIQUIDITY REVERSAL

        if reversal:
            if (
                ENABLE_LIQUIDITY_REVERSAL
                and swept and ch and st
            ):
                result=setup(m5,side,swept,change)

                if result:
                    setups.append(
                        ('LIQUIDITY REVERSAL',result)
                    )
            else:
                log(
                    f'Reversal conditions: Sweep={mark(swept)} '
                    f'CHOCH={mark(ch)} Stoch={mark(st)}'
                )

        else:

            # STRATEGY 2: LIQUIDITY SWEEP

            if ENABLE_LIQUIDITY_SWEEP and swept:
                result=setup(m5,side,swept)

                if result:
                    setups.append(
                        ('LIQUIDITY SWEEP',result)
                    )

            # STRATEGY 3: TREND CONTINUATION

            if (
                ENABLE_TREND_CONTINUATION
                and eo and ro and r15o
            ):
                result=setup(m5,side)

                if result:
                    setups.append(
                        ('TREND CONTINUATION',result)
                    )

            # STRATEGY 4: MOMENTUM BREAKOUT

            if ENABLE_MOMENTUM_BREAKOUT:
                result=momentum(
                    m5,side,eo and ro and mo
                )

                if result:
                    setups.append(
                        ('MOMENTUM BREAKOUT',result)
                    )

        fresh_ch=bool(
            change and
            0<=TS-change['time']<=EARLY_CHOCH_MINUTES*60
        )

        # STRATEGY 5: EARLY MOMENTUM

        if not reversal and ENABLE_EARLY_MOMENTUM:
            early_ok=fresh_ch and st and r5o

            log(
                f'Early Momentum filters: '
                f'CHOCH={mark(fresh_ch)} '
                f'Stoch={mark(st)} RSI M5={mark(r5o)}'
            )

            if early_ok:
                result=momentum(m5,side,True,change)

                if result:
                    setups.append(
                        ('EARLY MOMENTUM',result)
                    )

        # STRATEGY 6: COUNTER TREND MOMENTUM

        if (
            reversal
            and ENABLE_COUNTER_TREND_MOMENTUM
            and t4 and t1
            and t4==t1 and t4!=side
        ):
            counter_ok=fresh_ch and st and eo and ro and mo

            log(
                f'Counter Momentum filters: '
                f'CHOCH={mark(fresh_ch)} '
                f'Stoch={mark(st)} EMA={mark(eo)} '
                f'RSI H1={mark(ro)} RSI impulse={mark(mo)}'
            )

            if counter_ok:
                result=momentum(m5,side,True,change)

                if result:
                    setups.append(
                        ('COUNTER TREND MOMENTUM',result)
                    )

        # STRATEGY 7: TREND PULLBACK
        # STRATEGY 8: LEVEL RECLAIM

        if not reversal and ENABLE_TREND_PULLBACK:
            result=trend_pullback(
                m5,side,change,st,r5o
            )

            if result:
                mode=(
                    'LEVEL RECLAIM'
                    if result.get('reclaimed')
                    else 'TREND PULLBACK'
                )

                setups.append((mode,result))

        if not setups:
            log(f'{side}: no strategy setup')
            continue

        targets=smart_targets(
            entry,side,m5,m15,h1,h4
        )

        if len(targets)!=MAX_TARGETS:
            continue

        for mode,result in setups:
            mom=mode in (
                'MOMENTUM BREAKOUT',
                'EARLY MOMENTUM',
                'COUNTER TREND MOMENTUM'
            )

            score=2+sum([
                eo,ro,r15o,r5o,st,ch,
                result['fvg'],
                True if mom else result['ob']
            ])

            if reversal:
                score=2+sum([
                    bool(swept),ch,st,r5o,
                    result['fvg'],result['ob'],
                    bool(targets),True
                ])

            if mode=='EARLY MOMENTUM':
                score=5+sum([
                    fresh_ch,st,r5o,eo,result['fvg']
                ])

            if mode=='COUNTER TREND MOMENTUM':
                score=4+sum([
                    fresh_ch,st,eo,ro,mo,result['fvg']
                ])

            if mode in ('TREND PULLBACK','LEVEL RECLAIM'):
                score=7+sum([eo,ro,r15o])

            log(f'{mode}: {score}/10')

            if score<MIN_SCORE:
                log('Rejected: score')
                continue

            sid=datetime.fromtimestamp(
                m5[result['i']]['t'],
                timezone.utc
            ).strftime('%Y%m%d%H%M')+side

            sweep_id=(
                datetime.fromtimestamp(
                    swept['t'],timezone.utc
                ).strftime('%Y%m%d%H%M')+side
                if mode in (
                    'LIQUIDITY SWEEP',
                    'LIQUIDITY REVERSAL'
                )
                else None
            )

            if (
                sid in state['signals']
                or sweep_id in state['signals']
            ):
                log('Rejected: duplicate')
                continue

            if sweep_id:
                structure=[swept]+m5[result['i']:]
            elif mom:
                structure=m5[
                    min(result['i'],len(m5)-3):
                ]
            else:
                structure=m5[max(0,result['i']-6):]

            sl=smart_stop(
                entry,side,structure,m5,m15,h1
            )

            if sl is None:
                continue

            risk=round(
                len(targets)*LOT*abs(entry-sl)*CONTRACT,
                2
            )

            profit=round(
                sum(x['profit'] for x in targets),2
            )

            if not 0<risk<=MAX_RISK:
                continue

            if not MIN_TARGET_PROFIT<=profit<=MAX_TARGET_PROFIT:
                continue

            # V11.0: общий риск не блокирует
            # отправку информационных сигналов

            if (
                mode=='COUNTER TREND MOMENTUM'
                and risk>COUNTER_MAX_RISK
            ):
                log(
                    f'Rejected: counter risk ${risk:.2f} '
                    f'exceeds ${COUNTER_MAX_RISK}'
                )
                continue

            rr=profit/risk

            log(
                f'Risk: ${risk:.2f} | Profit: ${profit:.2f} '
                f'| RR: 1:{rr:.2f}'
            )

            if rr<MIN_RR:
                log('Rejected: RR below 1.5')
                continue

            candidates.append(dict(
                mode=mode,
                side=side,
                score=score,
                sl=sl,
                risk=risk,
                profit=profit,
                rr=rr,
                targets=targets,
                sid=sid,
                sweep_id=sweep_id,
                fvg=result['fvg'],
                ob=result['ob'],
                choch=ch,
                bos=mode not in (
                    'TREND PULLBACK',
                    'LEVEL RECLAIM'
                )
            ))

    if not candidates:
        log('No valid setup')
        return

    best=max(
        candidates,
        key=lambda x:(x['score'],x['rr'])
    )

    side=best['side']
    current_ts=datetime.now(timezone.utc).timestamp()

    if current_ts-m5[-1]['t']-300>MAX_AGE:
        log('Rejected: signal expired')
        return

    lines=[
        '🏆 '+VERSION,
        '⚡ SMART MONEY PRO',
        '',
        ('🟢' if side=='BUY' else '🔴')+' '+side+' XAUUSD',
        f'🚀 ENTRY: {entry:.2f}',
        f"SL: {best['sl']:.2f}",
        '',
        'STRATEGY: '+best['mode'],
        ''
    ]

    for i,t in enumerate(best['targets'],1):
        lines.extend([
            f"TP{i}: {t['price']:.2f} | "
            f"{LOT:.2f} lot | ${t['profit']:.2f}",
            f"{t['label']} | Strength: {t['strength']}"
        ])

    lines.extend([
        '',
        f'TOTAL LOT: {MAX_TARGETS*LOT:.2f}',
        f"🔴 RISK: ${best['risk']:.2f}",
        f"RISK %: {best['risk']/BALANCE*100:.2f}%",
        f"🟢 ALL TP TARGET: ${best['profit']:.2f}",
        f"Weighted RR: 1:{best['rr']:.2f}",
        '',
        f'H4/H1: {t4}/{t1}',
        f'EMA200: {e200:.2f}',
        f'RSI H1/M15/M5: {r1:.1f}/{r15:.1f}/{r5:.1f}',
        f'STOCH M5: {k5:.1f}/{d5:.1f}',
        f'STOCH M15: {k15:.1f}/{d15:.1f}',
        f'BSL SWEEP: {mark(bsl)}',
        f'SSL SWEEP: {mark(ssl)}',
        'BOS: YES' if best['bos'] else 'NEW BOS: NOT REQUIRED',
        f"CHOCH: {mark(best['choch'])}",
        f"FVG: {mark(best['fvg'])}",
        f"ORDER BLOCK: {mark(best['ob'])}",
        f"SETUP SCORE: {best['score']}/10",
        '',
        'SMART TARGETS: YES',
        'STRUCTURE SL: YES',
        'PROFIT FILTER: $500-$700',
        'ANTI DUPLICATE: ON',
        '',
        '📋 ПРИЧИНА ВХОДА:'
    ])

    reasons={
        'LEVEL RECLAIM':
            'Восстановление уровня CHOCH после нарушения, '
            'отдельный ретест и реакция по тренду.',

        'TREND PULLBACK':
            'Ретест уровня CHOCH по тренду, '
            'направленная свеча и Stochastic. '
            'Новый BOS не требуется.',

        'LIQUIDITY SWEEP':
            'Снятие ликвидности, BOS и ретест.',

        'TREND CONTINUATION':
            'Продолжение тренда после ретеста.',

        'MOMENTUM BREAKOUT':
            'Импульсный пробой структуры.',

        'EARLY MOMENTUM':
            'Ранний импульс по тренду: '
            'свежий CHOCH, Stochastic и BOS.',

        'COUNTER TREND MOMENTUM':
            'Импульс против тренда H4/H1 '
            'с отдельным лимитом риска.',

        'LIQUIDITY REVERSAL':
            'Снятие ликвидности, CHOCH, BOS и ретест.'
    }

    lines.extend([
        reasons[best['mode']],
        'SL за структурой с запасом ATR.',
        'TP по историческим уровням.',
        '',
        f"Active model signals: {len(state['active'])+1}",
        f"Total model risk: ${active_risk()+best['risk']:.2f}",
        'INDEPENDENT SIGNALS: ON',
        'CONTINUOUS ANALYSIS: ON',
        'Новые сигналы независимы от предыдущих.',
        'Проверь общий риск в MT5.',
        ''
    ])

    if ENABLE_BREAKEVEN:
        lines.extend([
            '🛡 После TP1 перенести SL в безубыток.',
            'Перенести SL вручную в MT5.',
            ''
        ])

    lines.extend([
        (NOW+timedelta(hours=5)).strftime(
            '%d.%m.%Y %H:%M'
        )+' Астана',
        'ID: '+best['sid'],
        '',
        'DEMO SIGNAL - Twelve Data',
        'Проверь цену и спред Vantage.',
        'Прибыль и риск расчетные.'
    ])

    signal=dict(
        id=best['sid'],
        side=side,
        entry=entry,
        sl=best['sl'],
        initial_sl=best['sl'],
        risk=best['risk'],
        initial_count=len(best['targets']),
        remaining=[
            x['price'] for x in best['targets']
        ],
        cursor=(int(current_ts)//300+1)*300,
        hits=0,
        be=False,
        uncertain=False,
        closed=False
    )

    state['active'].append(signal)
    state['signals'].append(best['sid'])

    if best['sweep_id']:
        state['signals'].append(best['sweep_id'])

    state['signals']=state['signals'][-500:]
    state['last_signal_ts']=current_ts
    state['stats']['signals']+=1

    save()

    try:
        send('\n'.join(lines))
    except Exception:
        signal.update(
            uncertain=True,
            delivery_uncertain=True
        )

        state['stats']['uncertain']+=1
        save()
        raise

    log('Signal sent')
    log('Independent analysis continues on next run')

def heartbeat():
    hour=NOW.strftime('%Y-%m-%d-%H')

    if state.get('heartbeat')==hour:
        return

    s=state['stats']
    diagnostics='\n'.join(report)

    if len(diagnostics)>2300:
        diagnostics=(
            diagnostics[:900]
            +'\n...\n'
            +diagnostics[-1300:]
        )

    lines=[
        VERSION,
        '🟢 Проверка работы',
        (NOW+timedelta(hours=5)).strftime(
            '%d.%m.%Y %H:%M'
        )+' Астана',
        '',
        diagnostics,
        '',
        '📊 MODEL STATISTICS'
    ]

    for k,label in [
        ('signals','Signals'),
        ('closed','Closed'),
        ('tp_hits','TP hits'),
        ('sl_hits','SL hits'),
        ('be_hits','BE hits'),
        ('uncertain','Uncertain')
    ]:
        lines.append(f'{label}: {s[k]}')

    lines.extend([
        f"Gross profit: ${s['profit']:.2f}",
        f"Gross loss: ${s['loss']:.2f}",
        f"Model net: ${s['profit']-s['loss']:.2f}",
        '',
        f"Active signals: {len(state['active'])}",
        f"Open model risk: ${active_risk():.2f}",
        f"API: {state.get('requests',0)}/{API_LIMIT}",
        '',
        'TARGET PROFIT: $500-$700',
        'MAX RISK PER SIGNAL: $375',
        'INDEPENDENT SIGNALS: ON',
        'BE WAIT: OFF',
        'COOLDOWN: OFF',
        'ACTIVE SIGNAL LIMIT: OFF',
        'ANTI DUPLICATE: ON',
        'DEMO SIGNALS',
        'Statistics are simulated'
    ])

    send('\n'.join(lines))
    state['heartbeat']=hour
    save()

if __name__=='__main__':
    try:
        main()
        heartbeat()

    except Exception as exc:
        error=type(exc).__name__

        print('BOT ERROR:',error)

        if isinstance(exc,RuntimeError):
            print('DETAIL:',str(exc))

        hour=NOW.strftime('%Y-%m-%d-%H')

        if state.get('error_hour')!=hour:
            try:
                send(
                    '⚠️ '+VERSION
                    +'\nОшибка анализа рынка\n'
                    +error
                    +'\nПроверь GitHub Actions'
                )

                state['error_hour']=hour

            except Exception:
                print('Telegram notification failed')

        raise RuntimeError(
            'Bot execution failed'
        ) from None

    finally:
        save()
