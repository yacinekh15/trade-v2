"""Signal history: every new signal from the server auto scan (all strategies), your decision
(enter / skip) and what the price did afterwards.

For every signal:
  price change after 1h, 4h and 24h, best rise and worst dip within 24h (from the signal price)
  if you entered it: the paper trade's result in $ (linked to the paper account)
  if it had a trade plan: the tracker's honest result (fees included) is shown in Results
Does not change any strategy.
"""
import hashlib
import time

KEY = "signals:log:v1"
MAX_KEEP = 800
HORIZONS = (1, 4, 24)          # hours


def short_id(strategy, tf, symbol, signal_time):
    return hashlib.sha1(f"{strategy}|{tf}|{symbol}|{signal_time}".encode()).hexdigest()[:10]


def make(r, tf, now):
    p = r.get("trade_plan") or {}
    sid = short_id(r["setup_type"], tf, r["symbol"], r.get("signal_time"))
    return {"id": sid, "t": now, "signal_time": r.get("signal_time"), "strategy": r["setup_type"], "tf": tf,
            "symbol": r["symbol"], "status": r.get("status"), "score": r.get("score"),
            "price": float(r.get("price") or r.get("entry_reference") or 0),
            "plan": {k: p.get(k) for k in ("entry_type", "entry", "stop", "tp1", "tp2", "tp3", "stop_pct")} if p.get("stop") else None,
            "why": (r.get("status_text") or "; ".join(r.get("reasons", [])[:3]))[:300],
            "decision": "waiting", "position_id": None, "result": {}}


def add(log, items):
    known = {x["id"] for x in log}
    new = [x for x in items if x["id"] not in known]
    log[:0] = new
    del log[MAX_KEEP:]
    return new


def update_results(log, fetch_1h, now, max_fetch=30, parallel=None):
    """Fill price results (+1h/+4h/+24h, best/worst 24h) for signals of the last 40 days that have none yet.
    parallel(symbols, fn) -> {symbol: candles} lets the caller download several coins at once."""
    todo = [x for x in log if x["price"] > 0 and now - x["t"] < 40 * 86400
            and (not x["result"].get("done") or "hours_seen" not in x["result"])]
    by_sym = {}
    for x in todo:
        by_sym.setdefault(x["symbol"], []).append(x)
    syms = list(by_sym)[:max_fetch]
    def need(sym):
        return min(1000, max(5, int((now - min(x["t"] for x in by_sym[sym])) / 3600) + 3))
    if parallel:
        got = parallel(syms, lambda sym: fetch_1h(sym, need(sym)))
    else:
        got = {}
        for sym in syms:
            try:
                got[sym] = fetch_1h(sym, need(sym))
            except Exception:
                pass
    for sym in syms:
        candles = got.get(sym)
        if not candles:
            continue
        for x in by_sym[sym]:
            after = [c for c in candles if c["open_time"] >= x["t"] * 1000]
            if not after:
                continue
            res = x["result"]; p0 = x["price"]
            for h in HORIZONS:
                if len(after) >= h:
                    res[f"chg_{h}h"] = round((after[h - 1]["close"] / p0 - 1) * 100, 2)
            w = after[:24]
            res["best_24h"] = round((max(c["high"] for c in w) / p0 - 1) * 100, 2)
            res["worst_24h"] = round((min(c["low"] for c in w) / p0 - 1) * 100, 2)
            res["hours_seen"] = len(w)
            if len(after) >= 24:
                res["done"] = True
    # signals older than the window without data are closed as they are
    for x in log:
        if not x["result"].get("done") and now - x["t"] > 40 * 86400:
            x["result"]["done"] = True


def stats(log):
    out = {}
    for x in log:
        r = x["result"]
        if "chg_24h" not in r:
            continue
        k = (x["strategy"], x["tf"])
        out.setdefault(k, []).append(r["chg_24h"])
    res = []
    for (s, tf), v in out.items():
        v.sort()
        res.append({"strategy": s, "tf": tf, "signals": len(v), "up_after_24h": round(sum(1 for a in v if a > 0) / len(v), 3),
                    "avg_24h": round(sum(v) / len(v), 2), "median_24h": v[len(v) // 2]})
    return sorted(res, key=lambda r: (r["strategy"], r["tf"]))
