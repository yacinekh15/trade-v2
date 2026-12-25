"""Trade-HHJ Vercel API for the fresh multi-strategy Binance Spot scanner."""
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

def _save(key,payload):
    MEM_RESULTS[key]=payload
    try:set_json(key,payload)
    except Exception:pass

def _load(key,default):
    if key in MEM_RESULTS:return MEM_RESULTS[key]
    try:return get_json(key,default)
    except Exception:return default

def do_scan(tf,strategy,telegram_enabled=False):
    started=time.time(); coins=load_coins()
    payload=run_scan(coins,tf,strategy,CANDLE_LOOKBACK,LIQUIDITY_MIN_USDT)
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
    return {"status":"ok","python":sys.version.split()[0],"upstash_configured":upstash_configured(),"telegram_configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),"timeframes":TIMEFRAMES,"coin_count":len(load_coins()),"strategies":list(STRATEGIES)}

@app.get("/api/config")
async def config_endpoint():
    return {"timeframes":TIMEFRAMES,"strategies":list(STRATEGIES),"all_strategies":list(STRATEGIES),"default_timeframe":DEFAULT_TIMEFRAME,"auto_scan_seconds":AUTO_SCAN_SECONDS,"liquidity_min_usdt":LIQUIDITY_MIN_USDT,"telegram_configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),"coin_count":len(load_coins())}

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
    a=run_scan(req.symbols, req.timeframe, req.strategy, CANDLE_LOOKBACK, LIQUIDITY_MIN_USDT)
    results=a["results"]; signals=a["signals"]
    alerts=alert_signals(signals,req.timeframe,req.telegram)
    return {"ok":True,"results":results,"signals":signals,"failed":a["failed"],"skipped":a["skipped"],"liquidity_error":a["liquidity_error"],"alerts":alerts}

@app.get("/api/settings/telegram")
async def get_telegram_setting():
    default=TELEGRAM_ENABLED_DEFAULT
    return {"enabled":bool(_load("settings:telegram",{"enabled":default}).get("enabled",default)),"configured":bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)}

@app.post("/api/settings/telegram")
async def set_telegram_setting(setting: TelegramSetting):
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
async def add_paper_trade(trade: PaperTrade):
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
async def auto_scan_set_settings(body: AutoScanSettings):
    settings = clean_settings(body.model_dump() if hasattr(body, "model_dump") else body.dict())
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
async def tracker_results():
    """Forward-test results of every tracked signal (paper trading on real prices, with fees)."""
    import tracker as _tr
    data = _fresh(_tr.KEY, {}) or {}
    closed = data.get("closed", []); active = data.get("active", [])
    return {"updated": data.get("updated"), "stats": _tr.stats(closed),
            "active": sorted(active, key=lambda r: -r.get("created", 0)),
            "closed": sorted(closed, key=lambda r: -(r.get("closed_at") or 0))[:300],
            "cancelled": sum(1 for r in closed if r.get("status") == "cancelled")}
