
import os, json, urllib.request, urllib.parse, math
from pathlib import Path
from datetime import datetime, timezone, timedelta

VERSION='GOLD XAU PRO V9.1 DIAGNOSTIC'
BALANCE=2000; CONTRACT=100; LOT=0.03; MAX_RISK=500; TARGET_PROFIT=1000
MIN_SCORE=7; MIN_RR=1.5; API_LIMIT=800; COOLDOWN=1800; MAX_AGE=300
STATE=Path('signal_state.json')
NOW=datetime.now(timezone.utc); TS=NOW.timestamp()
report=[]
try: state=json.loads(STATE.read_text())
except (OSError,ValueError): state={}
if not isinstance(state,dict): state={}
for k,v in [('cache',{}),('signals',[]),('active',[])]: state.setdefault(k,v)
day=NOW.strftime('%Y-%m-%d')
if state.get('day')!=day: state.update(day=day,requests=0)
def save():
    tmp=STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(state)); tmp.replace(STATE)
def log(s): print(s); report.append(str(s))
def send(s):
    req=urllib.request.Request('https://api.telegram.org/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/sendMessage',data=json.dumps({'chat_id':os.environ['TELEGRAM_CHAT_ID'],'text':s}).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=20) as r:
        if not json.load(r).get('ok'): raise RuntimeError('Telegram error')
def candles(interval,minutes):
    sec=minutes*60; bucket=int(TS)//sec; cached=state['cache'].get(interval,{})
    if cached.get('bucket')==bucket: rows=cached['rows']
    else:
        if state.get('requests',0)>=API_LIMIT: raise RuntimeError('API limit')
        state['requests']=state.get('requests',0)+1; save()
        q=urllib.parse.urlencode(dict(symbol='XAU/USD',interval=interval,outputsize=300,timezone='UTC',apikey=os.environ['TWELVE_DATA_API_KEY']))
        with urllib.request.urlopen('https://api.twelvedata.com/time_series?'+q,timeout=20) as r: data=json.load(r)
        if 'values' not in data: raise RuntimeError('Market data unavailable')
        rows=[]
        for v in data['values']:
            t=datetime.fromisoformat(v['datetime']); t=t if t.tzinfo else t.replace(tzinfo=timezone.utc)
            if t.timestamp()+sec<=TS: rows.append(dict(t=t.timestamp(),**{k:float(v[n]) for k,n in [('o','open'),('h','high'),('l','low'),('c','close')]}))
        rows.sort(key=lambda x:x['t']); state['cache'][interval]=dict(bucket=bucket,rows=rows); save()
    if len(rows)<220 or not sec<=TS-rows[-1]['t']<=2*sec+180: raise RuntimeError('Stale/insufficient data '+interval)
    return rows

def ema(v,n):
    e=sum(v[:n])/n
    for x in v[n:]: e+=(x-e)*2/(n+1)
    return e
def rsi(rows,n=14):
    d=[b['c']-a['c'] for a,b in zip(rows,rows[1:])]; g=sum(max(x,0) for x in d[:n])/n; l=sum(max(-x,0) for x in d[:n])/n
    for x in d[n:]: g=(g*(n-1)+max(x,0))/n; l=(l*(n-1)+max(-x,0))/n
    return 100-100/(1+g/l) if l else (100 if g else 50)
def atr(rows,n=14):
    return sum(max(b['h']-b['l'],abs(b['h']-a['c']),abs(b['l']-a['c'])) for a,b in list(zip(rows,rows[1:]))[-n:])/n
def stochastic(rows):
    raw=[]
    for i in range(13,len(rows)):
        w=rows[i-13:i+1]; hi=max(x['h'] for x in w); lo=min(x['l'] for x in w); raw.append(100*(rows[i]['c']-lo)/(hi-lo) if hi>lo else 50)
    k=[sum(raw[i-2:i+1])/3 for i in range(2,len(raw))]; return k[-1],sum(k[-3:])/3
def trend(rows):
    c=[x['c'] for x in rows]; a,b=ema(c,20),ema(c,50)
    return 'BUY' if c[-1]>a>b else 'SELL' if c[-1]<a<b else None
def pivots(rows):
    return ([rows[i]['h'] for i in range(2,len(rows)-2) if all(rows[i]['h']>rows[j]['h'] for j in (i-2,i-1,i+1,i+2))],[rows[i]['l'] for i in range(2,len(rows)-2) if all(rows[i]['l']<rows[j]['l'] for j in (i-2,i-1,i+1,i+2))])
def choch(rows,side):
    for i in range(len(rows)-8,len(rows)):
        h,l=pivots(rows[i-40:i]); a,b=rows[i-1],rows[i]
        if len(h)<2 or len(l)<2: continue
        if side=='BUY' and h[-1]<h[-2] and l[-1]<l[-2] and a['c']<=h[-1]<b['c']: return True
        if side=='SELL' and h[-1]>h[-2] and l[-1]>l[-2] and a['c']>=l[-1]>b['c']: return True
    return False
