"""KDRX V2 — Trend Pullback (higher-timeframe filter + volatility filter + trade plan).

Separate strategy. KDRX V1 and every other strategy are untouched.

Rules were reverse-engineered from the KDRX track record (5,119 crypto signals,
Sep–Dec 2026) and then filtered for profitability:

  Higher timeframe (HTF): 5m->15m, 15m->1h, 1h->4h, 4h->1d, 1d->1w
  1. HTF close is above HTF EMA50
  2. HTF EMA50 is rising (EMA50 now > EMA50 five closed candles ago)
  3. HTF close is no more than 5% above HTF EMA50 (not stretched)
  4. HTF ADX(14) <= 30 (trend not exhausted)
  5. 1.7 x ATR(14) <= 4% of price on the scan timeframe (calm coin)

All five on closed candles = signal. Each condition is worth 20 points.

Trade plan (always calculated so partial matches can be reviewed):
  entry  : HTF distance > 3% -> BUY NOW at last close
           HTF distance 0–3% -> LIMIT at close - 0.5 x ATR (wait for the dip)
  stop   : entry - 1.7 x ATR, never less than 2.5% below entry
  R      : entry - stop
  TP1    : 20-candle resistance if it is above entry and below TP2, else entry + 1R
  TP2/3  : entry + 2R / entry + 3R
  time   : close the trade if nothing is hit within the time stop
  size   : risk KDRX_V2_RISK_PCT % of the account (default 1%)

Backtest on KDRX signals (his trades filtered by these rules): 311 trades,
65% win rate, profit factor 1.79 (older 1.85 / newer 1.72). Tested on
15m / 1h / 4h only. Scanner only: never places orders.
"""
import os

from indicators_engine import (
    compute_ema_series, compute_atr_series, compute_adx_series,
    compute_support_resistance,
)

HTF_MAP = {"5m": "15m", "15m": "1h", "1h": "4h", "4h": "1d", "1d": "1w"}
TIME_STOP_HOURS = {"5m": 16, "15m": 48, "1h": 96, "4h": 168, "1d": 504}
TESTED_TIMEFRAMES = {"15m", "1h", "4h"}

ATR_STOP_MULT = 1.7
MIN_STOP_PCT = 2.5
MAX_CALM_STOP_PCT = 4.0
MAX_HTF_STRETCH_PCT = 5.0
MAX_HTF_ADX = 30.0
STRONG_TREND_PCT = 3.0
DIP_ATR_MULT = 0.5
EMA_SLOPE_LOOKBACK = 5
RISK_PCT = float(os.environ.get("KDRX_V2_RISK_PCT", "1"))


def _r(v, n=8):
    return None if v is None else round(float(v), n)


def _fmt(v):
    return "n/a" if v is None else f"{v:.8g}"


def higher_timeframe(timeframe):
    return HTF_MAP.get(timeframe)


def _htf_state(htf_candles):
    """EMA50, its slope, distance and ADX on the higher timeframe (closed candles)."""
    if not htf_candles or len(htf_candles) < 60:
        return None
    closes = [c["close"] for c in htf_candles]
    e50 = compute_ema_series(closes, 50)
    adx = compute_adx_series(htf_candles, 14)
    i = len(htf_candles) - 1
    j = i - EMA_SLOPE_LOOKBACK
    if e50[i] is None or j < 0 or e50[j] is None:
        return None
    price = closes[i]
    return {
        "close": price,
        "ema50": e50[i],
        "ema50_prev": e50[j],
        "dist_pct": (price - e50[i]) / e50[i] * 100 if e50[i] else None,
        "adx": adx[i],
        "close_time": htf_candles[i].get("close_time", htf_candles[i].get("open_time")),
    }


def build_trade_plan(timeframe, price, atr, resistance, htf_dist_pct):
    if not price or not atr:
        return None
    strong = htf_dist_pct is not None and htf_dist_pct > STRONG_TREND_PCT
    entry = price if strong else price - DIP_ATR_MULT * atr
    stop = min(entry - ATR_STOP_MULT * atr, entry * (1 - MIN_STOP_PCT / 100))
    risk = entry - stop
    if risk <= 0:
        return None
    tp2, tp3 = entry + 2 * risk, entry + 3 * risk
    if resistance and entry < resistance < tp2:
        tp1, tp1_source = resistance, "20-candle resistance"
    else:
        tp1, tp1_source = entry + risk, "1R (no resistance between entry and TP2)"
    stop_pct = risk / entry * 100
    return {
        "entry_type": "BUY NOW" if strong else "LIMIT (wait for dip)",
        "entry": _r(entry), "stop": _r(stop),
        "tp1": _r(tp1), "tp1_source": tp1_source, "tp2": _r(tp2), "tp3": _r(tp3),
        "risk_per_unit": _r(risk), "stop_pct": _r(stop_pct, 2),
        "tp1_r": _r((tp1 - entry) / risk, 2),
        "risk_pct_of_account": RISK_PCT,
        "position_pct_of_account": _r(RISK_PCT / stop_pct * 100, 2),
        "time_stop_hours": TIME_STOP_HOURS.get(timeframe),
        "management": "Sell 50% at TP1 and move stop to entry; 30% at TP2; 20% at TP3.",
        "tested_timeframe": timeframe in TESTED_TIMEFRAMES,
    }


