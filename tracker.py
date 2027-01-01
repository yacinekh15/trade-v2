"""Signal tracker: follows every new signal that has a trade plan on real Binance candles
and records what really happened (fill, stop, targets, time stop), with fees.

Exit styles (same as the backtests):
  single : 100% at tp1 (KDRX V3)
  kdrx   : 50% tp1 -> stop to entry, 30% tp2, 20% tp3 (KDRX V2 / KDRX Clone)
  two    : 50% tp1 -> stop to entry, 50% tp2 (Pump detector)
Market entries fill at the open of the first candle after the signal; limit entries fill only if
price trades down to the entry within `limit_valid_candles`, and are cancelled if price reaches the
first target or the stop first. Same-candle stop and target = stop first (conservative).
Costs: 0.1% fee + 0.05% slippage per side.
"""
import time

COST_PCT = 0.15
TF_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
DEFAULT_TIME_STOP = {"5m": 192, "15m": 192, "1h": 96, "4h": 42, "1d": 21}
KEY = "tracker:v1"
MAX_CLOSED = 800


def make_record(r, timeframe, now=None):
    p = r.get("trade_plan") or {}
    if not p.get("entry") or not p.get("stop") or not p.get("tp1"):
        return None
    exits = p.get("exits") or ("kdrx" if p.get("tp3") else ("two" if p.get("tp2") else "single"))
    kind = "limit" if "LIMIT" in str(p.get("entry_type", "")).upper() or "DIP" in str(p.get("entry_type", "")).upper() else "market"
    return {"id": f"{r['setup_type']}|{timeframe}|{r['symbol']}|{r.get('signal_time')}", "strategy": r["setup_type"],
            "tf": timeframe, "symbol": r["symbol"], "signal_time": int(r.get("signal_time") or 0), "created": now or time.time(),
            "kind": kind, "entry": float(p["entry"]), "stop": float(p["stop"]), "tp1": float(p["tp1"]),
            "tp2": float(p["tp2"]) if p.get("tp2") else None, "tp3": float(p["tp3"]) if p.get("tp3") else None,
            "exits": exits, "valid": int(p.get("limit_valid_candles") or 12),
            "time_stop": int(p.get("time_stop_candles") or DEFAULT_TIME_STOP.get(timeframe, 48)),
            "status": "pending", "price_at_signal": r.get("price")}


def _legs(rec, entry, shift=0.0):
    t1, t2, t3 = rec["tp1"] + shift, (rec["tp2"] + shift) if rec.get("tp2") else None, (rec["tp3"] + shift) if rec.get("tp3") else None
    if rec["exits"] == "kdrx" and t2 and t3:
        return [(0.5, t1), (0.3, t2), (0.2, t3)]
    if rec["exits"] == "two" and t2:
        return [(0.5, t1), (0.5, t2)]
    return [(1.0, t1)]


def evaluate(rec, candles):
    """candles: closed candles of rec['tf'], ascending. Returns an updated copy of rec."""
    rec = dict(rec)
    after = [c for c in candles if c["open_time"] > rec["signal_time"]]   # candles opened after the signal candle closed
    if not after:
        return rec
    if rec["kind"] == "market":
        entry = after[0]["open"]; shift = entry - rec["entry"]; stop = rec["stop"] + shift; start = 0
    else:
        entry, shift, stop, start = rec["entry"], 0.0, rec["stop"], None
        first = rec["tp1"]
        for k, c in enumerate(after[:rec["valid"]]):
            if c["low"] <= entry:
                start = k; break
            if c["high"] >= first:
                rec.update(status="cancelled", reason="target reached before fill", closed_at=c["close_time"]); return rec
        if start is None:
            if len(after) >= rec["valid"]:
                rec.update(status="cancelled", reason="limit not filled", closed_at=after[rec["valid"] - 1]["close_time"])
            return rec
    legs = _legs(rec, entry, shift)
    got, left, stage, sl = 0.0, 1.0, 0, stop
    for k in range(start, len(after)):
        c = after[k]
        if k - start >= rec["time_stop"]:
            got += left * (c["open"] / entry - 1); left = 0; reason = "time stop"; end = c; break
        if c["low"] <= sl:
            got += left * (sl / entry - 1); left = 0; reason = "stop" if stage == 0 else f"TP{stage} then entry"; end = c; break
        while stage < len(legs) and c["high"] >= legs[stage][1]:
            w, lv = legs[stage]; got += w * (lv / entry - 1); left -= w; stage += 1
            if stage == 1 and len(legs) > 1:
                sl = entry
        if left <= 1e-9:
            reason = f"TP{stage}" if len(legs) > 1 else "target"; end = c; break
    risk_pct = (entry - stop) / entry * 100
    rec.update(filled_price=entry, filled_at=after[start]["open_time"], stage=stage)
    if left > 1e-9 and rec.get("status") == "pending":
        rec["status"] = "open"
    if left > 1e-9:
        rec.update(status="open", unrealized_pct=round(((after[-1]["close"] / entry - 1) * left + got) * 100, 3))
        return rec
    ret = got * 100 - 2 * COST_PCT
    rec.update(status="closed", reason=reason, closed_at=end["close_time"], ret_pct=round(ret, 3),
               r_multiple=round(ret / risk_pct, 3) if risk_pct > 0 else None)
    return rec