def sweep(rows,side):
    for i in range(len(rows)-1,len(rows)-9,-1):
        b=rows[i]; w=rows[i-10:i]; lo=min(x['l'] for x in w); hi=max(x['h'] for x in w)
        if side=='BUY' and b['l']<lo<b['c'] or side=='SELL' and b['h']>hi>b['c']: return b
    return None
def bos(rows,i,side):
    w=rows[i-6:i]; b=rows[i]; return b['c']>max(x['h'] for x in w) if side=='BUY' else b['c']<min(x['l'] for x in w)
def retest(rows,i,lo,hi,side):
    b=rows[-1]; mid=rows[i+1:-1]
    if lo>=hi or b['l']>hi or b['h']<lo: return False
    return b['c']>hi and b['c']>b['o'] and all(x['l']>lo for x in mid) if side=='BUY' else b['c']<lo and b['c']<b['o'] and all(x['h']<hi for x in mid)
def setup(rows,side,swept=None):
    for i in range(len(rows)-2,len(rows)-10,-1):
        b=rows[i]
        if swept and b['t']<swept['t']+900 or not bos(rows,i,side): continue
        buy=side=='BUY'; lo,hi=(rows[i-2]['h'],b['l']) if buy else (b['h'],rows[i-2]['l']); f=retest(rows,i,lo,hi,side); ob=False
        for x in reversed(rows[i-6:i]):
            if (x['c']<x['o'] if buy else x['c']>x['o']): ob=retest(rows,i,x['l'],x['h'],side); break
        if f or ob: return dict(i=i,fvg=f,ob=ob)
def momentum(rows,side,ok):
    i=len(rows)-1; b=rows[i]; a=atr(rows[:-1]); body=abs(b['c']-b['o']); rng=b['h']-b['l']; w=rows[i-6:i]; buy=side=='BUY'
    dist=b['c']-max(x['h'] for x in w) if buy else min(x['l'] for x in w)-b['c']
    if ok and a>0 and rng>0 and bos(rows,i,side) and (b['c']>b['o'] if buy else b['c']<b['o']) and 1<=body/a<=2.5 and body/rng>=.7 and 0<dist<=1.5*a:
        return dict(i=i,fvg=b['l']>rows[i-2]['h'] if buy else b['h']<rows[i-2]['l'],ob=False)

def smart_targets(entry,side,m5,m15,h1,h4):
    buy=side=='BUY'; buf=max(.20,.15*atr(m5)); gap=max(.50,.30*atr(m15)); levels=[]
    def add(price,label,weight):
        if (price-entry)*(1 if buy else -1)>buf+gap: levels.append((price,label,weight))
    for tf,rows,w in [('M5',m5[-120:],1),('M15',m15[-160:],2),('H1',h1[-200:],3),('H4',h4[-250:],4)]:
        hi,lo=pivots(rows); vals=hi if buy else lo
        for v in vals: add(v,('RESISTANCE ' if buy else 'SUPPORT ')+tf,w)
        for a,b in zip(sorted(vals),sorted(vals)[1:]):
            if abs(a-b)<=buf: add((a+b)/2,('EQH ' if buy else 'EQL ')+tf,w+1)
    # Previous UTC day and completed UTC session windows (approximate, not broker sessions).
    days={}
    for b in m15: days.setdefault(datetime.fromtimestamp(b['t'],timezone.utc).date(),[]).append(b)
    prev=(NOW-timedelta(days=1)).date(); bars=days.get(prev,[])
    if len(bars)>=80: add(max(x['h'] for x in bars) if buy else min(x['l'] for x in bars),'PREVIOUS DAY',4)
    for label,start,end in [('ASIA',0,8),('LONDON',8,13),('NEW YORK',13,21)]:
        if NOW.hour<end: continue
        bars=[x for x in days.get(NOW.date(),[]) if start<=datetime.fromtimestamp(x['t'],timezone.utc).hour<end]
        if len(bars)==(end-start)*4: add(max(x['h'] for x in bars) if buy else min(x['l'] for x in bars),label,3)
    levels.sort(key=lambda x:abs(x[0]-entry)); groups=[]
    for x in levels:
        if groups and abs(x[0]-groups[-1][0][0])<gap: groups[-1].append(x)
        else: groups.append([x])
    out=[]
    for group in groups:
        nearest=group[0][0]; best=max(group,key=lambda x:x[2]); tp=math.floor((nearest-buf)*100)/100 if buy else math.ceil((nearest+buf)*100)/100
        if (tp-entry)*(1 if buy else -1)<=0 or any(abs(tp-x[0])<gap for x in out): continue
        out.append((tp,best[1],best[2]+min(3,len(group)-1)))
        if len(out)==5: break
    return out

