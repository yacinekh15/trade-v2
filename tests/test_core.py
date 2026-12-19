import math
from strategy_engine import ema200_cross, rsi_divergence, vwap_rsi_15m_ema200, bb_pullback, kijun_ssl, kdrx_v1


def candles_from_closes(closes):
    out=[]
    for i,c in enumerate(closes):
        out.append({"open_time":i*60000,"close_time":i*60000+59999,"open":c,"high":c*1.01,"low":c*0.99,"close":c,"volume":1000})
    return out


def test_ema200_cross_has_no_signal_without_cross():
    closes=[100+0.01*i for i in range(260)]
    r=ema200_cross("TESTUSDT","1h",candles_from_closes(closes))
    assert r is not None and not r["signal"]


def test_ema200_cross_detects_last_closed_cross():
    closes=[100.0]*250 + [99.0, 101.0]
    r=ema200_cross("TESTUSDT","1h",candles_from_closes(closes))
    assert r is not None
    assert r["signal"] is True


def test_other_four_strategy_engines_return_structured_results():
    closes=[100 + 0.02*i + 2*math.sin(i/5) for i in range(300)]
    c=candles_from_closes(closes)
    assert rsi_divergence("TESTUSDT","1h",c) is not None
    assert bb_pullback("TESTUSDT","1h",c) is not None
    assert kijun_ssl("TESTUSDT","1h",c) is not None
    trend=candles_from_closes(closes)
    assert vwap_rsi_15m_ema200("TESTUSDT","5m",c,trend) is not None


def test_kdrx_context_is_descriptive_and_does_not_replace_signal_engine():
    closes = [100 + 0.02*i + 2*math.sin(i/5) for i in range(300)]
    r = ema200_cross("TESTUSDT", "1h", candles_from_closes(closes))
    assert r is not None
    assert "kdrx_context" in r
    kc = r["kdrx_context"]
    assert "matching_core_conditions" in kc
    assert "relative_volume_state" in kc
    assert "interpretation_note" in kc
    # The context is metadata only; the original signal/status contract remains present.
    assert isinstance(r["signal"], bool)
    assert r["status"] in {"SIGNAL", "WATCH"}


def test_kdrx_v1_returns_five_conditions_and_equal_weight_score():
    closes = [100 + 0.02*i + 2*math.sin(i/5) for i in range(300)]
    r = kdrx_v1("TESTUSDT", "1h", candles_from_closes(closes))
    assert r is not None
    assert r["setup_type"] == "KDRX_V1"
    assert len(r["conditions"]) == 5
    assert r["match_count"] == sum(c["state"] == "PASS" for c in r["conditions"])
    assert 0 <= r["score"] <= 100
    assert r["complete_evaluation"] is True


# ---- KDRX V2 (separate strategy) ----
from kdrx_v2 import kdrx_v2, build_trade_plan, higher_timeframe
from strategy_engine import STRATEGIES, scan_symbol


def test_kdrx_v1_is_still_registered_and_v2_is_separate():
    assert "KDRX_V1" in STRATEGIES and "KDRX_V2" in STRATEGIES


def test_kdrx_v2_signal_and_trade_plan_in_calm_uptrend():
    closes = [100 * (1.0004 ** i) for i in range(300)]          # gentle uptrend, low volatility
    htf = [100 * (1.001 ** i) + 0.3 * math.sin(i) for i in range(200)]
    r = kdrx_v2("TESTUSDT", "1h", candles_from_closes(closes), candles_from_closes(htf))
    assert r["setup_type"] == "KDRX_V2" and len(r["conditions"]) == 5
    assert r["match_count"] == sum(c["state"] == "PASS" for c in r["conditions"])
    p = r["trade_plan"]
    assert p["stop"] < p["entry"] < p["tp1"] <= p["tp2"] < p["tp3"]
    assert p["stop_pct"] >= 2.5
    assert abs((p["tp3"] - p["entry"]) - 3 * (p["entry"] - p["stop"])) < 1e-6


def test_kdrx_v2_without_htf_data_is_never_a_signal():
    closes = [100 * (1.0004 ** i) for i in range(300)]
    r = kdrx_v2("TESTUSDT", "1h", candles_from_closes(closes), None)
    assert r["signal"] is False and r["complete_evaluation"] is False


def test_kdrx_v2_downtrend_fails_trend_conditions():
    closes = [100 * (0.999 ** i) for i in range(300)]
    r = kdrx_v2("TESTUSDT", "1h", candles_from_closes(closes), candles_from_closes(closes[:200]))
    states = {c["name"]: c["state"] for c in r["conditions"]}
    assert states["htf_above_ema50"] == "MISS" and r["signal"] is False


def test_kdrx_v2_stop_floor_and_position_size():
    p = build_trade_plan("1h", 100.0, 0.5, 103.0, 4.0)           # strong trend -> buy now
    assert p["entry_type"] == "BUY NOW" and p["entry"] == 100.0
    assert abs(p["stop"] - 97.5) < 1e-9                         # 1.7*ATR=0.85 < 2.5% floor
    assert p["tp1"] == 103.0 and abs(p["position_pct_of_account"] - 40.0) < 1e-6
    w = build_trade_plan("1h", 100.0, 0.5, None, 1.0)            # weak trend -> limit dip
    assert w["entry_type"].startswith("LIMIT") and abs(w["entry"] - 99.75) < 1e-9


