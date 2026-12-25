"""KDRX V3 — ICT Sweep + Structure Shift + FVG (separate strategy, paper-tracking).

Built from the KDRX reverse-engineering project (Dec 2026). KDRX's edge depended on
entry prices below the market; V3 uses the classic ICT entry model so the entry is a
limit order in a discount instead of a market buy. No time / killzone rules.

Setup on the scan timeframe (best tested: 4h), closed candles only:
  1. Liquidity sweep : a candle wicks below a recent confirmed swing low (3 candles each
                       side) and closes back above it (sell-side liquidity taken).
  2. Structure shift : within 12 candles, a green candle closes above the swing high that
                       stood before the sweep (MSS).
  3. Fair value gap  : the up-move left a bullish FVG (low[i] > high[i-2]) of at least
                       0.2 x ATR(14).
Signal = the structure shift happened on the LAST closed candle (fresh setup).

Trade plan:
  entry : LIMIT at the FVG midpoint (consequent encroachment), valid 12 candles;
          cancel if price reaches the target or the stop first
  stop  : sweep low - 0.1 x ATR(14)   (setup skipped if the stop is < 0.4% or > 8%)
  target: nearest confirmed swing high above (buy-side liquidity); 2R if none above 1R
  time  : close after 42 candles

Backtest (78 coins, 4h, fees 0.1% + slippage 0.05% per side):
  Jul 2025 - Jun 2026: 120 trades, PF 1.49 (but 2 of 4 quarters losing)
  Jul 2026 - Dec 2026 (untouched test): 37 trades, PF 1.08  -> NOT PROVEN.
Use for paper tracking only until the forward test passes.
"""
SWING_K = 3
SWEEP_LOOKBACK = 40
MSS_WITHIN = 12
MIN_FVG_ATR = 0.2
STOP_BUFFER_ATR = 0.1
MIN_STOP_PCT, MAX_STOP_PCT = 0.4, 8.0
LIMIT_VALID_CANDLES = 12
TIME_STOP_CANDLES = 42


def _atr(candles, period=14):
    n = len(candles); out = [None] * n
    if n <= period:
        return out
    tr = [0.0] * n
    for i in range(1, n):
        c, p = candles[i], candles[i - 1]
        tr[i] = max(c["high"] - c["low"], abs(c["high"] - p["close"]), abs(c["low"] - p["close"]))
    a = sum(tr[1:period + 1]) / period
    out[period] = a
    for i in range(period + 1, n):
        a = (a * (period - 1) + tr[i]) / period
        out[i] = a
    return out


def find_setups(candles, k=SWING_K):
    """Yield every sweep -> MSS -> FVG setup (same logic as the backtest). No look-ahead."""
    n = len(candles)
    h = [c["high"] for c in candles]; l = [c["low"] for c in candles]
    o = [c["open"] for c in candles]; cl = [c["close"] for c in candles]
    atr = _atr(candles)
    isl = [False] * n; ish = [False] * n
    for i in range(k, n - k):
        if l[i] == min(l[i - k:i + k + 1]): isl[i] = True
        if h[i] == max(h[i - k:i + k + 1]): ish[i] = True
    lows, highs, out, sweep = [], [], [], None
    for i in range(n):
        j = i - k
        if j >= k:
            if isl[j]: lows.append(j)
            if ish[j]: highs.append(j)
        if atr[i] is None or i < 60:
            continue
        recent = [q for q in lows if i - SWEEP_LOOKBACK <= q < i]
        if recent:
            L = min(l[q] for q in recent[-3:])
            if l[i] < L and cl[i] > L:
                if sweep is None or i - sweep["i"] > MSS_WITHIN or l[i] < sweep["low"]:
                    hs = [q for q in highs if q < i]
                    if hs:
                        low = min(l[i], sweep["low"]) if sweep and i - sweep["i"] <= MSS_WITHIN else l[i]
                        sweep = {"i": i, "low": low, "H": h[hs[-1]]}
        if sweep and 0 < i - sweep["i"] <= MSS_WITHIN and cl[i] > sweep["H"] and cl[i] > o[i]:
            fvg = None
            for q in range(i, sweep["i"] + 1, -1):
                if q - 2 >= 0 and l[q] > h[q - 2] and (l[q] - h[q - 2]) >= MIN_FVG_ATR * atr[i]:
                    fvg = (h[q - 2], l[q]); break
            if fvg:
                bsl = [h[q] for q in highs if h[q] > cl[i]]
                out.append({"i": i, "sweep_low": sweep["low"], "fvg_bot": fvg[0], "fvg_top": fvg[1],
                            "mss_level": sweep["H"], "bsl": min(bsl) if bsl else None, "atr": atr[i]})
            sweep = None
        elif sweep and i - sweep["i"] > MSS_WITHIN:
            sweep = None
    return out


