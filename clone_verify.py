"""Check one of KDRX's own posts (pasted from Telegram) against our KDRX Clone, on the candles that existed
when he posted. Builds a running match score. Read-only for the strategies: nothing here changes their logic."""
import statistics

from kdrx_clone import kdrx_clone, HTF_MAP

KEY = "clone:verify:v1"
MAX_KEEP = 400
EARLIER = 6          # our scanner alerts at the first matching candle, often before he posts


def _clone_at(symbol, tf, at_ms, fetch):
    c = fetch(symbol, tf, 620, at_ms)
    h = fetch(symbol, HTF_MAP[tf], 320, at_ms)
    c = [x for x in c if x["close_time"] < at_ms]
    h = [x for x in h if x["close_time"] < at_ms]
    if len(c) < 260:
        raise ValueError(f"not enough {tf} candles before that time")
    now = kdrx_clone(symbol, tf, c, h) or {}
    earlier = False
    for k in range(1, EARLIER + 1):
        cc = c[:-k]
        hh = [x for x in h if x["close_time"] <= cc[-1]["close_time"]]
        if (kdrx_clone(symbol, tf, cc, hh) or {}).get("signal"):
            earlier = True
            break
    plan = now.get("trade_plan") or {}
    return {"status": now.get("status"), "agree": bool(now.get("signal")), "agree_recent": bool(now.get("signal")) or earlier,
            "failed": [x["text"] for x in now.get("conditions", []) if x.get("state") == "FAIL"],
            "stop_pct": round((plan["entry"] - plan["stop"]) / plan["entry"] * 100, 2) if plan.get("entry") and plan.get("stop") else None,
            "candle_close": c[-1]["close_time"]}


def verify(parsed, at_ms, fetch):
    """parsed = paper.parse_signal(text); at_ms = when he posted (ms); fetch(symbol, tf, n, end_ms) -> candles."""
    entry, stop, targets = parsed["entry"], parsed["stop"], sorted(parsed["targets"])
    risk = entry - stop
    if risk <= 0:
        raise ValueError("stop must be below entry")
    res = {"symbol": parsed["symbol"], "posted_at": int(at_ms), "his_entry": entry, "his_stop": stop, "his_targets": targets,
           "his_stop_pct": round(risk / entry * 100, 2),
           "his_R": [round((t - entry) / risk, 2) for t in targets]}
    for tf in ("1h", "4h"):
        try:
            res[tf] = _clone_at(parsed["symbol"], tf, int(at_ms), fetch)
        except Exception as e:
            res[tf] = {"error": str(e)[:120]}
    one = res["1h"]
    res["match"] = bool(one.get("agree_recent") or res["4h"].get("agree_recent"))
    res["id"] = f"{res['symbol']}|{int(at_ms) // 60000}"
    return res


def add(log, res):
    log[:] = [x for x in log if x.get("id") != res["id"]]
    log.insert(0, res)
    del log[MAX_KEEP:]
    return log


def stats(log):
    ok = [x for x in log if "agree" in x.get("1h", {}) or "agree" in x.get("4h", {})]
    if not ok:
        return {"checked": 0}
    med = lambda v: round(statistics.median(v), 2) if v else None
    ours = [x["1h"]["stop_pct"] for x in ok if x["1h"].get("stop_pct")]
    return {"checked": len(ok),
            "match_pct": round(100 * sum(x["match"] for x in ok) / len(ok), 1),
            "same_candle_1h_pct": round(100 * sum(bool(x["1h"].get("agree")) for x in ok) / len(ok), 1),
            "his_stop_pct_median": med([x["his_stop_pct"] for x in ok]),
            "our_stop_pct_median": med(ours),
            "his_tp2_R_median": med([x["his_R"][1] for x in ok if len(x["his_R"]) > 1]),
            "his_tp3_R_median": med([x["his_R"][2] for x in ok if len(x["his_R"]) > 2])}
