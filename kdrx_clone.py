"""KDRX CLONE — his CURRENT strategy (Nov–Dec 2026 version), rebuilt from his record and confirmed by
the reasoning his own app shows (paper-tracking).

Current rules (98% same BUY/AVOID decisions as KDRX on Nov–Dec 2026 signals, 100% of his AVOIDs):
  trend    : EMA50 > EMA200  or  price > EMA200                         (scan timeframe)
  quality  : all four must hold
     1. price - EMA200 <= 3 x ATR(14)                                    (not stretched)
     2. higher-TF price - higher-TF EMA20 <= 1.3 x higher-TF ATR(14)     (higher TF not stretched)
     3. gain over the last 7 days <= 10%
     4. stop distance from entry <= 6.5%
  stop     : entry - 1.7 x ATR (buy now) / 2.1 x ATR (wait for dip), at least 2.5%
Standalone backtest of these rules (78 coins, Jul 2025 - Dec 2026, real fills + fees): PF 0.79 (1h),
0.84 (4h) -> it LOSES; KDRX's published results depend on entries ~0.7% below the market.

Older notes (Sep–Oct version) below.


How close it is to KDRX (checked on his newest signals, unseen while building):
  BUY / AVOID decision 82% • BUY_NOW / WAIT_DIP 77% • entry rule explains ~72% •
  stop >= 1.7 x ATR (min 2.5%, max 16%) • TP2 ~2R, TP3 ~3R.
Backtest on its own (78 coins, Jul 2025 - Dec 2026, real fills + fees): PF 0.84 (1h) / 0.94 (4h)
-> it LOSES money. Kept only so you can watch it next to KDRX's real signals.

Decision (BUY if any branch is true, else AVOID):
  A. higher-TF CCI(20) > 30.8 and  [ (BB width(20,2) <= 13.7% and higher-TF 20-candle return > 1.5%)
                                     or (BB width > 13.7% and higher-TF ATR(14) <= 10.1% of price) ]
  B. higher-TF CCI(20) <= 30.8 and price > EMA200 - 3% and ATR(7) <= 2.93% of price
Type: BUY_NOW if (higher-TF EMA20 rising > 0.99% over 5 candles and +DI <= 33.9)
              or (higher-TF EMA20 rising <= 0.99% and price above EMA200); else WAIT_DIP.
Levels: entry = live price (BUY_NOW) or nearest swing low below (WAIT_DIP, swings 3 each side);
        stop = entry - 2.1 x ATR(14) kept between 2.5% and 16%; TP1 = nearest swing high if
        0.6R-1.5R away else 1R; TP2 = 2R; TP3 = 3R.
"""
import math

HTF_MAP = {"5m": "15m", "15m": "1h", "1h": "4h", "4h": "1d", "1d": "1w"}


def _ema(vals, n):
    a = 2 / (n + 1); out = []; e = None
    for v in vals:
        e = v if e is None else a * v + (1 - a) * e
        out.append(e)
    return out


def _rma(vals, n):
    a = 1 / n; out = []; e = None
    for v in vals:
        e = v if e is None else a * v + (1 - a) * e
        out.append(e)
    return out


def _tr(c):
    out = [c[0]["high"] - c[0]["low"]]
    for i in range(1, len(c)):
        out.append(max(c[i]["high"] - c[i]["low"], abs(c[i]["high"] - c[i - 1]["close"]), abs(c[i]["low"] - c[i - 1]["close"])))
    return out


def _std(v):
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def htf_state(c):
    if not c or len(c) < 40:
        return None
    cl = [x["close"] for x in c]; i = len(c) - 1
    e20 = _ema(cl, 20)
    tp = [(x["high"] + x["low"] + x["close"]) / 3 for x in c]
    w = tp[-20:]; m = sum(w) / 20; md = sum(abs(x - m) for x in w) / 20
    cci = (tp[-1] - m) / (0.015 * md) if md else 0.0
    atr = _rma(_tr(c), 14)[i]
    return {"cci20": cci, "ret20": (cl[i] / cl[i - 20] - 1) * 100, "atrp14": atr / cl[i] * 100,
            "slope_ema20": (e20[i] / e20[i - 5] - 1) * 100, "ema20_atr": (cl[i] - e20[i]) / atr if atr else 99.0}


def own_state(c, candles_per_week=168):
    cl = [x["close"] for x in c]; i = len(c) - 1
    w = cl[-20:]; mid = sum(w) / 20
    tr = _tr(c)
    up = [0.0] + [max(c[k]["high"] - c[k - 1]["high"], 0) if (c[k]["high"] - c[k - 1]["high"]) > (c[k - 1]["low"] - c[k]["low"]) else 0.0 for k in range(1, len(c))]
    atr14 = _rma(tr, 14)
    pdi = 100 * _rma(up, 14)[i] / atr14[i] if atr14[i] else 0.0
    e50 = _ema(cl, 50)[i]; e200 = _ema(cl, 200)[i]
    return {"bb_width": 4 * _std(w) / mid * 100, "d_ema200": (cl[i] / e200 - 1) * 100,
            "atrp7": _rma(tr, 7)[i] / cl[i] * 100, "atr14": atr14[i], "pdi": pdi, "close": cl[i],
            "ema50": e50, "ema200": e200, "ema200_atr": (cl[i] - e200) / atr14[i] if atr14[i] else 99.0,
            "gain7d": (cl[i] / cl[i - candles_per_week] - 1) * 100 if i >= candles_per_week else None}