def test_scan_symbol_routes_htf_candles_to_v2_only():
    closes = [100 + 0.02*i + 2*math.sin(i/5) for i in range(300)]
    c = candles_from_closes(closes)
    out = scan_symbol("TESTUSDT", "1h", c, "KDRX_V2", None, c[:200])
    assert len(out) == 1 and out[0]["setup_type"] == "KDRX_V2" and out[0]["available_conditions"] == 5
    assert higher_timeframe("15m") == "1h" and higher_timeframe("4h") == "1d"


# ---- Server auto scan (settings from the website) ----
from auto_scan import run_auto_scan, parse_jobs, batch_size, SETTINGS_KEY, STATE_KEY


def _fake_scan_factory(signal_symbols, calls=None):
    def fake(batch, tf, strategies, *a):
        if calls is not None: calls.append((tf, tuple(strategies), len(batch)))
        res = [{"symbol": s, "setup_type": st, "signal": s in signal_symbols, "score": 100,
                "entry_reference": 1.0, "reasons": [], "trade_plan": None} for st in strategies for s in batch]
        return {"results": res, "signals": [r for r in res if r["signal"]], "failed": [], "skipped": []}
    return fake


def _all_liquid(coins, minimum=0):
    return list(coins), [], None


def _store(settings):
    store = {SETTINGS_KEY: settings}
    return store, (lambda k, d=None: store.get(k, d)), (lambda k, v: store.__setitem__(k, v))


def test_auto_scan_off_does_nothing():
    store, get, put = _store({"enabled": False, "jobs": ["KDRX_V2:1h"]})
    sent = []
    r = run_auto_scan(["AUSDT"], get, put, sent.append, True, _fake_scan_factory({"AUSDT"}), liquidity=_all_liquid)
    assert r["enabled"] is False and sent == [] and store[STATE_KEY]["last_ping"]


def test_auto_scan_groups_by_timeframe_and_alerts_once_per_new_signal():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["KDRX_V2:1h", "KDRX_V1:1h", "TWO_GREEN:4h"]})
    coins = [f"C{i}USDT" for i in range(30)]
    sent, calls = [], []
    send = lambda m: sent.append(m) or True
    r1 = run_auto_scan(coins, get, put, send, True, _fake_scan_factory({"C1USDT"}, calls), liquidity=_all_liquid)
    assert sorted(c[0] for c in calls) == ["1h", "4h"]                    # one scan per timeframe
    assert set(calls[0][1]) == {"KDRX_V2", "KDRX_V1"} and r1["sweep_done"] is True
    assert len(sent) == 3 and len(r1["new_signals"]) == 3                 # C1 on each of the 3 jobs
    run_auto_scan(coins, get, put, send, True, _fake_scan_factory({"C1USDT"}), liquidity=_all_liquid)
    assert len(sent) == 3                                                 # still active -> no repeat
    run_auto_scan(coins, get, put, send, True, _fake_scan_factory(set()), liquidity=_all_liquid)
    run_auto_scan(coins, get, put, send, True, _fake_scan_factory({"C1USDT"}), liquidity=_all_liquid)
    assert len(sent) == 6                                                 # ended, then new again


def test_auto_scan_telegram_switch_and_batches():
    store, get, put = _store({"enabled": True, "telegram": False, "jobs": ["KDRX_V2:1h"]})
    sent = []
    coins = [f"C{i}USDT" for i in range(130)]
    r = run_auto_scan(coins, get, put, sent.append, True, _fake_scan_factory({"C1USDT"}), liquidity=_all_liquid)
    assert sent == [] and r["new_signals"] and r["batch"].startswith("1-60") and r["sweep_done"] is False


def test_auto_scan_job_parsing_and_batch_size():
    assert parse_jobs(["KDRX_V2:1h", "KDRX_V2:1h", "NOPE:1h", "KDRX_V2:3h", "VWAP_RSI_15M_EMA200:4h"]) == \
        [("KDRX_V2", "1h"), ("VWAP_RSI_15M_EMA200", "5m")]
    assert batch_size([("KDRX_V2", "1h"), ("KDRX_V2", "4h")]) == 60
    assert batch_size([(s, "1h") for s in ("KDRX_V2", "EMA200_CROSS")] + [("KDRX_V1", t) for t in ("5m", "15m", "4h", "1d")]) == 40


def test_auto_scan_only_scans_liquid_coins_all_in_one_call():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["KDRX_V2:1h", "KDRX_V2:4h"]})
    coins = [f"C{i}USDT" for i in range(242)]
    liquid = lambda cs, m=0: ([c for c in cs if int(c[1:-4]) % 10 == 0], [], None)   # 25 liquid coins
    calls = []
    r = run_auto_scan(coins, get, put, lambda m: True, True, _fake_scan_factory(set(), calls), liquidity=liquid)
    assert r["eligible_coins"] == 25 and r["sweep_done"] is True and all(c[2] == 25 for c in calls)
