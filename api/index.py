"""Trade-HHJ Vercel API for the fresh multi-strategy Binance Spot scanner."""
from typing import Optional as _Opt
import os,sys,time,traceback
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)));sys.path.insert(0,ROOT)
from fastapi import FastAPI,Header,HTTPException,Query
from config import *
from scanner import run_scan,STRATEGIES
from telegram_alerts import alert_signals, send_message
from upstash_client import get_json,set_json,configured as upstash_configured
from binance_data import get_klines

app=FastAPI(title="Trade-HHJ Scanner API")

from pydantic import BaseModel

class BatchRequest(BaseModel):
    symbols: list[str]
    timeframe: str = DEFAULT_TIMEFRAME
    strategy: str = "EMA200_CROSS"
    telegram: bool = False

class TelegramSetting(BaseModel):
    enabled: bool


MEM_RESULTS={}

def _auth(secret,header):
    if SCAN_SECRET and (header or secret)!=SCAN_SECRET: raise HTTPException(401,"Invalid scan secret")

ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD","")
def _admin(password):
    """Protects settings when ADMIN_PASSWORD is set in Vercel (open when it is not set)."""
    if ADMIN_PASSWORD and password!=ADMIN_PASSWORD: raise HTTPException(401,"Admin password required")

def _server_covers(strategy,timeframe):
    """True when the server auto scan already sends Telegram alerts for this strategy/timeframe."""
    try:
        from auto_scan import clean_settings as _cs, SETTINGS_KEY as _sk, STATE_KEY as _stk
        st=_cs(get_json(_sk,None) or {}); state=get_json(_stk,{}) or {}
        alive=time.time()-float(state.get("last_ping",0) or 0)<1200
        return bool(st.get("enabled") and st.get("telegram") and alive and f"{strategy}:{timeframe}" in st.get("jobs",[]))
    except Exception:
        return False

def _save(key,payload):
    MEM_RESULTS[key]=payload
    try:set_json(key,payload)
    except Exception:pass

def _load(key,default):
    if key in MEM_RESULTS:return MEM_RESULTS[key]
    try:return get_json(key,default)
    except Exception:return default

def _min_volume():
    """Website setting (Auto Scan panel) for every scan; 0 = volume filter off."""
    try:return clean_settings(_fresh(AUTO_SETTINGS_KEY, AUTO_DEFAULTS))["min_volume_usdt"]
    except Exception:return LIQUIDITY_MIN_USDT

def do_scan(tf,strategy,telegram_enabled=False):
    started=time.time(); coins=load_coins()
    payload=run_scan(coins,tf,strategy,CANDLE_LOOKBACK,_min_volume())
    alerts=alert_signals(payload["signals"],tf,telegram_enabled)
    results=payload["results"]
    out={"status":"ok","timeframe":tf,"strategy":strategy,"updated_at":time.time(),"duration_seconds":round(time.time()-started,2),
         "coin_count":len(coins),"scanned_count":payload["scanned_count"],"analyzed_count":payload["analyzed_count"],
         "failed_count":len(payload["failed"]),"failed":payload["failed"],"skipped_count":len(payload["skipped"]),
         "skipped":payload["skipped"],"results":results,"signals":payload["signals"],"alerts":alerts,
         "liquidity_error":payload["liquidity_error"]}
    _save(f"results:{strategy}:{tf}",out);return out