def swing_levels(c, k=3):
    h = [x["high"] for x in c]; l = [x["low"] for x in c]; n = len(c); price = c[-1]["close"]
    lows = [l[i] for i in range(k, n - k) if l[i] == min(l[i - k:i + k + 1])]
    highs = [h[i] for i in range(k, n - k) if h[i] == max(h[i - k:i + k + 1])]
    below = [v for v in lows[-60:] if v < price]; above = [v for v in highs[-60:] if v > price]
    return (max(below) if below else None), (min(above) if above else None)


def kdrx_clone(symbol, timeframe, candles, htf_candles=None):
    if not candles or len(candles) < 210:
        return None
    H = htf_state(htf_candles)
    o = own_state(candles, {"5m": 2016, "15m": 672, "1h": 168, "4h": 42, "1d": 7}.get(timeframe, 168))
    if H is None:
        return {"symbol": symbol, "timeframe": timeframe, "setup_type": "KDRX_CLONE", "status": "NO DATA", "signal": False,
                "score": 0, "match_count": 0, "conditions": [], "reasons": ["Higher-timeframe data unavailable"],
                "status_text": "Higher-timeframe data unavailable", "price": o["close"], "entry_reference": o["close"],
                "signal_time": candles[-1].get("close_time"), "trade_plan": None, "indicators": {}}
    now = (H["slope_ema20"] > 0.99 and o["pdi"] <= 33.94) or (H["slope_ema20"] <= 0.99 and o["d_ema200"] > -0.06)
    k = 1.7 if now else 2.1
    stop_est = min(o["close"] - k * o["atr14"], o["close"] * 0.975)
    stop_pct_est = (o["close"] - stop_est) / o["close"] * 100
    trend = o["ema50"] > o["ema200"] or o["close"] > o["ema200"]
    q1 = o["ema200_atr"] <= 3
    q2 = H["ema20_atr"] <= 1.3
    q3 = o["gain7d"] is not None and o["gain7d"] <= 10
    q4 = stop_pct_est <= 6.5
    a, b = trend, (q1 and q2 and q3 and q4)
    buy = a and b
    sl, sh = swing_levels(candles)
    plan = None
    if buy and (now or sl):
        entry = o["close"] if now else sl
        stop = min(max(entry - k * o["atr14"], entry * 0.84), entry * 0.975); R = entry - stop
        tp1 = sh if (sh and 0.6 * R <= sh - entry <= 1.5 * R) else entry + R
        plan = {"entry_type": "BUY NOW" if now else "WAIT DIP (limit at swing low)", "entry": entry, "stop": stop,
                "stop_pct": round(R / entry * 100, 2), "tp1": tp1, "tp2": entry + 2 * R, "tp3": entry + 3 * R,
                "exits": "kdrx", "limit_valid_candles": 12, "time_stop_candles": {"1h": 96, "4h": 42}.get(timeframe, 48),
                "risk_pct_of_account": 1.0, "position_pct_of_account": round(1.0 / (R / entry * 100) * 100, 2),
                "management": "50% at TP1 then stop to entry, 30% at TP2, 20% at TP3."}
    sig = buy and plan is not None
    status = ("BUY_NOW" if now else "WAIT_DIP") if sig else "AVOID"
    conds = [
        {"name": "trend", "passed": trend, "state": "PASS" if trend else "MISS", "text": "Trend: EMA50 > EMA200 or price > EMA200", "detail": f"EMA50 {o['ema50']:.8g} • EMA200 {o['ema200']:.8g} • price {o['close']:.8g}"},
        {"name": "q1_ema200", "passed": q1, "state": "PASS" if q1 else "MISS", "text": "Distance from EMA200 ≤ 3 ATR", "detail": f"{o['ema200_atr']:.2f} ATR"},
        {"name": "q2_htf_ema20", "passed": q2, "state": "PASS" if q2 else "MISS", "text": "Higher timeframe vs its EMA20 ≤ 1.3 ATR", "detail": f"{H['ema20_atr']:.2f} ATR"},
        {"name": "q3_gain7d", "passed": q3, "state": "PASS" if q3 else "MISS", "text": "Gain over the last 7 days ≤ 10%", "detail": f"{o['gain7d']:.2f}%" if o['gain7d'] is not None else "n/a"},
        {"name": "q4_stop", "passed": q4, "state": "PASS" if q4 else "MISS", "text": "Stop distance from entry ≤ 6.5%", "detail": f"{stop_pct_est:.2f}%"},
        {"name": "buy_now", "passed": now, "state": "PASS" if now else "MISS", "text": "Strong trend → buy now (else wait for dip)", "detail": f"HTF EMA20 slope {H['slope_ema20']:+.2f}% • +DI {o['pdi']:.0f}"},
    ]
    return {"symbol": symbol, "timeframe": timeframe, "setup_type": "KDRX_CLONE", "direction": "LONG", "status": status,
            "signal": sig, "score": 20 * sum([trend, q1, q2, q3, q4]), "match_count": sum([trend, q1, q2, q3, q4]),
            "conditions": conds, "reasons": [f"{c['text']}: {c['state']}" for c in conds],
            "status_text": f"{status} • KDRX current rules (≈98% match to his Nov–Dec decisions)" + (f" • entry {plan['entry']:.8g} • SL {plan['stop']:.8g}" if plan else ""),
            "price": o["close"], "entry_reference": plan["entry"] if plan else o["close"],
            "signal_time": candles[-1].get("close_time"), "trade_plan": plan,
            "indicators": {**{"htf_" + k: round(v, 3) for k, v in H.items()}, **{k: round(v, 6) for k, v in o.items()}}}