def _no_overlap(closed):
    """One trade per strategy/timeframe/coin at a time (same rule as the backtest): a trade filled while an
    earlier one on the same coin was still open is left out of the statistics."""
    keep, last_close = [], {}
    for r in sorted((r for r in closed if r.get("status") == "closed"), key=lambda r: r.get("filled_at") or 0):
        k = (r["strategy"], r["tf"], r["symbol"])
        if (r.get("filled_at") or 0) <= last_close.get(k, -1):
            continue
        keep.append(r); last_close[k] = r.get("closed_at") or 0
    return keep


def stats(closed):
    out = {}
    for r in _no_overlap(closed):
        k = f"{r['strategy']}|{r['tf']}"
        out.setdefault(k, []).append(r)
    res = []
    for k, rows in out.items():
        rets = [r["ret_pct"] for r in rows]; rs = [r.get("r_multiple") or 0 for r in rows]
        gain = sum(x for x in rets if x > 0); loss = -sum(x for x in rets if x < 0)
        s, tf = k.split("|")
        res.append({"strategy": s, "tf": tf, "trades": len(rows), "win_rate": round(sum(1 for x in rets if x > 0) / len(rets), 3),
                    "profit_factor": round(gain / loss, 2) if loss > 0 else None, "avg_pct": round(sum(rets) / len(rets), 3),
                    "sum_r": round(sum(rs), 2)})
    return sorted(res, key=lambda x: (x["strategy"], x["tf"]))


def _fmt(v):
    return "—" if v is None else f"{v:.8g}"


def event_message(old, new):
    """Telegram text for a change in a tracked trade (None if nothing to report)."""
    name = new["strategy"].replace("_", " ")
    head = f"TRADE TRACKER • {name}\n{new['symbol']} | {new['tf']}"
    if old.get("status") == "pending" and new.get("status") in ("open", "closed") and new.get("kind") == "limit":
        txt = f"✅ Limit order filled at {_fmt(new.get('filled_price'))}\nStop {_fmt(new['stop'])} • target {_fmt(new['tp1'])}"
        if new.get("status") == "open":
            return f"{head}\n{txt}"
    if new.get("status") == "cancelled" and old.get("status") != "cancelled":
        return f"{head}\n⚪ Cancelled — {new.get('reason', '')}"
    msgs = []
    s_old, s_new = int(old.get("stage") or 0), int(new.get("stage") or 0)
    multi = new.get("exits") in ("kdrx", "two")
    for st in range(s_old + 1, s_new + 1):
        if st == 1 and multi:
            msgs.append(f"🎯 TP1 hit ({_fmt(new['tp1'])}) — sell half, move the stop to entry {_fmt(new.get('filled_price'))}. Trade is now risk-free.")
        elif st == 1:
            msgs.append(f"🎯 Target hit ({_fmt(new['tp1'])})")
        else:
            msgs.append(f"🎯 TP{st} hit ({_fmt(new.get('tp' + str(st)))})")
    if new.get("status") == "closed" and old.get("status") != "closed":
        r = new.get("reason", "")
        icon = "🟢" if (new.get("ret_pct") or 0) > 0 else "🔴"
        msgs.append(f"{icon} Closed: {r} • result {new.get('ret_pct'):+.2f}% ({new.get('r_multiple'):+.2f}R, after fees)")
    if not msgs:
        return None
    return head + "\n" + "\n".join(msgs) + "\n\nPaper tracking — not financial advice."


