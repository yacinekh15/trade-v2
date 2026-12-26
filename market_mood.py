"""Market mood: share of tradeable coins above their daily EMA200 / EMA50.

All strategies lost in the same weak-market quarters, so this is shown as a warning banner and saved
with every tracked signal (to test it as a filter later). It does not change any strategy.
"""
KEY = "market:mood:v1"


def _ema_last(vals, n):
    a = 2 / (n + 1); e = None
    for v in vals:
        e = v if e is None else a * v + (1 - a) * e
    return e


def compute(symbols, fetch_daily, now):
    above200 = above50 = n = 0
    for s in symbols:
        try:
            c = fetch_daily(s)
        except Exception:
            continue
        closes = [x["close"] for x in c]
        if len(closes) < 60:
            continue
        n += 1
        if len(closes) >= 200 and closes[-1] > _ema_last(closes, 200):
            above200 += 1
        if closes[-1] > _ema_last(closes, 50):
            above50 += 1
    if not n:
        return None
    p200, p50 = round(above200 / n * 100, 1), round(above50 / n * 100, 1)
    level = "healthy" if p200 >= 55 else ("mixed" if p200 >= 35 else "weak")
    return {"above_ema200_pct": p200, "above_ema50_pct": p50, "coins": n, "level": level, "updated": now}
