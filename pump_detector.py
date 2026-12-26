"""PUMP_EARLY — Early pump detector (separate strategy, any timeframe).

Goal: catch a pump near its START (volume explodes and price breaks out),
not after the coin is already up a lot. Closed candles only.

Five conditions, 20 points each. 5/5 = EARLY PUMP signal, 4/5 = watch.
  1. Volume spike     : last candle volume >= 3 x average of the previous 20 candles
  2. Breakout         : last close > highest high of the previous 20 candles
  3. Strong candle    : green, body >= 50% of the range, close in the top 30% of the range
  4. Buyers in control: taker-buy volume >= 55% of the candle volume
                        (if Binance gives no taker data, this condition is unavailable)
  5. Still early      : close <= 8% above EMA20 and the 10 candles BEFORE this one
                        rose no more than 6% (the pump starts now, not after a run-up).
                        RSI is shown for information only: a real pump start from a
                        flat base pushes RSI above 80 in a single candle.

Reference plan (NOT backtested — watch / paper-trade first):
  entry  : last close
  stop   : the lower of the breakout candle's low and entry - 1 x ATR(14),
           at least 1.5% and at most 8% below entry
  TP1/TP2: entry + 1.5R / entry + 3R
Scanner only — never places orders. Pumps reverse fast; low-volume coins are risky.

Data check (78 coins, 1h, Jul 2025 - Dec 2026, 2,900 EARLY PUMP signals): 24h later the median
price was -0.8% and only 41% closed higher (median best +2.9%, median worst -3.2%). On average pumps
FADE, so treat signals as alerts / paper trades, not as buy orders.
"""
from indicators_engine import compute_ema_series, compute_rsi_series, compute_atr_series

VOL_LOOKBACK = 20
VOL_SPIKE_X = 3.0
BREAKOUT_LOOKBACK = 20
MIN_BODY = 0.5
CLOSE_TOP = 0.7            # close in the top 30% of the candle range
MIN_TAKER_BUY = 0.55
MAX_ABOVE_EMA20_PCT = 8.0
RUNUP_LOOKBACK = 10
MAX_RUNUP_PCT = 6.0
STOP_ATR = 1.0
MIN_STOP_PCT, MAX_STOP_PCT = 1.5, 8.0


def _r(v, n=8):
    return None if v is None else round(float(v), n)


def _fmt(v):
    return "n/a" if v is None else f"{v:.8g}"


def build_pump_plan(price, candle_low, atr):
    if not price or not atr:
        return None
    stop = min(candle_low, price - STOP_ATR * atr)
    stop = min(stop, price * (1 - MIN_STOP_PCT / 100))      # not too tight
    stop = max(stop, price * (1 - MAX_STOP_PCT / 100))      # not too wide
    risk = price - stop
    if risk <= 0:
        return None
    return {"entry_type": "BUY NOW (pump start)", "entry": _r(price), "stop": _r(stop),
            "stop_pct": _r(risk / price * 100, 2), "tp1": _r(price + 1.5 * risk), "tp2": _r(price + 3 * risk),
            "note": "Not backtested. Pumps reverse fast: take profit early, never chase a candle that is already far above."}