def update(get_json, set_json, fetch_candles, new_results=(), now=None, max_fetch=40, notify=None,
           context=None, extra_records=()):
    """Add new signals (list of (result, timeframe)) and prepared records, re-check open/pending ones.
    notify(text) is called for trade events of our own strategies (not for KDRX_REAL)."""
    now = now or time.time()
    data = get_json(KEY, {}) or {}
    active = {r["id"]: r for r in data.get("active", []) if str(r.get("symbol", "")).isalnum()}   # drop hidden-coin records
    closed = data.get("closed", [])
    known = {c["id"] for c in closed}
    added = 0
    for r, tf in new_results:
        rec = make_record(r, tf, now)
        busy = rec and any(a["strategy"] == rec["strategy"] and a["tf"] == rec["tf"] and a["symbol"] == rec["symbol"]
                           for a in active.values())
        if rec and not busy and rec["id"] not in active and rec["id"] not in known:
            if context:
                rec["context"] = dict(context)
            active[rec["id"]] = rec; added += 1
    for rec in extra_records:
        if rec["id"] not in active and rec["id"] not in known:
            active[rec["id"]] = rec; added += 1
    checked = 0
    for rid, rec in sorted(active.items(), key=lambda kv: kv[1].get("last_check", 0))[:max_fetch]:
        need = int((now * 1000 - rec["signal_time"]) / TF_MS[rec["tf"]]) + 3
        try:
            candles = fetch_candles(rec["symbol"], rec["tf"], min(1000, max(5, need)))
        except Exception:
            continue
        new = evaluate(rec, candles); new["last_check"] = now; checked += 1
        if notify and rec.get("strategy") != "KDRX_REAL":
            msg = event_message(rec, new)
            if msg:
                try:
                    notify(msg)
                except Exception:
                    pass
        if new["status"] in ("closed", "cancelled"):
            closed.append(new); active.pop(rid, None)
        else:
            active[rid] = new
    closed = closed[-MAX_CLOSED:]
    set_json(KEY, {"active": list(active.values()), "closed": closed, "updated": now})
    return {"added": added, "checked": checked, "active": len(active), "closed": len(closed)}


def weekly_summary(closed, now=None, days=7):
    now = now or time.time()
    since_ms = (now - days * 86400) * 1000
    recent = [r for r in closed if r.get("status") == "closed" and (r.get("closed_at") or 0) >= since_ms]
    st = stats(recent)
    if not st:
        return "TRADE TRACKER • weekly summary\nNo trades closed this week."
    lines = ["TRADE TRACKER • weekly summary (last 7 days, after fees)"]
    for r in st:
        pf = r["profit_factor"] if r["profit_factor"] is not None else "∞"
        lines.append(f"• {r['strategy'].replace('_', ' ')} {r['tf']}: {r['trades']} trades, win {r['win_rate']*100:.0f}%, PF {pf}, {r['sum_r']:+.1f}R")
    lines.append("\nForward-test rules: ≥60 trades, PF ≥ 1.3, every month profitable. Paper only until passed.")
    return "\n".join(lines)


def period_start(closed, period, now_ms):
    """Start (signal time, ms) for a results period: 'all', '7d', '30d', or 'same' = the date from which
    every strategy with 5+ closed trades was being tracked, so all of them are compared on the same dates."""
    if period == "7d":
        return now_ms - 7 * 86400000
    if period == "30d":
        return now_ms - 30 * 86400000
    if period == "same":
        first = {}
        cnt = {}
        for r in closed:
            if r.get("status") != "closed":
                continue
            k = r["strategy"]
            cnt[k] = cnt.get(k, 0) + 1
            first[k] = min(first.get(k, r["signal_time"]), r["signal_time"])
        pair = [first[k] for k in ("KDRX_REAL", "KDRX_CLONE") if cnt.get(k, 0) >= 5]
        if len(pair) == 2:                       # his signals vs our Clone: the comparison that matters
            return max(pair)
        starts = [first[k] for k in first if cnt[k] >= 5]
        return max(starts) if starts else 0
    return 0