@app.get("/api/health")
async def health():
    db="not configured"
    if upstash_configured():
        try:
            import time as _t
            set_json("health:ping",{"t":_t.time()}); db="read+write ok" if get_json("health:ping",None) else "write not visible"
        except Exception as e:
            db=f"error: {str(e)[:160]}"
    return {"status":"ok","python":sys.version.split()[0],"upstash_configured":upstash_configured(),"database":db,"telegram_configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),"timeframes":TIMEFRAMES,"coin_count":len(load_coins()),"strategies":list(STRATEGIES)}

@app.get("/api/config")
async def config_endpoint():
    return {"timeframes":TIMEFRAMES,"strategies":list(STRATEGIES),"all_strategies":list(STRATEGIES),"default_timeframe":DEFAULT_TIMEFRAME,"auto_scan_seconds":AUTO_SCAN_SECONDS,"liquidity_min_usdt":_min_volume(),"telegram_configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),"coin_count":len(load_coins())}

@app.get("/api/results")
async def results(timeframe:str=DEFAULT_TIMEFRAME,strategy:str="EMA200_CROSS"):
    if timeframe not in TIMEFRAMES:raise HTTPException(400,"invalid timeframe")
    if strategy not in STRATEGIES and strategy != "ALL":raise HTTPException(400,"invalid strategy")
    return _load(f"results:{strategy}:{timeframe}",{"status":"no_results","timeframe":timeframe,"strategy":strategy,"results":[],"signals":[]})

@app.get("/api/status")
async def status(timeframe:str=DEFAULT_TIMEFRAME,strategy:str="EMA200_CROSS"):
    r=_load(f"results:{strategy}:{timeframe}",{})
    return {"status":"ok","server_time":time.time(),"timeframe":timeframe,"strategy":strategy,"scan":r,"telegram_configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),"upstash_configured":upstash_configured()}

@app.post("/api/scan_batch")
async def scan_batch(req: BatchRequest, secret: str = Query(""), x_scan_secret: str = Header("", alias="X-Scan-Secret")):
    _auth(secret, x_scan_secret)
    if req.timeframe not in TIMEFRAMES: raise HTTPException(400, "invalid timeframe")
    if req.strategy not in STRATEGIES and req.strategy != "ALL": raise HTTPException(400, "invalid strategy")
    if not req.symbols or len(req.symbols) > 50: raise HTTPException(400, "symbols must contain 1-50 coins")
    # ALL is a single request: one liquidity pass, one primary timeframe candle
    # fetch, and (for 5m) one 15m fetch shared by the VWAP strategy.
    a=run_scan(req.symbols, req.timeframe, req.strategy, CANDLE_LOOKBACK, _min_volume())
    results=a["results"]; signals=a["signals"]
    tg_signals=[s for s in signals if not _server_covers(s.get("setup_type"),req.timeframe)] if req.telegram else signals
    alerts=alert_signals(tg_signals,req.timeframe,req.telegram)
    return {"ok":True,"results":results,"signals":signals,"failed":a["failed"],"skipped":a["skipped"],"liquidity_error":a["liquidity_error"],"alerts":alerts}

@app.get("/api/settings/telegram")
async def get_telegram_setting():
    default=TELEGRAM_ENABLED_DEFAULT
    return {"enabled":bool(_load("settings:telegram",{"enabled":default}).get("enabled",default)),"configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)}

@app.post("/api/settings/telegram")
async def set_telegram_setting(setting: TelegramSetting, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    _save("settings:telegram",{"enabled":setting.enabled})
    return {"ok":True,"enabled":setting.enabled,"configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)}

@app.post("/api/scan")
async def scan(timeframe:str=Query(DEFAULT_TIMEFRAME),strategy:str=Query("EMA200_CROSS"),telegram:int=Query(0,ge=0,le=1),secret:str=Query(""),x_scan_secret:str=Header("",alias="X-Scan-Secret")):
    _auth(secret,x_scan_secret)
    if timeframe not in TIMEFRAMES:raise HTTPException(400,"invalid timeframe")
    p=do_scan(timeframe,strategy,bool(telegram));return {"ok":True,**p}

@app.get("/api/candles")
async def candles(symbol:str,timeframe:str="1h",limit:int=280):
    if timeframe not in TIMEFRAMES:raise HTTPException(400,"invalid timeframe")
    try:return {"symbol":symbol.upper().strip(),"timeframe":timeframe,"candles":get_klines(symbol.upper().strip(),timeframe,max(220,min(limit,1000)))}
    except Exception as e:raise HTTPException(502,f"Market data error: {e}")

@app.get("/api/explain")
async def explain(symbol:str, timeframe:str="1h", at:int=0):
    """Indicators + KDRX Clone checks for one coin at one moment (at = ms; 0 = now). Read-only."""
    from kdrx_clone import kdrx_clone, HTF_MAP
    if timeframe not in HTF_MAP:raise HTTPException(400,"invalid timeframe")
    sym=symbol.upper().strip(); sym=sym if sym.endswith("USDT") else sym+"USDT"
    end=int(at) or None
    try:
        c=get_klines(sym,timeframe,600,end); h=get_klines(sym,HTF_MAP[timeframe],300,end)
        d=get_klines(sym,"1d",40,end)
    except Exception as e:raise HTTPException(502,f"Market data error: {e}")
    if len(c)<210:raise HTTPException(404,"not enough candles")
    r=kdrx_clone(sym,timeframe,c,h) or {}
    cl=[x["close"] for x in c]
    def ema(v,n):
        a=2/(n+1);e=v[0]
        for x in v[1:]:e=a*x+(1-a)*e
        return e
    g=[max(cl[i]-cl[i-1],0) for i in range(1,len(cl))];l=[max(cl[i-1]-cl[i],0) for i in range(1,len(cl))]
    ag=sum(g[:14])/14;al=sum(l[:14])/14
    for i in range(14,len(g)):ag=(ag*13+g[i])/14;al=(al*13+l[i])/14
    qv=[x.get("quote_volume") or 0 for x in c]
    return {"symbol":sym,"timeframe":timeframe,"last_closed_candle":c[-1]["close_time"],"price":cl[-1],
            "status":r.get("status"),"signal":r.get("signal"),"conditions":[{k:x[k] for k in ("text","state","detail")} for x in r.get("conditions",[])],
            "plan":r.get("trade_plan"),
            "extra":{"ema20":ema(cl,20),"ema50":ema(cl,50),"ema100":ema(cl,100),"ema200":ema(cl,200),
                     "rsi14":round(100-100/(1+ag/al),2) if al else 100,"atr14":(r.get("indicators") or {}).get("atr14"),
                     "volume_last_vs_avg20":round(qv[-1]/(sum(qv[-21:-1])/20),2) if sum(qv[-21:-1]) else None,
                     "quote_volume_last_24_candles" if timeframe=="1h" else "quote_volume_1d":round(sum(qv[-24:]) if timeframe=="1h" else (d[-1].get("quote_volume") or 0)),
                     "daily_quote_volume_avg_7d":round(sum((x.get("quote_volume") or 0) for x in d[-7:])/max(1,len(d[-7:])))},
            "indicators":r.get("indicators")}

@app.get("/api/clone-check")
async def clone_check(limit:int=40, offset:int=0):
    """Read-only: replay KDRX's own published signals through our KDRX Clone rules, on the candles that
    existed when he posted. Shows how often the Clone agrees and how close the levels are."""
    import statistics as _st
    from concurrent.futures import ThreadPoolExecutor
    import kdrx_live
    from kdrx_clone import kdrx_clone, HTF_MAP
    try:recs=kdrx_live.fetch_records(0)
    except Exception as e:raise HTTPException(502,f"vr.json error: {e}")
    recs=sorted([r for r in recs if r["tf"] in ("1h","4h")],key=lambda r:-r["signal_time"])[offset:offset+max(1,min(limit,60))]
    tfms={"1h":3600000,"4h":14400000}
    def one(r):
        out={"symbol":r["symbol"],"tf":r["tf"],"time":r["signal_time"]+1,"his_entry":r["entry"],
             "his_stop_pct":round((r["entry"]-r["stop"])/r["entry"]*100,2),
             "his_tp1_R":round((r["tp1"]-r["entry"])/(r["entry"]-r["stop"]),2) if r["entry"]>r["stop"] else None,
             "his_tp2_R":round((r["tp2"]-r["entry"])/(r["entry"]-r["stop"]),2) if r.get("tp2") and r["entry"]>r["stop"] else None,
             "his_tp3_R":round((r["tp3"]-r["entry"])/(r["entry"]-r["stop"]),2) if r.get("tp3") and r["entry"]>r["stop"] else None}
        try:
            c=get_klines(r["symbol"],r["tf"],620,r["signal_time"]); h=get_klines(r["symbol"],HTF_MAP[r["tf"]],320,r["signal_time"])
        except Exception as e:
            out["error"]=str(e)[:80];return out
        res=kdrx_clone(r["symbol"],r["tf"],c,h) or {}
        out["ours"]=res.get("status");out["agree"]=bool(res.get("signal"))
        out["failed"]=[x["text"] for x in res.get("conditions",[]) if x.get("state")=="FAIL"]
        p=res.get("trade_plan") or {}
        if p.get("stop") and p.get("entry"):out["our_stop_pct"]=round((p["entry"]-p["stop"])/p["entry"]*100,2)
        # did the Clone also agree on one of the 6 candles before (our scanner alerts at the first match)?
        earlier=False
        for k in range(1,7):
            cc=c[:-k];hh=[x for x in h if x["close_time"]<=cc[-1]["close_time"]] if cc else []
            if len(cc)>210 and (kdrx_clone(r["symbol"],r["tf"],cc,hh) or {}).get("signal"):earlier=True;break
        out["agree_within_6_candles"]=out["agree"] or earlier
        out["minutes_after_close"]=round((r["signal_time"]+1-c[-1]["close_time"])/60000)
        return out
    with ThreadPoolExecutor(max_workers=8) as ex:rows=list(ex.map(one,recs))
    ok=[x for x in rows if "ours" in x]
    med=lambda v:round(_st.median(v),2) if v else None
    fails={}
    for x in ok:
        if not x["agree_within_6_candles"]:
            for f in x["failed"]:fails[f]=fails.get(f,0)+1
    return {"checked":len(ok),"errors":len(rows)-len(ok),
            "agree_at_his_candle_pct":round(100*sum(x["agree"] for x in ok)/len(ok),1) if ok else None,
            "agree_within_6_candles_pct":round(100*sum(x["agree_within_6_candles"] for x in ok)/len(ok),1) if ok else None,
            "median_his_stop_pct":med([x["his_stop_pct"] for x in ok]),
            "median_our_stop_pct":med([x["our_stop_pct"] for x in ok if "our_stop_pct" in x]),
            "median_his_tp1_R":med([x["his_tp1_R"] for x in ok if x["his_tp1_R"] is not None]),
            "median_his_tp2_R":med([x["his_tp2_R"] for x in ok if x["his_tp2_R"] is not None]),
            "median_his_tp3_R":med([x["his_tp3_R"] for x in ok if x["his_tp3_R"] is not None]),
            "why_not_when_disagree":fails,"rows":rows}

@app.get("/api/kdrx-hidden-check")
async def kdrx_hidden_check():
    """Read-only: in his public vr.json, compare the outcomes he claims for trades whose coin he shows
    with those whose coin he hides (★★★★)."""
    import requests as _rq
    try: v=_rq.get(__import__("kdrx_live").URL,timeout=15).json()
    except Exception as e: raise HTTPException(502,str(e))
    seen={};rows=[]
    for w in (v.get("w") or {}).values():
        for t in w.get("trades",[]) or []:
            if t.get("seq") in seen: continue
            seen[t.get("seq")]=1
            rows.append({"hidden":not str(t.get("sym","")).isalnum(),"st":t.get("st"),"res":t.get("res"),"opened":t.get("opened"),"closed":t.get("closed")})
    out={}
    for hid in (False,True):
        g=[r for r in rows if r["hidden"]==hid]
        done=[r for r in g if isinstance(r["res"],(int,float))]
        wins=[r for r in done if r["res"]>0]
        sts={}
        for r in g: sts[str(r["st"])]=sts.get(str(r["st"]),0)+1
        pos=sum(r["res"] for r in done if r["res"]>0); neg=-sum(r["res"] for r in done if r["res"]<0)
        months={}
        for r in g:
            m=str(r["opened"])[:7]; months[m]=months.get(m,0)+1
        out["hidden" if hid else "visible"]={"trades":len(g),"closed_with_result":len(done),"win_pct":round(100*len(wins)/len(done),1) if done else None,
            "claimed_pf":round(pos/neg,2) if neg else None,"status_counts":sts,"by_month":months}
    return out

@app.get("/api/coins")
async def coins(): return {"name":"user-provided coin universe","count":len(load_coins()),"coins":load_coins()}

class KdrxTelegramAlert(BaseModel):
    symbol: str
    timeframe: str
    event_type: str
    message: str
    enabled: bool = False

@app.post("/api/kdrx/telegram-alert")
async def kdrx_telegram_alert(alert: KdrxTelegramAlert):
    setting = _load("settings:telegram", {"enabled": TELEGRAM_ENABLED_DEFAULT}) or {}
    if not alert.enabled or not setting.get("enabled", TELEGRAM_ENABLED_DEFAULT):
        return {"ok": True, "sent": False, "reason": "Telegram disabled"}
    if _server_covers("KDRX_V1", alert.timeframe):
        return {"ok": True, "sent": False, "reason": "Server auto scan already alerts this strategy"}
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return {"ok": True, "sent": False, "reason": "Telegram not configured"}
    msg = (f"KDRX V1 • {alert.event_type}\n{alert.symbol} | {alert.timeframe}\n"
           f"{alert.message}\n\nScanner only — manually verify the chart.")
    return {"ok": True, "sent": bool(send_message(msg))}

class PaperTrade(BaseModel):
    symbol: str
    timeframe: str = "1h"
    entry: float
    score: int = 0
    note: str = ""

@app.get("/api/paper-trades")
async def paper_trades():
    return {"trades": _load("paper_trades", []) or []}

@app.post("/api/paper-trades")
async def add_paper_trade(trade: PaperTrade, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    rows=_load("paper_trades",[]) or []
    row={"id":int(time.time()*1000),**trade.model_dump(),"created_at":time.time(),"status":"OPEN"}
    rows.insert(0,row);_save("paper_trades",rows[:200])
    return {"ok":True,"trade":row}


# ---- Server Auto Scan (runs without a browser; called by an external timer) ----
from auto_scan import run_auto_scan, clean_settings, parse_jobs, STATE_KEY as AUTO_STATE_KEY, SETTINGS_KEY as AUTO_SETTINGS_KEY, DEFAULT_SETTINGS as AUTO_DEFAULTS


class AutoScanSettings(BaseModel):
    enabled: bool
    telegram: bool = True
    jobs: list[str] = []
    min_volume_usdt: _Opt[float] = None
    his_filter: _Opt[bool] = None


def _fresh(key, default):
    """Read straight from Upstash (settings can be changed by another server instance)."""
    try:
        v = get_json(key, default)
        return default if v is None else v
    except Exception:
        return MEM_RESULTS.get(key, default)


def _auto_scan(secret, header):
    _auth(secret, header)
    return run_auto_scan(load_coins(), _fresh, _save, send_message, bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID))

@app.post("/api/auto-scan")
async def auto_scan_post(secret: str = Query(""), x_scan_secret: str = Header("", alias="X-Scan-Secret")):
    return _auto_scan(secret, x_scan_secret)

@app.get("/api/auto-scan")
async def auto_scan_get(secret: str = Query(""), x_scan_secret: str = Header("", alias="X-Scan-Secret")):
    return _auto_scan(secret, x_scan_secret)

@app.get("/api/auto-scan/settings")
async def auto_scan_get_settings():
    return {**clean_settings(_fresh(AUTO_SETTINGS_KEY, AUTO_DEFAULTS)),
            "strategies": STRATEGIES, "timeframes": TIMEFRAMES,
            "telegram_configured": bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)}

@app.post("/api/auto-scan/settings")
async def auto_scan_set_settings(body: AutoScanSettings, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    raw = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    saved = clean_settings(_fresh(AUTO_SETTINGS_KEY, AUTO_DEFAULTS))
    for k in ("min_volume_usdt", "his_filter"):  # not sent: keep the saved value
        if raw.get(k) is None:
            raw[k] = saved[k]
    settings = clean_settings(raw)
    if body.jobs and not settings["jobs"]:
        raise HTTPException(400, "No valid strategy/timeframe selected")
    _save(AUTO_SETTINGS_KEY, settings)
    return {"ok": True, **settings}

@app.get("/api/auto-scan/status")
async def auto_scan_status():
    s = _fresh(AUTO_STATE_KEY, {}) or {}
    settings = clean_settings(_fresh(AUTO_SETTINGS_KEY, AUTO_DEFAULTS))
    now = time.time()
    ago = lambda k: round(now - s[k]) if s.get(k) else None
    active = sorted((s.get("active") or {}).items(), key=lambda kv: -kv[1].get("since", 0))
    return {"enabled": settings["enabled"], "jobs": settings["jobs"], "telegram": settings["telegram"],
            "timer_last_call_seconds_ago": ago("last_ping"),
            "last_scan_seconds_ago": ago("last_run"),
            "last_full_sweep_seconds_ago": ago("last_sweep_done"),
            "calls": s.get("calls", 0), "next_coin_index": s.get("cursor", 0), "eligible_coins": s.get("eligible_coins"),
            "last_report": s.get("last_report", []),
            "active_signals": [{"strategy": k.split("|")[0], "timeframe": k.split("|")[1], "symbol": k.split("|")[2],
                                "since": v.get("since"), "price": v.get("price") or v.get("entry")} for k, v in active]}


@app.get("/api/tracker")
async def tracker_results(period: str = "all"):
    """Forward-test results of every tracked signal (paper trading on real prices, with fees).
    period: all | same (same dates for every strategy) | 7d | 30d."""
    import time as _t
    import tracker as _tr
    data = _fresh(_tr.KEY, {}) or {}
    closed = data.get("closed", []); active = data.get("active", [])
    since = _tr.period_start(closed, period if period in ("all", "same", "7d", "30d") else "all", int(_t.time() * 1000))
    in_period = [r for r in closed if r.get("signal_time", 0) >= since]
    return {"updated": data.get("updated"), "stats": _tr.stats(in_period), "period": period, "period_from": since,
            "same_from": _tr.period_start(closed, "same", 0),
            "active": sorted(active, key=lambda r: -r.get("created", 0)),
            "closed": sorted(closed, key=lambda r: -(r.get("closed_at") or 0))[:300],
            "cancelled": sum(1 for r in closed if r.get("status") == "cancelled"),
            "kdrx_claimed": _kdrx_claimed(in_period)}


def _kdrx_claimed(closed):
    """KDRX's own claimed results for the same published trades we tracked at real prices."""
    rows = [r for r in closed if r.get("strategy") == "KDRX_REAL" and r.get("status") == "closed" and r.get("claimed_ret_pct") is not None]
    if not rows:
        return None
    rets = [float(r["claimed_ret_pct"]) for r in rows]
    g = sum(x for x in rets if x > 0); l = -sum(x for x in rets if x < 0)
    return {"trades": len(rows), "win_rate": round(sum(1 for x in rets if x > 0) / len(rets), 3),
            "profit_factor": round(g / l, 2) if l else None, "avg_pct": round(sum(rets) / len(rets), 3)}


@app.get("/api/live")
async def live_results():
    """Latest server auto-scan results (Live page: no browser scanning needed)."""
    from auto_scan import RESULTS_KEY
    data = _fresh(RESULTS_KEY, {}) or {}
    results = list((data.get("results") or {}).values())
    results.sort(key=lambda r: (not r.get("signal"), -float(r.get("score") or 0), r.get("symbol", "")))
    return {"updated": data.get("updated"), "count": len(results), "signals": sum(1 for r in results if r.get("signal")), "results": results}


@app.get("/api/market-mood")
async def market_mood_view():
    import market_mood
    return _fresh(market_mood.KEY, {}) or {}


@app.get("/api/admin/check")
async def admin_check(x_admin_password: str = Header("", alias="X-Admin-Password")):
    return {"protected": bool(ADMIN_PASSWORD), "ok": (not ADMIN_PASSWORD) or x_admin_password == ADMIN_PASSWORD}


# ---- Paper account (pretend money on real prices; you open/close, or auto-open selected strategies) ----
import paper as _paper
from typing import List, Optional


class PaperSettings(BaseModel):
    start_balance: float = 1000.0
    risk_pct: float = 1.0
    auto_strategies: List[str] = []
    time_stop_hours: float = 96
    default_stop_pct: float = 3.0


class PaperParse(BaseModel):
    text: str


class PaperOpen(BaseModel):
    symbol: str
    entry: Optional[float] = None
    stop: float
    targets: List[float]
    at_market: bool = True
    source: str = "manual"
    note: str = ""
    time_stop_hours: Optional[float] = None


def _last_price(symbol):
    c = get_klines(symbol, "1m", 3)
    if not c: raise HTTPException(400, f"No price for {symbol}")
    return float(c[-1]["close"])


def _paper_refresh(acc, force=False):
    now = time.time()
    if force or now - float(acc.get("_refreshed", 0) or 0) > 60:
        _paper.update(acc, lambda s, n: get_klines(s, "15m", n), now)
        acc["_refreshed"] = now
        _save(_paper.KEY, acc)


@app.get("/api/paper")
async def paper_account():
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    try: _paper_refresh(acc)
    except Exception: pass
    return {"settings": acc["settings"], "summary": _paper.summary(acc), "open": acc["open"],
            "closed": acc["closed"][:200], "equity": acc["equity"]}


@app.post("/api/paper/settings")
async def paper_settings(body: PaperSettings, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    if body.start_balance <= 0 or not (0.1 <= body.risk_pct <= 10): raise HTTPException(400, "balance > 0 and risk 0.1-10%")
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    acc["settings"] = {"start_balance": body.start_balance, "risk_pct": body.risk_pct,
                       "auto_strategies": [s for s in body.auto_strategies if s in STRATEGIES], "time_stop_hours": body.time_stop_hours,
                       "default_stop_pct": min(max(body.default_stop_pct, 0.5), 20)}
    _save(_paper.KEY, acc); return {"ok": True, "settings": acc["settings"]}


class CloneVerifyReq(BaseModel):
    text: str
    posted_at: int = 0          # ms; 0 = now


@app.get("/api/clone-verify")
async def clone_verify_list():
    import clone_verify as _cv
    log = _fresh(_cv.KEY, []) or []
    return {"stats": _cv.stats(log), "checks": log[:200]}


@app.post("/api/clone-verify")
async def clone_verify_run(body: CloneVerifyReq, x_admin_password: str = Header("", alias="X-Admin-Password")):
    """Compare one pasted KDRX post with what our KDRX Clone said at that moment, and keep the score."""
    import time as _t
    import clone_verify as _cv
    _admin(x_admin_password)
    try: parsed = _paper.parse_signal(body.text)
    except ValueError as e: raise HTTPException(400, str(e))
    at = int(body.posted_at or _t.time() * 1000)
    if at > _t.time() * 1000 + 60000: raise HTTPException(400, "That time is in the future")
    try: res = _cv.verify(parsed, at, lambda s, tf, n, end: get_klines(s, tf, n, end))
    except ValueError as e: raise HTTPException(400, str(e))
    log = _fresh(_cv.KEY, []) or []
    _cv.add(log, res); _save(_cv.KEY, log)
    return {"result": res, "stats": _cv.stats(log)}


@app.post("/api/paper/parse")
async def paper_parse(body: PaperParse):
    try: p = _paper.parse_signal(body.text)
    except ValueError as e: raise HTTPException(400, str(e))
    try: p["current_price"] = _last_price(p["symbol"])
    except Exception: p["current_price"] = None
    acc = _paper.load(lambda k, d=None: _fresh(k, d)); bal = _paper.balance(acc)
    p["risk_usd"] = round(bal * acc["settings"]["risk_pct"] / 100, 2); p["balance"] = round(bal, 2)
    return p


@app.post("/api/paper/open")
async def paper_open(body: PaperOpen, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    sym = body.symbol.upper().strip().replace("/", "")
    if not sym.endswith("USDT"): sym = sym.replace("USD", "") + "USDT"
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    try:
        if body.at_market or body.entry is None:
            px = _last_price(sym)
            pos = _paper.open_position(acc, sym, body.entry or px, body.stop, sorted(body.targets), time.time(), source=body.source,
                                       kind="market", note=body.note, market_price=px, his_entry=body.entry if body.source == "kdrx" else None,
                                       time_stop_hours=body.time_stop_hours)
        else:
            pos = _paper.open_position(acc, sym, body.entry, body.stop, sorted(body.targets), time.time(), source=body.source,
                                       kind="limit", note=body.note, time_stop_hours=body.time_stop_hours)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _save(_paper.KEY, acc); return {"ok": True, "position": pos}


@app.post("/api/paper/close/{pid}")
async def paper_close(pid: str, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    pos = next((p for p in acc["open"] if p["id"] == pid), None)
    if not pos: raise HTTPException(404, "Position not found")
    now = time.time()
    if pos["status"] == "pending":
        pos.update(status="cancelled", closed_at=now, exit_reason="cancelled by you", pnl_usd=0.0, ret_pct=0.0)
    else:
        _paper._close(pos, _last_price(pos["symbol"]), now, "closed by you")
    acc["open"].remove(pos); acc["closed"].insert(0, pos)
    acc["equity"].append([now, round(_paper.balance(acc), 2)])
    _save(_paper.KEY, acc); return {"ok": True, "position": pos, "balance": round(_paper.balance(acc), 2)}


@app.post("/api/paper/reset")
async def paper_reset(x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    _save(_paper.KEY, {"settings": acc["settings"], "open": [], "closed": [], "equity": []}); return {"ok": True}


# ---- Signal history: every scanner signal, your decision (enter / skip) and what happened after ----
import signals_log as _sl
import hashlib as _hashlib
from fastapi import Request
from telegram_alerts import telegram_api as _tg


def _signal_entry(sig_id, now=None):
    """Enter a logged signal as a paper trade. Returns (signal, position) or raises HTTPException."""
    now = now or time.time()
    log = _fresh(_sl.KEY, []) or []
    sig = next((x for x in log if x["id"] == sig_id), None)
    if not sig: raise HTTPException(404, "Signal not found")
    if sig["decision"] == "entered": raise HTTPException(409, "Already entered")
    if now - sig["t"] > 24 * 3600: raise HTTPException(410, "Signal is older than 24 hours")
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    try:
        pos = _paper.open_from_signal(acc, sig, _last_price(sig["symbol"]), now)
    except ValueError as e:
        raise HTTPException(400, str(e))
    sig.update(decision="entered", position_id=pos["id"], decided_at=now)
    _save(_paper.KEY, acc); _save(_sl.KEY, log)
    return sig, pos


def _signal_skip(sig_id):
    log = _fresh(_sl.KEY, []) or []
    sig = next((x for x in log if x["id"] == sig_id), None)
    if not sig: raise HTTPException(404, "Signal not found")
    if sig["decision"] == "waiting":
        sig.update(decision="skipped", decided_at=time.time()); _save(_sl.KEY, log)
    return sig


_PRICES = {"t": 0, "p": {}}


def _all_prices():
    """Every Binance Spot price in one request, kept 20 s."""
    import time as _t
    if _t.time() - _PRICES["t"] > 20:
        try:
            from binance_data import _get as _bget
            _PRICES["p"] = {r["symbol"]: float(r["price"]) for r in _bget("/api/v3/ticker/price")}
            _PRICES["t"] = _t.time()
        except Exception:
            pass
    return _PRICES["p"]


@app.get("/api/signals")
async def signals_history():
    log = _fresh(_sl.KEY, []) or []
    prices = _all_prices()
    acc = _paper.load(lambda k, d=None: _fresh(k, d))
    pos = {p["id"]: p for p in acc["open"] + acc["closed"]}
    out = []
    for x in log:
        y = dict(x)
        now_p = prices.get(x.get("symbol"))
        if now_p and x.get("price"):
            y["now_price"] = now_p
            y["now_pct"] = round((now_p / x["price"] - 1) * 100, 2)      # P/L % if bought at the signal price
        p = pos.get(x.get("position_id"))
        if p:
            y["trade"] = {"status": p["status"], "pnl_usd": p.get("pnl_usd"), "open_pnl_usd": p.get("open_pnl_usd"),
                          "entry": p["entry"], "exit_reason": p.get("exit_reason"), "stage": p.get("stage")}
        out.append(y)
    return {"signals": out, "stats": _sl.stats(log), "count": len(out)}


@app.post("/api/signals/{sig_id}/enter")
async def signal_enter(sig_id: str, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    sig, pos = _signal_entry(sig_id)
    return {"ok": True, "signal": sig, "position": pos}


@app.post("/api/signals/{sig_id}/skip")
async def signal_skip(sig_id: str, x_admin_password: str = Header("", alias="X-Admin-Password")):
    _admin(x_admin_password)
    return {"ok": True, "signal": _signal_skip(sig_id)}


def _webhook_secret():
    return _hashlib.sha256(("tg-webhook|" + (TELEGRAM_BOT_TOKEN or "")).encode()).hexdigest()[:32]


@app.post("/api/telegram/setup")
async def telegram_setup(request: Request, x_admin_password: str = Header("", alias="X-Admin-Password")):
    """Connect the Enter / Skip buttons: tells Telegram where to send button taps."""
    _admin(x_admin_password)
    if not TELEGRAM_BOT_TOKEN: raise HTTPException(400, "Telegram bot is not configured")
    base = f"https://{request.headers.get('x-forwarded-host') or request.headers.get('host')}"
    r = _tg("setWebhook", url=f"{base}/api/telegram/webhook", secret_token=_webhook_secret(),
            allowed_updates='["callback_query"]', drop_pending_updates="true")
    return {"ok": bool(r and r.get("ok")), "telegram": r}


@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request):
    if request.headers.get("x-telegram-bot-api-secret-token") != _webhook_secret():
        raise HTTPException(401, "bad secret")
    upd = await request.json()
    cq = upd.get("callback_query") or {}
    data = cq.get("data") or ""; msg = cq.get("message") or {}
    chat = str((msg.get("chat") or {}).get("id", ""))
    if not cq or (TELEGRAM_CHAT_ID and chat != str(TELEGRAM_CHAT_ID)):
        return {"ok": True}
    kind, _, sig_id = data.partition(":")
    try:
        if kind == "e":
            sig, pos = _signal_entry(sig_id)
            text = (f"✅ Entered {pos['symbol']} at {pos['entry']:.8g}" if pos["status"] == "open"
                    else f"🕓 Limit order placed for {pos['symbol']} at {pos['entry']:.8g}")
            _tg("answerCallbackQuery", callback_query_id=cq["id"], text=text)
            _tg("sendMessage", chat_id=chat, reply_to_message_id=msg.get("message_id"),
                text=f"{text}\nStop {pos['stop']:.8g} • targets {' / '.join(f'{t:.8g}' for t in pos['targets'])}\nRisk ${pos['risk_usd']:.2f} • size ${pos['value_usd']:.2f}\n💰 Follow it in the Paper account tab.")
        elif kind == "s":
            _signal_skip(sig_id)
            _tg("answerCallbackQuery", callback_query_id=cq["id"], text="Skipped — the result will still appear in Signal history")
        _tg("editMessageReplyMarkup", chat_id=chat, message_id=msg.get("message_id"), reply_markup='{"inline_keyboard":[]}')
    except HTTPException as e:
        _tg("answerCallbackQuery", callback_query_id=cq.get("id"), text=str(e.detail)[:190], show_alert="true")
    return {"ok": True}


# ---- Website pages when running outside Vercel (Render, local): Vercel serves public/ itself ----
_PUBLIC = os.path.join(ROOT, "public")
if os.path.isdir(_PUBLIC) and not os.environ.get("VERCEL"):
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=_PUBLIC, html=True), name="site")