def kdrx_v2(symbol, timeframe, candles, htf_candles=None):
    if not candles or len(candles) < 60:
        return None
    i = len(candles) - 1
    price = float(candles[i]["close"])
    atr = compute_atr_series(candles, 14)[i]
    _, resistance = compute_support_resistance(candles, 20)
    htf_tf = higher_timeframe(timeframe)
    h = _htf_state(htf_candles)

    calm_pct = None if not atr or not price else ATR_STOP_MULT * atr / price * 100
    c1 = None if h is None else h["close"] > h["ema50"]
    c2 = None if h is None else h["ema50"] > h["ema50_prev"]
    c3 = None if h is None or h["dist_pct"] is None else h["dist_pct"] <= MAX_HTF_STRETCH_PCT
    c4 = None if h is None or h["adx"] is None else h["adx"] <= MAX_HTF_ADX
    c5 = None if calm_pct is None else calm_pct <= MAX_CALM_STOP_PCT

    htf_missing = f"{htf_tf} data unavailable"
    specs = [
        ("htf_above_ema50", c1, f"{htf_tf} price is above {htf_tf} EMA50",
         f"Close {_fmt(h['close'])} vs EMA50 {_fmt(h['ema50'])}" if h else htf_missing),
        ("htf_ema50_rising", c2, f"{htf_tf} EMA50 is rising",
         f"EMA50 {_fmt(h['ema50'])} vs {EMA_SLOPE_LOOKBACK} candles ago {_fmt(h['ema50_prev'])}" if h else htf_missing),
        ("htf_not_stretched", c3, f"{htf_tf} price is at most {MAX_HTF_STRETCH_PCT:g}% above EMA50",
         f"Distance {h['dist_pct']:.2f}%" if h and h["dist_pct"] is not None else htf_missing),
        ("htf_adx_max_30", c4, f"{htf_tf} ADX(14) is {MAX_HTF_ADX:g} or less",
         f"ADX {h['adx']:.1f}" if h and h["adx"] is not None else htf_missing),
        ("calm_volatility", c5, f"1.7 x ATR(14) is at most {MAX_CALM_STOP_PCT:g}% of price",
         f"1.7 x ATR = {calm_pct:.2f}% of price" if calm_pct is not None else "ATR unavailable"),
    ]
    conditions, matched, available = [], 0, 0
    for name, passed, label, detail in specs:
        if passed is not None:
            available += 1
            matched += int(bool(passed))
        state = "UNAVAILABLE" if passed is None else ("PASS" if passed else "MISS")
        conditions.append({"name": name, "passed": passed, "state": state, "text": label, "detail": detail})

    complete = available == 5
    signal = complete and matched == 5
    plan = build_trade_plan(timeframe, price, atr, resistance, h["dist_pct"] if h else None)
    note = "" if timeframe in TESTED_TIMEFRAMES else " • timeframe not backtested"
    status_text = f"{matched}/5 conditions match" + ("" if complete else f"; {5 - available} unavailable") + note
    if signal and plan:
        status_text += f" • {plan['entry_type']} {_fmt(plan['entry'])} • SL {_fmt(plan['stop'])} • TP1 {_fmt(plan['tp1'])}"

    return {
        "symbol": symbol, "timeframe": timeframe, "setup_type": "KDRX_V2", "direction": "LONG",
        "status": "MATCH 5/5" if signal else f"MATCH {matched}/5", "signal": bool(signal),
        "score": matched * 20, "match_count": matched, "available_conditions": available,
        "complete_evaluation": complete, "conditions": conditions,
        "reasons": [f"{c['text']}: {c['state']}" for c in conditions],
        "status_text": status_text,
        "price": _r(price),
        "entry_reference": plan["entry"] if plan else _r(price),
        "signal_time": candles[i].get("close_time", candles[i].get("open_time")),
        "higher_timeframe": htf_tf,
        "trade_plan": plan,
        "indicators": {
            "atr": _r(atr), "atr_stop_pct": _r(calm_pct, 2), "resistance": _r(resistance),
            "htf_close": _r(h["close"]) if h else None,
            "htf_ema50": _r(h["ema50"]) if h else None,
            "htf_ema50_prev": _r(h["ema50_prev"]) if h else None,
            "htf_dist_pct": _r(h["dist_pct"], 2) if h else None,
            "htf_adx": _r(h["adx"], 2) if h else None,
        },
    }