def build_plan(s):
    entry = (s["fvg_bot"] + s["fvg_top"]) / 2
    stop = s["sweep_low"] - STOP_BUFFER_ATR * s["atr"]
    risk = entry - stop
    if risk <= 0:
        return None
    stop_pct = risk / entry * 100
    if not (MIN_STOP_PCT <= stop_pct <= MAX_STOP_PCT):
        return None
    bsl = s.get("bsl")
    target = bsl if (bsl and bsl > entry + risk) else entry + 2 * risk
    return {"entry_type": "LIMIT (FVG midpoint)", "entry": round(entry, 10), "stop": round(stop, 10),
            "stop_pct": round(stop_pct, 2), "tp1": round(target, 10), "tp2": None, "tp3": None,
            "target_source": "buy-side liquidity (swing high)" if target == bsl else "2R (no swing high above 1R)",
            "rr": round((target - entry) / risk, 2), "limit_valid_candles": LIMIT_VALID_CANDLES,
            "time_stop_candles": TIME_STOP_CANDLES, "exits": "single", "risk_pct_of_account": 1.0,
            "position_pct_of_account": round(1.0 / stop_pct * 100, 2),
            "management": "Limit order at the FVG midpoint. Cancel if not filled in 12 candles or if price hits the target first. One exit at the target, stop or time stop."}


def _fmt(v):
    return "n/a" if v is None else f"{v:.8g}"


def kdrx_v3(symbol, timeframe, candles):
    if not candles or len(candles) < 80:
        return None
    setups = find_setups(candles)
    last = len(candles) - 1
    fresh = [s for s in setups if s["i"] == last]
    recent = [s for s in setups if last - s["i"] <= LIMIT_VALID_CANDLES]
    s = fresh[-1] if fresh else (recent[-1] if recent else None)
    plan = build_plan(s) if s else None
    signal = bool(fresh) and plan is not None
    price = candles[last]["close"]
    if signal:
        status, text = "V3 SETUP", f"Sweep {_fmt(s['sweep_low'])} → MSS above {_fmt(s['mss_level'])} → FVG {_fmt(s['fvg_bot'])}–{_fmt(s['fvg_top'])} • limit {_fmt(plan['entry'])} • SL {_fmt(plan['stop'])} • TP {_fmt(plan['tp1'])} ({plan['rr']}R)"
    elif s and plan:
        status, text = "V3 RECENT", f"Setup {last - s['i']} candles ago • limit {_fmt(plan['entry'])} still valid"
    else:
        status, text = "NO SETUP", "No sweep → structure shift → FVG on the last closed candles"
    conds = []
    if s:
        conds = [
            {"name": "liquidity_sweep", "passed": True, "state": "PASS", "text": "Swept a recent swing low and closed back above", "detail": f"Sweep low {_fmt(s['sweep_low'])}"},
            {"name": "structure_shift", "passed": True, "state": "PASS", "text": "Closed above the swing high before the sweep (MSS)", "detail": f"Level {_fmt(s['mss_level'])}"},
            {"name": "fair_value_gap", "passed": True, "state": "PASS", "text": "Bullish FVG ≥ 0.2 ATR in the move", "detail": f"{_fmt(s['fvg_bot'])} – {_fmt(s['fvg_top'])}"},
            {"name": "fresh", "passed": bool(fresh), "state": "PASS" if fresh else "MISS", "text": "Structure shift on the last closed candle", "detail": "fresh" if fresh else f"{last - s['i']} candles ago"},
            {"name": "risk_ok", "passed": plan is not None, "state": "PASS" if plan else "MISS", "text": "Stop between 0.4% and 8%", "detail": f"{plan['stop_pct']}%" if plan else "outside range"},
        ]
    matched = sum(1 for c in conds if c["passed"])
    return {"symbol": symbol, "timeframe": timeframe, "setup_type": "KDRX_V3", "direction": "LONG",
            "status": status, "signal": signal, "score": matched * 20, "match_count": matched,
            "conditions": conds, "reasons": [f"{c['text']}: {c['state']}" for c in conds], "status_text": text,
            "price": price, "entry_reference": plan["entry"] if plan else price,
            "signal_time": candles[last].get("close_time", candles[last].get("open_time")), "trade_plan": plan if s else None,
            "indicators": {"sweep_low": s["sweep_low"] if s else None, "mss_level": s["mss_level"] if s else None,
                           "fvg_bot": s["fvg_bot"] if s else None, "fvg_top": s["fvg_top"] if s else None,
                           "bsl": s["bsl"] if s else None, "atr": s["atr"] if s else None}}
