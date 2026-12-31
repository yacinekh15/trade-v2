"""Server Auto Scan: runs on the server, so alerts arrive with the browser closed.

You control it from the website ("Server Auto Scan" panel):
  * ON / OFF switch
  * which strategies and timeframes to scan (any combination)
  * Telegram alerts on / off
Settings are saved in Upstash (key settings:autoscan:v1).

An external timer (e.g. cron-job.org, every 2 minutes) calls /api/auto-scan.
Each call scans the next batch of coins for every selected strategy/timeframe,
so the whole coin list is covered every few calls. A Telegram alert is sent
only when a coin NEWLY becomes a signal (not again while it stays a signal).
"""
import time

from config import CANDLE_LOOKBACK, LIQUIDITY_MIN_USDT, TIMEFRAMES
from scanner import run_scan
from binance_data import liquidity_filter, get_klines
import tracker
import market_mood
import kdrx_live
import paper
import signals_log
from datetime import datetime, timezone
TRACK_EVERY_SECONDS = 600
PAPER_EVERY_SECONDS = 240
TF_SECONDS = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}
SLOW_EVERY_SECONDS = 3600        # market mood + KDRX sync
RESULTS_KEY = "autoscan:results:v1"
RESULTS_SAVE_SECONDS = 180
MAX_STORED_RESULTS = 500
from strategy_engine import STRATEGIES

STATE_KEY = "autoscan:state:v1"
SETTINGS_KEY = "settings:autoscan:v1"
MAX_JOBS = 16
REQUEST_BUDGET = 240          # Binance candle requests per call (keeps each call well under Vercel's 60 s)
FIXED_TF = {"VWAP_RSI_15M_EMA200": "5m"}   # this strategy always runs on 5m
DEFAULT_SETTINGS = {"enabled": False, "telegram": True, "jobs": ["KDRX_V2:1h", "KDRX_V2:4h"]}


def parse_jobs(items):
    """['KDRX_V2:1h', ...] -> [('KDRX_V2', '1h'), ...]; drops unknown/duplicate entries."""
    if isinstance(items, str):
        items = items.split(",")
    jobs = []
    for part in items or []:
        if ":" not in str(part):
            continue
        strategy, tf = (x.strip() for x in str(part).split(":", 1))
        tf = FIXED_TF.get(strategy, tf)
        if strategy in STRATEGIES and tf in TIMEFRAMES and (strategy, tf) not in jobs:
            jobs.append((strategy, tf))
    return jobs[:MAX_JOBS]


def clean_settings(raw):
    raw = raw or {}
    jobs = parse_jobs(raw.get("jobs", DEFAULT_SETTINGS["jobs"]))
    return {"enabled": bool(raw.get("enabled", False)),
            "telegram": bool(raw.get("telegram", True)),
            "jobs": [f"{s}:{t}" for s, t in jobs],
            "min_volume_usdt": clean_min_volume(raw.get("min_volume_usdt")),
            "his_filter": bool(raw.get("his_filter", True))}


def clean_min_volume(v):
    """Minimum 24h volume in USDT for all scans; 0 = filter off (only coins listed on Binance Spot)."""
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return float(LIQUIDITY_MIN_USDT)


