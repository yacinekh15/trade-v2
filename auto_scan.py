"""Server-side Auto Scan: keeps the scanner running when no browser is open.

An external timer (cron-job.org, every 2 minutes) calls /api/auto-scan.
Each call scans the next batch of coins for every job in AUTO_SCAN_JOBS,
so the whole coin list is covered every few calls. A Telegram alert is sent
only when a coin NEWLY reaches a signal (not again while it stays a signal).

Env settings (all optional):
  AUTO_SCAN_JOBS   default "KDRX_V2:1h,KDRX_V2:4h"   (STRATEGY:timeframe, comma separated)
  AUTO_SCAN_BATCH  default 60                         (coins per call)

Uses 3 Upstash commands per call (settings, state get, state set).
"""
import os
import time

from config import CANDLE_LOOKBACK, LIQUIDITY_MIN_USDT, TIMEFRAMES
from scanner import run_scan
from strategy_engine import STRATEGIES

STATE_KEY = "autoscan:state:v1"
BATCH = max(5, int(os.environ.get("AUTO_SCAN_BATCH", "60")))


def parse_jobs(raw=None):
    raw = raw if raw is not None else os.environ.get("AUTO_SCAN_JOBS", "KDRX_V2:1h,KDRX_V2:4h")
    jobs = []
    for part in raw.split(","):
        if ":" not in part:
            continue
        strategy, tf = (x.strip() for x in part.split(":", 1))
        if strategy in STRATEGIES and tf in TIMEFRAMES and (strategy, tf) not in jobs:
            jobs.append((strategy, tf))
    return jobs


def format_alert(r, timeframe):
    plan = r.get("trade_plan") if r.get("setup_type") == "KDRX_V2" else None
    if plan:
        return (f"KDRX V2 • NEW 5/5 SIGNAL (auto scan)\n{r['symbol']} | {timeframe} (trend: {r.get('higher_timeframe')})\n"
                f"{plan['entry_type']}: {plan['entry']}\nStop: {plan['stop']} (-{plan['stop_pct']}%)\n"
                f"TP1: {plan['tp1']}  TP2: {plan['tp2']}  TP3: {plan['tp3']}\n"
                f"Size: {plan['position_pct_of_account']}% of account (risk {plan['risk_pct_of_account']}%)\n"
                f"Time stop: {plan['time_stop_hours']}h\n{plan['management']}\n\nScanner only — manually verify the chart.")
    return (f"TRADE-HHJ auto scan • NEW SIGNAL\n{r['symbol']} | {timeframe}\nSetup: {r['setup_type']}\n"
            f"Score: {r.get('score', 0)}/100\nReference: {r.get('entry_reference') or r.get('price')}\n"
            f"Why: {'; '.join(r.get('reasons', [])[:5])}\n\nScanner only — manually verify the chart.")


def run_auto_scan(coins, get_json, set_json, send_message, telegram_enabled, jobs=None, scan=run_scan, now=None):
    now = time.time() if now is None else now
    jobs = parse_jobs() if jobs is None else jobs
    if not coins or not jobs:
        return {"ok": False, "reason": "no coins or no valid AUTO_SCAN_JOBS"}

    state = get_json(STATE_KEY, {}) or {}
    active = state.get("active", {})           # "STRATEGY|tf|SYMBOL" -> {"since": ts, "entry": ...}
    cursor = int(state.get("cursor", 0)) % len(coins)
    batch = coins[cursor:cursor + BATCH]
    next_cursor = cursor + len(batch)
    sweep_done = next_cursor >= len(coins)

    report, new_signals, sent, failed = [], [], 0, 0
    for strategy, tf in jobs:
        try:
            payload = scan(batch, tf, strategy, CANDLE_LOOKBACK, LIQUIDITY_MIN_USDT)
        except Exception as e:                  # one bad job must not stop the others
            report.append({"job": f"{strategy}:{tf}", "error": str(e)[:200]})
            continue
        scanned = set()
        for r in payload.get("results", []):
            key = f"{strategy}|{tf}|{r['symbol']}"
            scanned.add(key)
            if r.get("signal"):
                if key not in active:
                    active[key] = {"since": now, "entry": r.get("entry_reference"), "score": r.get("score")}
                    new_signals.append(f"{r['symbol']} {strategy} {tf}")
                    if telegram_enabled:
                        if send_message(format_alert(r, tf)):
                            sent += 1
                        else:
                            failed += 1
            else:
                active.pop(key, None)
        # coins in the batch that were skipped (low liquidity / data error) are no longer active
        for sym in batch:
            key = f"{strategy}|{tf}|{sym}"
            if key not in scanned:
                active.pop(key, None)
        report.append({"job": f"{strategy}:{tf}", "results": len(payload.get("results", [])),
                       "signals": len(payload.get("signals", [])), "failed": len(payload.get("failed", [])),
                       "skipped": len(payload.get("skipped", []))})

    state = {
        "cursor": 0 if sweep_done else next_cursor,
        "active": active,
        "last_run": now,
        "last_sweep_done": now if sweep_done else state.get("last_sweep_done"),
        "jobs": [f"{s}:{t}" for s, t in jobs],
        "calls": int(state.get("calls", 0)) + 1,
    }
    set_json(STATE_KEY, state)
    return {"ok": True, "batch": f"{cursor + 1}-{cursor + len(batch)} of {len(coins)}", "sweep_done": sweep_done,
            "jobs": report, "new_signals": new_signals, "telegram_sent": sent, "telegram_failed": failed,
            "telegram_enabled": telegram_enabled, "active_signals": len(active)}
