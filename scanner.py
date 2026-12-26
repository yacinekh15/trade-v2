"""Scan orchestration shared by all five independent strategy scanners."""
from binance_data import get_klines_batch, liquidity_filter
from strategy_engine import scan_symbol, STRATEGIES
from kdrx_v2 import higher_timeframe


GENERIC_STRATEGIES = [
    "EMA200_CROSS",
    "RSI_DIVERGENCE",
    "BB_PULLBACK",
    "KIJUN_SSL",
    "TWO_GREEN",
    "KDRX_V1",
    "KDRX_V2",
    "KDRX_V3",
    "KDRX_CLONE",
    "PUMP_EARLY",
]


def run_scan(symbols, timeframe, strategy="ALL", candle_lookback=280, minimum_liquidity=5_000_000):
    """Run one strategy or all five, sharing liquidity filtering and candle fetches.

    For ALL: strategies 1,2,4,5 use the selected timeframe; strategy 3 always
    uses 5m execution with a 15m EMA200 trend filter.
    """
    passed, skipped, liquidity_error = liquidity_filter(symbols, minimum_liquidity)
    if not passed:
        return {"results": [], "signals": [], "failed": [], "skipped": skipped,
                "liquidity_error": liquidity_error, "scanned_count": len(symbols), "analyzed_count": 0}

    if isinstance(strategy, (list, tuple)):          # several strategies at once (server auto scan)
        strategies = [s for s in strategy if s in STRATEGIES]
    else:
        strategies = list(STRATEGIES) if strategy == "ALL" else [strategy]
    timeframes = set()
    for key in strategies:
        timeframes.add("5m" if key == "VWAP_RSI_15M_EMA200" else timeframe)

    candle_sets = {}
    failed = []
    for interval in sorted(timeframes):
        candles, interval_failed = get_klines_batch(passed, interval=interval, limit=candle_lookback)
        candle_sets[interval] = candles
        failed.extend((s, f"{interval}: {reason}") for s, reason in interval_failed)

    trend_candles = {}
    if "VWAP_RSI_15M_EMA200" in strategies:
        trend_candles, trend_failed = get_klines_batch(passed, interval="15m", limit=candle_lookback)
        failed.extend((s, f"15m: {reason}") for s, reason in trend_failed)

    # KDRX V2 only: closed candles of the next timeframe up (15m->1h, 1h->4h, 4h->1d ...).
    htf_candles = {}
    if ("KDRX_V2" in strategies or "KDRX_CLONE" in strategies) and higher_timeframe(timeframe):
        htf_tf = higher_timeframe(timeframe)
        htf_candles, htf_failed = get_klines_batch(passed, interval=htf_tf, limit=200, min_candles=60)
        failed.extend((s, f"{htf_tf} (KDRX V2 trend): {reason}") for s, reason in htf_failed)

    results = []
    for key in strategies:
        exec_tf = "5m" if key == "VWAP_RSI_15M_EMA200" else timeframe
        candles = candle_sets.get(exec_tf, {})
        for symbol, data in candles.items():
            results.extend(scan_symbol(symbol, exec_tf, data, key, trend_candles.get(symbol), htf_candles.get(symbol)))

    signals = [r for r in results if r.get("signal")]
    if strategy == "TWO_GREEN":
        # TWO_GREEN is ordered by the moment each coin most recently *became*
        # BOTH GREEN. Newest transition is first; oldest transition is last.
        # Coins that have never reached BOTH GREEN are placed after all transitioned coins.
        def _tg_key(r):
            ts = r.get("two_green_since") or 0
            try: ts = int(ts)
            except Exception: ts = 0
            return (0 if ts else 1, -ts, r.get("symbol", ""))
        results.sort(key=_tg_key)
    elif strategy in ("KDRX_V1", "KDRX_V2"):
        results.sort(key=lambda r: (-int(r.get("match_count", 0)), -int(r.get("signal_time") or 0), r.get("symbol", "")))
    else:
        results.sort(key=lambda r: (not r.get("signal"), -r.get("score", 0), r.get("symbol", ""), r.get("setup_type", "")))
    return {"results": results, "signals": signals, "failed": failed, "skipped": skipped,
            "liquidity_error": liquidity_error, "scanned_count": len(symbols),
            "analyzed_count": len(candle_sets.get(timeframe, {}))}


def combine_mtf(payloads):
    by_symbol = {}
    for tf, payload in payloads.items():
        for r in payload.get("results", []):
            by_symbol.setdefault(r["symbol"], {}).setdefault(r["setup_type"], {})[tf] = r
    return by_symbol