def batch_size(jobs):
    """Fewer coins per call when more candle sets must be downloaded."""
    sets = 0
    for tf in {t for _, t in jobs}:
        strategies = {s for s, t in jobs if t == tf}
        sets += 1 + ("KDRX_V2" in strategies or "KDRX_CLONE" in strategies) + ("VWAP_RSI_15M_EMA200" in strategies)
    return max(10, min(60, REQUEST_BUDGET // max(1, sets)))


def format_alert(r, timeframe):
    text = _format_alert(r, timeframe)
    if r.get("triggered_at"):
        import datetime as _dt
        t = _dt.datetime.fromtimestamp((int(r["triggered_at"]) + 1) / 1000, _dt.timezone.utc).strftime("%d %b %H:%M UTC")
        ago = r.get("triggered_candles_ago", 0)
        when = "on the last closed candle" if ago == 0 else (f"{ago}+ candles ago" if r.get("triggered_capped") else f"{ago} candle{'s' if ago != 1 else ''} ago")
        text += f"\n⏱ Triggered: {t} ({when})"
    return text


def _format_alert(r, timeframe):
    pump = r.get("trade_plan") if r.get("setup_type") == "PUMP_EARLY" else None
    if pump:
        ind = r.get("indicators", {})
        return (f"🚀 EARLY PUMP\n{r['symbol']} | {timeframe}\n"
                f"Volume {ind.get('volume_x')}x average • taker buys {ind.get('taker_buy_pct')}% • RSI {ind.get('rsi')}\n"
                f"Price: {pump['entry']}\nStop: {pump['stop']} (-{pump['stop_pct']}%)\nTP1: {pump['tp1']}  TP2: {pump['tp2']}\n"
                f"⚠️ Not backtested. Pumps reverse fast — never chase.\n\nScanner only — manually verify the chart.")
    plan = r.get("trade_plan") if r.get("setup_type") == "KDRX_V2" else None
    if plan:
        return (f"KDRX V2 • NEW 5/5 SIGNAL (auto scan)\n{r['symbol']} | {timeframe} (trend: {r.get('higher_timeframe')})\n"
                f"{plan['entry_type']}: {plan['entry']}\nStop: {plan['stop']} (-{plan['stop_pct']}%)\n"
                f"TP1: {plan['tp1']}  TP2: {plan['tp2']}  TP3: {plan['tp3']}\n"
                f"Size: {plan['position_pct_of_account']}% of account (risk {plan['risk_pct_of_account']}%)\n"
                f"Time stop: {plan['time_stop_hours']}h\n{plan['management']}\n\nScanner only — manually verify the chart.")
    label = STRATEGIES.get(r.get("setup_type"), r.get("setup_type"))
    return (f"TRADE-HHJ auto scan • NEW SIGNAL\n{r['symbol']} | {timeframe}\nStrategy: {label}\n"
            f"Status: {r.get('status', 'SIGNAL')} • Score: {r.get('score', 0)}/100\n"
            f"Price: {r.get('entry_reference') or r.get('price')}\n"
            f"Why: {'; '.join(r.get('reasons', [])[:5])}\n\nScanner only — manually verify the chart.")


def _send(send_message, text, buttons=None):
    """Send with Enter/Skip buttons when the sender supports them (plain text otherwise)."""
    try:
        return send_message(text, buttons=buttons)
    except TypeError:
        return send_message(text)


def run_auto_scan(coins, get_json, set_json, send_message, telegram_configured, scan=run_scan, now=None,
                  liquidity=liquidity_filter, fetch_candles=None, fetch_kdrx=None):
    now = time.time() if now is None else now
    t0 = time.monotonic()
    elapsed = lambda: time.monotonic() - t0       # Vercel stops a call at 60 s: optional work only if time is left
    def mark(stage):                               # timing in the server log (Vercel → Logs)
        print(f"[auto-scan] {stage} at {elapsed():.1f}s", flush=True)
    settings = clean_settings(get_json(SETTINGS_KEY, DEFAULT_SETTINGS))
    state = get_json(STATE_KEY, {}) or {}
    # after a long stop (paused server, timer off) the saved "active" list is stale: re-seed, so setups that
    # formed while nothing was watching are recorded quietly instead of arriving as a burst of "new" alerts
    if state.get("last_run") and now - float(state["last_run"]) > 6 * 3600:
        state["seeded_jobs"] = []
    state["last_ping"] = now

    if not settings["enabled"]:
        state["active"] = {}                     # start fresh next time it is turned on
        state["seeded_jobs"] = []                # first pass after switching on only records current matches
        set_json(STATE_KEY, state)
        return {"ok": True, "enabled": False, "message": "Server Auto Scan is OFF on the website."}
    jobs = parse_jobs(settings["jobs"])
    if not coins or not jobs:
        set_json(STATE_KEY, state)
        return {"ok": False, "enabled": True, "message": "No strategy selected."}

    send_tg = settings["telegram"] and telegram_configured
    wanted = {f"{s}|{t}" for s, t in jobs}
    # a job's first full pass (newly ticked, or Auto Scan just switched on) only records coins that
    # already match: no alert and no tracked trade, so only genuinely new signals count
    seeded_raw = state.get("seeded_jobs")
    seeded = set(wanted) if seeded_raw is None else (set(seeded_raw) & wanted)
    active = {k: v for k, v in (state.get("active") or {}).items() if k.rsplit("|", 1)[0] in wanted}
    # Only scan when a new candle has closed: once every coin was checked for the current candle
    # of the fastest selected timeframe, the next timer calls just follow trades (saves server CPU).
    step = min(TF_SECONDS.get(t, 3600) for _, t in jobs)
    bucket = int(now // step)
    idle = (int(state.get("cursor", 0) or 0) == 0 and state.get("swept_bucket") == bucket
            and state.get("swept_jobs") == sorted(wanted))
    report, new_signals, sent, failed_tg, to_track, fresh_results, logged = [], [], 0, 0, [], {}, []
    universe, eligible_set, cursor, batch, sweep_done = list(state.get("universe") or coins), set(), 0, [], False
    if idle:
        state["last_run"] = now
        state["idle_calls"] = int(state.get("idle_calls", 0)) + 1
    else:
        # Volume filter first (one Binance call; website setting, 0 = off), then scan only the eligible coins.
        # Usually all eligible coins fit in one call, so every timer call checks every coin.
        eligible, _low, liq_error = liquidity(coins, settings["min_volume_usdt"])
        mark("volume filter done")
        universe = eligible if eligible else ([] if not liq_error else list(coins))
        eligible_set = set(universe)
        active = {k: v for k, v in active.items() if k.rsplit("|", 1)[1] in eligible_set}
        if not universe:
            state.update({"active": active, "eligible_coins": 0, "last_run": now})
            set_json(STATE_KEY, state)
            return {"ok": True, "enabled": True, "message": "No coin passed the volume filter.", "active_signals": len(active)}
        size = batch_size(jobs)
        cursor = int(state.get("cursor", 0)) % len(universe)
        batch = universe[cursor:cursor + size]
        next_cursor = cursor + len(batch)
        sweep_done = next_cursor >= len(universe)

        for tf in sorted({t for _, t in jobs}, key=TIMEFRAMES.index):
            strategies = [s for s, t in jobs if t == tf]
            try:
                payload = scan(batch, tf, strategies, CANDLE_LOOKBACK, 0)   # already liquidity-filtered
            except Exception as e:                   # one bad timeframe must not stop the others
                report.append({"timeframe": tf, "strategies": strategies, "error": str(e)[:200]})
                continue
            seen_keys = set()
            # coins that just joined the scan (e.g. volume filter lowered): their first pass only records
            # current matches, like a newly ticked strategy, so no burst of old setups is alerted/tracked
            known = state.get("known_coins")
            known = set(known) if known is not None else set(universe)
            # KDRX Clone "his selection" filter: lowest +DI first, so the per-candle cap keeps those (like his picks)
            results = sorted(payload.get("results", []), key=lambda x: (x.get("setup_type") != "KDRX_CLONE",
                             float(((x.get("indicators") or {}).get("pdi")) or 99)))
            for r in results:
                if r.get("setup_type") not in strategies:
                    continue
                key = f"{r['setup_type']}|{tf}|{r['symbol']}"
                seen_keys.add(key)
                fresh_results[key] = r
                if r.get("signal"):
                    if key not in active and (f"{r['setup_type']}|{tf}" not in seeded or r["symbol"] not in known):
                        active[key] = {"since": now, "price": r.get("entry_reference") or r.get("price"),
                                       "score": r.get("score"), "seeded": True}
                    elif key not in active and r["setup_type"] == "KDRX_CLONE" and settings["his_filter"] \
                            and _his_filter_blocks(state, r, tf, now):
                        active[key] = {"since": now, "price": r.get("entry_reference") or r.get("price"),
                                       "score": r.get("score"), "filtered": True}
                    elif key not in active:
                        active[key] = {"since": now, "price": r.get("entry_reference") or r.get("price"),
                                       "score": r.get("score")}
                        new_signals.append(f"{r['symbol']} {r['setup_type']} {tf}")
                        if r.get("trade_plan"):
                            to_track.append((r, tf))
                        entry = signals_log.make(r, tf, now); logged.append(entry)
                        if send_tg:
                            if _send(send_message, format_alert(r, tf), [[("💰 Enter (paper)", f"e:{entry['id']}"), ("❌ Skip", f"s:{entry['id']}")]]):
                                sent += 1
                            else:
                                failed_tg += 1
                else:
                    active.pop(key, None)
            for s in strategies:                     # skipped coins (low liquidity / no data) are not active
                for sym in batch:
                    k = f"{s}|{tf}|{sym}"
                    if k not in seen_keys:
                        active.pop(k, None)
            report.append({"timeframe": tf, "strategies": strategies,
                           "results": len(payload.get("results", [])), "signals": len(payload.get("signals", [])),
                           "failed": len(payload.get("failed", [])), "skipped": len(payload.get("skipped", []))})

        state.update({
            "cursor": 0 if sweep_done else next_cursor,
            "active": active,
            "last_run": now,
            "last_sweep_done": now if sweep_done else state.get("last_sweep_done"),
            "calls": int(state.get("calls", 0)) + 1,
            "seeded_jobs": sorted(seeded | wanted) if sweep_done else sorted(seeded),
            "eligible_coins": len(universe),
            "known_coins": sorted((set(state["known_coins"]) if state.get("known_coins") is not None else set(universe))
                                  | (set(universe) if sweep_done else set())),
            "last_report": report,
        })
        if cursor == 0:
            state["sweep_bucket"] = bucket
        if sweep_done:
            state.update({"swept_bucket": state.get("sweep_bucket", bucket), "swept_jobs": sorted(wanted),
                          "universe": list(universe)})
    mark("scan done" if not idle else "idle")
    set_json(STATE_KEY, state)                   # scan progress is saved even if the follow-up work runs out of time
    fetch = fetch_candles or (lambda s, tf, n: get_klines(s, tf, n))
    extras, mood_out = [], None
    if elapsed() < 10 and now - float(state.get("last_slow", 0) or 0) >= SLOW_EVERY_SECONDS:
        state["last_slow"] = now
        try:                                     # market mood (warning banner + context for tracked trades)
            daily = _fetch_parallel(universe[:80], lambda s: fetch(s, "1d", 210))   # 8 at a time: ~5 s, not ~50 s
            mood_out = market_mood.compute([s for s in universe[:80] if s in daily], lambda s: daily[s], now)
            if mood_out:
                set_json(market_mood.KEY, mood_out)
        except Exception as e:
            mood_out = {"error": str(e)[:200]}
        try:                                     # KDRX's own published signals, tracked at real prices
            extras = (fetch_kdrx or kdrx_live.fetch_records)(now)
        except Exception:
            extras = []
    mark("slow jobs done")
    mood = mood_out if (mood_out and "error" not in mood_out) else (get_json(market_mood.KEY, None) if to_track else None)
    # forward-test tracker: add new signals that have a trade plan, re-check open ones every 10 min
    track = None
    if (to_track or extras or now - float(state.get("last_track", 0) or 0) >= TRACK_EVERY_SECONDS) and elapsed() < 30:
        try:
            ctx = {"market_above_ema200_pct": mood.get("above_ema200_pct"), "market_level": mood.get("level")} if mood else None
            n_check = 25 if elapsed() < 10 else 10
            # download the trades to re-check in parallel (8 at a time, 15 s cap) so one slow coin can't stall the call
            recs = sorted((get_json(tracker.KEY, {}) or {}).get("active", []), key=lambda r: r.get("last_check", 0))[:n_check]
            def _need(r):
                return min(1000, max(5, int((now * 1000 - r["signal_time"]) / tracker.TF_MS[r["tf"]]) + 3))
            got = _fetch_parallel(list(range(len(recs))), lambda i: fetch(recs[i]["symbol"], recs[i]["tf"], _need(recs[i])), timeout=15) if recs else {}
            cache = {(r["symbol"], r["tf"]): c for r, c in ((r, got.get(i)) for i, r in enumerate(recs)) if c}
            def cached(sym, tf, n):
                if (sym, tf) in cache:
                    return cache[(sym, tf)]
                raise RuntimeError("not downloaded this call")
            track = tracker.update(get_json, set_json, cached, to_track, now=now, max_fetch=n_check,
                                   notify=send_message if send_tg else None, context=ctx, extra_records=extras)
            state["last_track"] = now
        except Exception as e:                   # tracking must never break scanning
            track = {"error": str(e)[:200]}
    mark("tracker done")
    # signal history: every new signal + what the price did after it (1h / 4h / 24h)
    try:
        if logged or now - float(state.get("last_siglog", 0) or 0) >= TRACK_EVERY_SECONDS:
            log = get_json(signals_log.KEY, []) or []
            signals_log.add(log, logged)
            if elapsed() < 35:
                signals_log.update_results(log, lambda s, n: fetch(s, "1h", n), now, max_fetch=30 if elapsed() < 15 else 10,
                                           parallel=lambda syms, fn: _fetch_parallel(syms, fn, timeout=12))
            set_json(signals_log.KEY, log); state["last_siglog"] = now
    except Exception:
        pass                                     # history must never break scanning
    mark("signal history done")
    # paper account: auto-open signals of the strategies you selected, then follow open positions
    try:
        acc = paper.load(get_json)
        auto = set(acc["settings"].get("auto_strategies") or [])
        opened = 0
        for r, tf in to_track:
            p = r.get("trade_plan") or {}
            if r.get("setup_type") not in auto or not p.get("entry") or not p.get("stop") or not p.get("tp1"):
                continue
            if any(o["symbol"] == r["symbol"] and o["source"] == r["setup_type"] for o in acc["open"]):
                continue
            tps = [x for x in (p.get("tp1"), p.get("tp2"), p.get("tp3")) if x]
            limit = "LIMIT" in str(p.get("entry_type", "")).upper() or "DIP" in str(p.get("entry_type", "")).upper()
            try:
                if limit:
                    paper.open_position(acc, r["symbol"], float(p["entry"]), float(p["stop"]), tps, now, source=r["setup_type"],
                                        kind="limit", note=f"auto {tf}")
                else:
                    paper.open_position(acc, r["symbol"], float(p["entry"]), float(p["stop"]), tps, now, source=r["setup_type"],
                                        kind="market", note=f"auto {tf}", market_price=float(r.get("price") or p["entry"]))
                opened += 1
                if send_tg:
                    send_message(f"💰 PAPER • {r['symbol']}\nAuto-opened from {r['setup_type'].replace('_', ' ')} {tf}")
            except ValueError:
                pass
        if opened or (acc["open"] and elapsed() < 42 and now - float(state.get("last_paper", 0) or 0) >= PAPER_EVERY_SECONDS):
            state["last_paper"] = now
            paper.update(acc, lambda s, n: fetch(s, "15m", n), now, notify=send_message if send_tg else None)
            acc["_refreshed"] = now
            set_json(paper.KEY, acc)
    except Exception:
        pass                                     # paper account must never break scanning
    mark("paper done")
    # weekly Telegram summary: Sunday from 18:00 UTC, once a week
    dt = datetime.fromtimestamp(now, timezone.utc)
    if send_tg and dt.weekday() == 6 and dt.hour >= 18 and now - float(state.get("last_weekly", 0) or 0) > 6 * 86400:
        try:
            if send_message(tracker.weekly_summary((get_json(tracker.KEY, {}) or {}).get("closed", []), now)):
                state["last_weekly"] = now
        except Exception:
            pass
    if not idle:
        _save_live_results(get_json, set_json, state, fresh_results, wanted, eligible_set,
                           full_universe=(cursor == 0 and sweep_done), force=bool(new_signals), now=now)
    set_json(STATE_KEY, state)
    return {"ok": True, "enabled": True, "tracker": track, "eligible_coins": len(universe), "total_coins": len(coins),
            "batch": "idle: every coin already checked for this candle" if idle else f"{cursor + 1}-{cursor + len(batch)} of {len(universe)} eligible",
            "sweep_done": sweep_done, "jobs": settings["jobs"], "report": report, "new_signals": new_signals,
            "telegram_sent": sent, "telegram_failed": failed_tg, "telegram_enabled": send_tg,
            "active_signals": len(active)}


HIS_COOLDOWN_H = 48       # he never re-posted a coin within 48 h
HIS_MAX_PER_CANDLE = 2    # he posts ~1-3 a day, rarely more than 2 per hour


def _his_filter_blocks(state, r, tf, now):
    """KDRX's own selection, measured on his 187 published signals (Sep-Dec 2026): only BUY_NOW (never
    WAIT_DIP), no coin again within 48 h, at most 2 per candle (lowest +DI first). Alerts only: the strategy
    and its conditions are unchanged. Returns True when this signal should stay quiet."""
    if r.get("status") != "BUY_NOW":
        return True
    last = state.setdefault("his_last", {})
    if now - float(last.get(r["symbol"], 0)) < HIS_COOLDOWN_H * 3600:
        return True
    cap = state.setdefault("his_cap", {})
    slot = f"{tf}|{int(now // TF_SECONDS.get(tf, 3600))}"
    for k in [k for k in cap if k.split("|")[0] == tf and k != slot]:
        cap.pop(k)
    if cap.get(slot, 0) >= HIS_MAX_PER_CANDLE:
        return True
    cap[slot] = cap.get(slot, 0) + 1
    last[r["symbol"]] = now
    for k in [k for k, v in last.items() if now - float(v) > HIS_COOLDOWN_H * 3600]:
        last.pop(k)
    return False


def _fetch_parallel(symbols, fn, workers=8, timeout=20):
    """Download many coins at once (network waits overlap); coins that fail or are late are skipped."""
    from concurrent.futures import ThreadPoolExecutor, wait
    out = {}
    ex = ThreadPoolExecutor(max_workers=workers)
    futs = {ex.submit(fn, s): s for s in symbols}
    done, _ = wait(futs, timeout=timeout)
    ex.shutdown(wait=False, cancel_futures=True)     # never wait for late downloads
    for f in done:
        try:
            out[futs[f]] = f.result()
        except Exception:
            pass
    return out


def _save_live_results(get_json, set_json, state, fresh, wanted, eligible, full_universe, force, now):
    """Keep the latest result of every coin/strategy/timeframe for the website's Live page."""
    if not force and now - float(state.get("results_saved", 0) or 0) < RESULTS_SAVE_SECONDS:
        return False
    merged = {} if full_universe else (get_json(RESULTS_KEY, {}) or {}).get("results", {})
    merged.update(fresh)
    merged = {k: v for k, v in merged.items() if k.rsplit("|", 1)[0] in wanted and k.rsplit("|", 1)[1] in eligible}
    if len(merged) > MAX_STORED_RESULTS:
        keep = sorted(merged.items(), key=lambda kv: (not kv[1].get("signal"), -float(kv[1].get("score") or 0)))
        merged = dict(keep[:MAX_STORED_RESULTS])
    set_json(RESULTS_KEY, {"updated": now, "results": merged})
    state["results_saved"] = now
    return True