def reconcile(m5):
    # Model only: closed candles, stop-first on ambiguous bars, no broker fills.
    for s in state['active']:
        if s.get('closed'): continue
        for b in m5:
            if b['t']<s['cursor']: continue
            if b['t']>s['cursor']: s['uncertain']=True; break
            buy=s['side']=='BUY'; stop=b['l']<=s['sl'] if buy else b['h']>=s['sl']
            if stop: s['closed']=True; break
            while s['remaining'] and (b['h']>=s['remaining'][0] if buy else b['l']<=s['remaining'][0]): s['remaining'].pop(0)
            s['cursor']=b['t']+300
            if not s['remaining']: s['closed']=True; break
    state['active']=[s for s in state['active'] if not s.get('closed')]; save()

def main():
    broker=NOW+timedelta(hours=2); mins=broker.hour*60+broker.minute
    if broker.weekday()>=5 or not 61<=mins<(1437 if broker.weekday()==4 else 1438): log('Market closed (approximate schedule)'); return
    m5,m15,h1,h4=[candles(i,n) for i,n in [('5min',5),('15min',15),('1h',60),('4h',240)]]
    log(f'Market data OK | XAUUSD close M5: {m5[-1]["c"]:.2f} | age: {TS-m5[-1]["t"]-300:.0f}s')
    log(f'H4: {trend(h4)} | H1: {trend(h1)}')
    reconcile(m5)
    if state['active']: log(f'Active model signal: new entries blocked | count={len(state["active"])} | uncertain={any(x.get("uncertain") for x in state["active"])}'); return
    if TS-state.get('last_signal_ts',0)<COOLDOWN: log('Cooldown'); return
    if not 0<=TS-m5[-1]['t']-300<=MAX_AGE: log('Stale signal'); return
    entry=round(m5[-1]['c'],2); side=trend(h4)
    if not side or trend(h1)!=side: log('Waiting H4/H1'); return
    buy=side=='BUY'; e=ema([x['c'] for x in m5],200); r1,r15,r5=map(rsi,[h1,m15,m5]); k5,d5=stochastic(m5); k15,d15=stochastic(m15)
    eo=entry>e if buy else entry<e; ro=r1>50 if buy else r1<50; r15o=45<=r15<=75 if buy else 25<=r15<=55; r5o=45<=r5<=80 if buy else 20<=r5<=55; st=k5>d5 and k15>d15 if buy else k5<d5 and k15<d15
    mo=50<=r15<=75 and 55<=r5<=70 if buy else 25<=r15<=50 and 30<=r5<=45
    ch=choch(m15,side) or choch(m5,side); sw=sweep(m15,side); a=atr(m15)
    log(f'EMA200={e:.2f} | RSI H1/M15/M5={r1:.1f}/{r15:.1f}/{r5:.1f}')
    log(f'STOCH M5={k5:.1f}/{d5:.1f} | M15={k15:.1f}/{d15:.1f} | ATR M15={a:.2f}')
    log(f'Filters EMA={eo} RSI H1={ro} RSI M15={r15o} RSI M5={r5o} STOCH={st} Momentum RSI={mo} Sweep={bool(sw)} CHOCH={ch}')
    if a<=0: log('Rejected: invalid ATR'); return
    candidates=[('LIQUIDITY SWEEP',setup(m5,side,sw) if sw else None),('TREND CONTINUATION',setup(m5,side) if eo and ro and r15o else None),('MOMENTUM BREAKOUT',momentum(m5,side,eo and ro and mo))]
    targets=smart_targets(entry,side,m5,m15,h1,h4); valid=[]
    log(f'Targets found: {len(targets)}')
    for i,(tp,label,strength) in enumerate(targets,1): log(f'TP{i}: {tp:.2f} | {label} | strength={strength} | profit=${abs(tp-entry)*LOT*CONTRACT:.2f}')
    for mode,r in candidates:
        if not r: log(f'{mode}: no setup'); continue
        mom=mode=='MOMENTUM BREAKOUT'; score=2+sum([eo,ro,r15o,r5o,st,ch,r['fvg'],True if mom else r['ob']]); log(f'{mode}: {score}/10')
        if score<MIN_SCORE: log(f'Rejected {mode}: score {score} < {MIN_SCORE}'); continue
        sid=datetime.fromtimestamp(m5[r['i']]['t'],timezone.utc).strftime('%Y%m%d%H%M')+side
        sweepid=datetime.fromtimestamp(sw['t'],timezone.utc).strftime('%Y%m%d%H%M')+side if mode=='LIQUIDITY SWEEP' else None
        if sid in state['signals'] or sweepid in state['signals']: log(f'Rejected {mode}: duplicate BOS/sweep {sid} / {sweepid}'); continue
        w=[sw] if mode=='LIQUIDITY SWEEP' else m5[-3:] if mom else m5[max(0,r['i']-6):]
        sl=round(min(x['l'] for x in w)-.5*a,2) if buy else round(max(x['h'] for x in w)+.5*a,2); dist=(entry-sl) if buy else (sl-entry)
        low=(1 if mom else 1.5)*a; high=(3.5 if mom else 4)*a
        log(f'{mode}: SL={sl:.2f} | distance={dist:.2f} | allowed={low:.2f}..{high:.2f}')
        if not low<=dist<=high: log(f'Rejected {mode}: stop distance outside ATR range'); continue
        risk=round(len(targets)*LOT*CONTRACT*dist,2); profit=sum(abs(x[0]-entry)*LOT*CONTRACT for x in targets)
        log(f'{mode}: risk=${risk:.2f} | profit=${profit:.2f} | RR={profit/risk if risk else 0:.2f}')
        if not risk: log(f'Rejected {mode}: no targets or zero risk'); continue
        if risk>MAX_RISK: log(f'Rejected {mode}: risk exceeds ${MAX_RISK}'); continue
        if profit/risk<MIN_RR: log(f'Rejected {mode}: RR below {MIN_RR}'); continue
        valid.append((score,profit/risk,mode,r,sid,sweepid,sl,risk,profit))
    if not valid: log('No valid setup'); return
    score,rr,mode,r,sid,sweepid,sl,risk,profit=max(valid,key=lambda x:(x[0],x[1])); local=NOW+timedelta(hours=5)
    lines=[VERSION,'SMART TARGETS PRO | DIAGNOSTIC',f'{side} XAUUSD',f'ENTRY: {entry:.2f}',f'SL: {sl:.2f}',f'STRATEGY: {mode}']
    for i,(tp,label,strength) in enumerate(targets,1): lines.append(f'TP{i}: {tp:.2f} | {LOT:.2f} lot | ${abs(tp-entry)*LOT*CONTRACT:.2f} | {label} (score {strength})')
    lines += [f'TOTAL LOT: {len(targets)*LOT:.2f}',f'RISK: ${risk:.2f} ({risk/BALANCE*100:.2f}%)',f'ALL TP TARGET: ${profit:.2f}',f'Weighted RR: 1:{rr:.2f}',f'Profit goal $1000: {"YES" if profit>=TARGET_PROFIT else "NO"}',f'H4/H1: {side}',f'EMA200: {e:.2f}',f'RSI H1/M15/M5: {r1:.1f}/{r15:.1f}/{r5:.1f}',f'STOCH M5: {k5:.1f}/{d5:.1f}',f'STOCH M15: {k15:.1f}/{d15:.1f}',f'LIQUIDITY SWEEP: {bool(sw)}',f'BOS: YES | CHOCH: {ch}',f'FVG: {r["fvg"]} | ORDER BLOCK: {r["ob"]}',f'SETUP SCORE: {score}/10','RETEST: NOT REQUIRED' if mode=='MOMENTUM BREAKOUT' else 'RETEST: YES','MOVE SL TO BE AFTER TP1 manually',local.strftime('%d.%m.%Y %H:%M')+' Астана',f'ID: {sid}','DEMO SIGNAL - Twelve Data','Check Vantage price and spread']
    # Reserve before sending: avoids duplicate on ambiguous Telegram timeout.
    state['active'].append(dict(side=side,sl=sl,remaining=[x[0] for x in targets],cursor=m5[-1]['t']+300,risk=risk)); state['signals']=(state['signals']+[sid]+([sweepid] if sweepid else []))[-500:]; state['last_signal_ts']=TS; save(); send('\n'.join(lines)); log('Signal sent '+sid)

def heartbeat():
    hour=NOW.strftime('%Y-%m-%d-%H')
    if state.get('heartbeat')!=hour:
        send('\n'.join([VERSION,'Проверка работы',*report,f'API: {state.get("requests",0)}/{API_LIMIT}','DEMO SIGNALS'])); state['heartbeat']=hour; save()
if __name__=='__main__':
    try: main(); heartbeat()
    except Exception as exc:
        print('BOT ERROR:',type(exc).__name__)
        hour=NOW.strftime('%Y-%m-%d-%H')
        if state.get('error_hour')!=hour:
            try: send('⚠️ '+VERSION+'\nОшибка анализа рынка\n'+type(exc).__name__+'\nПроверь GitHub Actions'); state['error_hour']=hour
            except Exception: print('Telegram notification failed')
        raise RuntimeError('Bot execution failed') from None
    finally: save()