def pump_early(symbol, timeframe, candles):
    need = max(VOL_LOOKBACK, BREAKOUT_LOOKBACK) + 2
    if not candles or len(candles) < max(need, 40):
        return None
    i = len(candles) - 1
    c = candles[i]
    o, h, l, cl, v = c["open"], c["high"], c["low"], c["close"], c["volume"]
    prev = candles[i - VOL_LOOKBACK:i]
    avg_vol = sum(x["volume"] for x in prev) / len(prev) if prev else 0
    vol_x = v / avg_vol if avg_vol else None
    prior_high = max(x["high"] for x in candles[i - BREAKOUT_LOOKBACK:i])
    rng = h - l
    body = (cl - o) / rng if rng > 0 else 0
    close_pos = (cl - l) / rng if rng > 0 else 0
    tb = c.get("taker_buy_base")
    taker = (tb / v) if (tb is not None and v) else None
    closes = [x["close"] for x in candles]
    ema20 = compute_ema_series(closes, 20)[i]
    rsi = compute_rsi_series(closes, 14)[i]
    atr = compute_atr_series(candles, 14)[i]
    above_ema = (cl / ema20 - 1) * 100 if ema20 else None
    base = candles[i - 1 - RUNUP_LOOKBACK]["close"]
    runup = (candles[i - 1]["close"] / base - 1) * 100 if base else None

    c1 = None if vol_x is None else vol_x >= VOL_SPIKE_X
    c2 = cl > prior_high
    c3 = cl > o and body >= MIN_BODY and close_pos >= CLOSE_TOP
    c4 = None if taker is None else taker >= MIN_TAKER_BUY
    c5 = None if above_ema is None or runup is None else (above_ema <= MAX_ABOVE_EMA20_PCT and runup <= MAX_RUNUP_PCT)

    specs = [
        ("volume_spike", c1, f"Volume is at least {VOL_SPIKE_X:g}x the {VOL_LOOKBACK}-candle average",
         f"Volume {vol_x:.1f}x average" if vol_x is not None else "Volume unavailable"),
        ("breakout", c2, f"Close breaks the {BREAKOUT_LOOKBACK}-candle high",
         f"Close {_fmt(cl)} vs previous high {_fmt(prior_high)}"),
        ("strong_candle", c3, "Strong green candle (big body, closes near the high)",
         f"Body {body * 100:.0f}% of range • close at {close_pos * 100:.0f}% of range"),
        ("buyers_in_control", c4, f"Taker buys are at least {MIN_TAKER_BUY * 100:.0f}% of volume",
         f"Taker buys {taker * 100:.0f}%" if taker is not None else "Taker data unavailable"),
        ("still_early", c5, f"Still early (≤ {MAX_ABOVE_EMA20_PCT:g}% above EMA20, ≤ {MAX_RUNUP_PCT:g}% run-up in the {RUNUP_LOOKBACK} candles before)",
         (f"{above_ema:.1f}% above EMA20 • run-up before {runup:+.1f}%" + (f" • RSI {rsi:.0f}" if rsi is not None else ""))
         if above_ema is not None and runup is not None else "EMA20 unavailable"),
    ]
    conditions, matched, available = [], 0, 0
    for name, passed, text, detail in specs:
        if passed is not None:
            available += 1
            matched += int(bool(passed))
        state = "UNAVAILABLE" if passed is None else ("PASS" if passed else "MISS")
        conditions.append({"name": name, "passed": passed, "state": state, "text": text, "detail": detail})

    signal = available == 5 and matched == 5
    plan = build_pump_plan(cl, l, atr)
    if signal:
        status = "EARLY PUMP"
    elif matched >= 4 and c1:
        status = "PUMP WATCH"
    else:
        status = f"MATCH {matched}/5"
    status_text = f"{matched}/5 pump conditions"
    if vol_x is not None:
        status_text += f" • volume {vol_x:.1f}x"
    if signal and plan:
        status_text += f" • entry {_fmt(plan['entry'])} • SL {_fmt(plan['stop'])} • TP1 {_fmt(plan['tp1'])}"
    return {
        "symbol": symbol, "timeframe": timeframe, "setup_type": "PUMP_EARLY", "direction": "LONG",
        "status": status, "signal": bool(signal), "score": matched * 20, "match_count": matched,
        "available_conditions": available, "complete_evaluation": available == 5, "conditions": conditions,
        "reasons": [f"{x['text']}: {x['state']}" for x in conditions], "status_text": status_text,
        "price": _r(cl), "entry_reference": _r(cl),
        "signal_time": c.get("close_time", c.get("open_time")), "trade_plan": plan,
        "indicators": {"volume_x": _r(vol_x, 2), "prior_high": _r(prior_high), "body_pct": _r(body * 100, 1),
                       "close_pos_pct": _r(close_pos * 100, 1), "taker_buy_pct": _r(taker * 100, 1) if taker is not None else None,
                       "above_ema20_pct": _r(above_ema, 2), "runup_pct": _r(runup, 2), "rsi": _r(rsi, 1), "atr": _r(atr), "ema20": _r(ema20)},
    }
