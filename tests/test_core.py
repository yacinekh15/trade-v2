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


def _nofetch(s, tf, n):
    raise RuntimeError('offline test')


def _nokdrx(now):
    return []


def _all_liquid(coins, minimum=0):
    return list(coins), [], None


def _store(settings):
    store = {SETTINGS_KEY: settings}
    return store, (lambda k, d=None: store.get(k, d)), (lambda k, v: store.__setitem__(k, v))


def test_auto_scan_off_does_nothing():
    store, get, put = _store({"enabled": False, "jobs": ["KDRX_V2:1h"]})
    sent = []
    r = run_auto_scan(["AUSDT"], get, put, sent.append, True, _fake_scan_factory({"AUSDT"}), liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert r["enabled"] is False and sent == [] and store[STATE_KEY]["last_ping"]


def test_auto_scan_groups_by_timeframe_and_alerts_once_per_new_signal():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["KDRX_V2:1h", "KDRX_V1:1h", "TWO_GREEN:4h"]})
    coins = [f"C{i}USDT" for i in range(30)]
    sent, calls = [], []
    send = lambda m: sent.append(m) or True
    r1 = run_auto_scan(coins, get, put, send, True, _fake_scan_factory({"C1USDT"}, calls), now=1_800_000_000 + 1 * 14400, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert sorted(c[0] for c in calls) == ["1h", "4h"]                    # one scan per timeframe
    assert set(calls[0][1]) == {"KDRX_V2", "KDRX_V1"} and r1["sweep_done"] is True
    assert len(sent) == 3 and len(r1["new_signals"]) == 3                 # C1 on each of the 3 jobs
    run_auto_scan(coins, get, put, send, True, _fake_scan_factory({"C1USDT"}), now=1_800_000_000 + 2 * 14400, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert len(sent) == 3                                                 # still active -> no repeat
    run_auto_scan(coins, get, put, send, True, _fake_scan_factory(set()), now=1_800_000_000 + 3 * 14400, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    run_auto_scan(coins, get, put, send, True, _fake_scan_factory({"C1USDT"}), now=1_800_000_000 + 4 * 14400, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert len(sent) == 6                                                 # ended, then new again


def test_auto_scan_telegram_switch_and_batches():
    store, get, put = _store({"enabled": True, "telegram": False, "jobs": ["KDRX_V2:1h"]})
    sent = []
    coins = [f"C{i}USDT" for i in range(130)]
    r = run_auto_scan(coins, get, put, sent.append, True, _fake_scan_factory({"C1USDT"}), liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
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
    r = run_auto_scan(coins, get, put, lambda m: True, True, _fake_scan_factory(set(), calls), liquidity=liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert r["eligible_coins"] == 25 and r["sweep_done"] is True and all(c[2] == 25 for c in calls)


# ---- KDRX V3 / KDRX Clone / tracker ----
from kdrx_v3 import kdrx_v3, find_setups, build_plan
from kdrx_clone import kdrx_clone
import tracker


def _v3_candles():
    cs = []; p = 100.0
    for i in range(120):                                  # gentle range with swing lows/highs
        p = 100 + 2 * math.sin(i / 4)
        cs.append({"open_time": i, "close_time": i, "open": p - 0.1, "high": p + 0.6, "low": p - 0.6, "close": p})
    # sweep below recent lows, then a strong move up leaving an FVG and closing above the last swing high
    seq = [(98.0, 98.4, 96.0, 97.9), (97.9, 99.5, 97.8, 99.4), (99.4, 102.2, 99.3, 102.0), (102.0, 104.5, 101.9, 104.3)]
    for k, (o, h, l, c) in enumerate(seq):
        cs.append({"open_time": 120 + k, "close_time": 120 + k, "open": o, "high": h, "low": l, "close": c})
    return cs


def test_kdrx_v3_finds_sweep_mss_fvg_and_plan():
    cs = _v3_candles()
    s = find_setups(cs)
    assert s and s[-1]["i"] == len(cs) - 1
    r = kdrx_v3("X", "4h", cs)
    assert r["signal"] is True and r["status"] == "V3 SETUP"
    p = r["trade_plan"]
    assert p["stop"] < s[-1]["sweep_low"] < p["entry"] < p["tp1"] and 0.4 <= p["stop_pct"] <= 8
    assert s[-1]["fvg_bot"] <= p["entry"] <= s[-1]["fvg_top"]


def test_kdrx_v3_quiet_market_has_no_setup():
    cs = _v3_candles()[:120]
    r = kdrx_v3("X", "4h", cs)
    assert r["signal"] is False


def test_kdrx_clone_returns_decision_and_levels():
    cs = [{"open_time": i, "close_time": i, "open": 100 * 1.0005 ** i, "high": 100 * 1.0005 ** i * 1.004,
           "low": 100 * 1.0005 ** i * 0.996, "close": 100 * 1.0005 ** i * 1.001, "volume": 1000} for i in range(300)]
    htf = [{"open_time": i, "close_time": i, "open": 100 * 1.002 ** i, "high": 100 * 1.002 ** i * 1.01,
            "low": 100 * 1.002 ** i * 0.99, "close": 100 * 1.002 ** i * 1.004, "volume": 1000} for i in range(200)]
    r = kdrx_clone("X", "1h", cs, htf)
    assert r["setup_type"] == "KDRX_CLONE" and r["status"] in ("BUY_NOW", "WAIT_DIP", "AVOID")
    if r["trade_plan"]:
        p = r["trade_plan"]; R = p["entry"] - p["stop"]
        assert 2.5 <= p["stop_pct"] <= 16 and abs(p["tp3"] - p["entry"] - 3 * R) < 1e-9


def _c(t, o, h, l, c):
    return {"open_time": t, "close_time": t + 3_599_999, "open": o, "high": h, "low": l, "close": c}


def _rec(kind="limit", exits="single"):
    r = {"symbol": "X", "setup_type": "KDRX_V3", "signal_time": 3_599_999, "price": 100,
         "trade_plan": {"entry_type": "LIMIT (FVG midpoint)" if kind == "limit" else "BUY NOW", "entry": 99.0, "stop": 97.0,
                        "tp1": 103.0, "tp2": 105.0 if exits != "single" else None, "tp3": 107.0 if exits == "kdrx" else None,
                        "exits": exits, "limit_valid_candles": 3, "time_stop_candles": 10}}
    return tracker.make_record(r, "1h")


def test_tracker_limit_fill_then_target():
    rec = _rec()
    cs = [_c(3_600_000 * k, 100, 100.5, 99.5, 100) for k in range(1, 2)] + [_c(3_600_000 * 2, 100, 100.2, 98.8, 99.5), _c(3_600_000 * 3, 99.5, 103.5, 99.4, 103.2)]
    out = tracker.evaluate(rec, cs)
    assert out["status"] == "closed" and out["reason"] == "target" and abs(out["ret_pct"] - ((103 / 99 - 1) * 100 - 0.3)) < 1e-3


def test_tracker_limit_cancelled_when_not_filled_or_target_first():
    rec = _rec()
    out = tracker.evaluate(rec, [_c(3_600_000 * k, 100, 100.5, 99.5, 100) for k in range(1, 5)])
    assert out["status"] == "cancelled" and out["reason"] == "limit not filled"
    out = tracker.evaluate(rec, [_c(3_600_000, 100, 103.5, 99.5, 103)])
    assert out["status"] == "cancelled" and out["reason"] == "target reached before fill"


def test_tracker_kdrx_exits_breakeven_after_tp1():
    rec = _rec(kind="market", exits="kdrx")          # market: fills at next open (100), levels shifted +1
    cs = [_c(3_600_000, 100, 104.2, 99.9, 104), _c(3_600_000 * 2, 104, 104.1, 99.8, 100)]
    out = tracker.evaluate(rec, cs)
    assert out["status"] == "closed" and out["stage"] == 1 and out["reason"] == "TP1 then entry"
    assert abs(out["ret_pct"] - (0.5 * 4.0 - 0.3)) < 1e-6


def test_tracker_update_adds_and_closes():
    store = {}
    get = lambda k, d=None: store.get(k, d); put = lambda k, v: store.__setitem__(k, v)
    r = {"symbol": "X", "setup_type": "KDRX_V3", "signal_time": 3_599_999, "price": 100,
         "trade_plan": _rec()["id"] and {"entry_type": "LIMIT", "entry": 99.0, "stop": 97.0, "tp1": 103.0, "exits": "single", "limit_valid_candles": 3}}
    cs = [_c(3_600_000, 100, 100.2, 98.8, 99.5), _c(3_600_000 * 2, 99.5, 103.5, 99.4, 103.2)]
    res = tracker.update(get, put, lambda s, tf, n: cs, [(r, "1h")], now=3_600_000 * 3 / 1000)
    assert res["added"] == 1 and res["closed"] == 1
    st = tracker.stats(store[tracker.KEY]["closed"])
    assert st[0]["strategy"] == "KDRX_V3" and st[0]["trades"] == 1 and st[0]["win_rate"] == 1.0



# ---- tracker alerts, KDRX live records, market mood ----
import kdrx_live, market_mood


def test_trade_event_messages():
    rec = _rec(kind="market", exits="kdrx")
    cs = [_c(3_600_000, 100, 104.2, 99.9, 104)]
    new = tracker.evaluate(rec, cs)
    msg = tracker.event_message(rec, new)
    assert new["status"] == "open" and "TP1 hit" in msg and "move the stop to entry" in msg
    closed = tracker.evaluate(rec, cs + [_c(3_600_000 * 2, 104, 104.1, 99.8, 100)])
    assert "Closed" in tracker.event_message(new, closed)


def test_update_sends_alerts_and_stores_context():
    store = {}; sent = []
    get = lambda k, d=None: store.get(k, d); put = lambda k, v: store.__setitem__(k, v)
    r = {"symbol": "X", "setup_type": "KDRX_V3", "signal_time": 3_599_999, "price": 100,
         "trade_plan": {"entry_type": "LIMIT", "entry": 99.0, "stop": 97.0, "tp1": 103.0, "exits": "single", "limit_valid_candles": 3}}
    cs = [_c(3_600_000, 100, 100.2, 98.8, 99.5)]
    tracker.update(get, put, lambda s, tf, n: cs, [(r, "1h")], now=10_000, notify=sent.append, context={"market_level": "weak"})
    rec = store[tracker.KEY]["active"][0]
    assert rec["context"]["market_level"] == "weak" and any("filled" in m for m in sent)


def test_kdrx_live_records_and_no_alerts_for_kdrx_real():
    vr = {"w": {"30": {"trades": [{"seq": 5830, "sym": "CGPTUSDT", "iv": 60, "st": "TP1", "res": 1.37, "entry": 0.01024,
                                    "stop": 0.009984, "tp1": 0.01038, "tp2": 0.01097, "tp3": 0.01097, "opened": "2026-12-24T08:45:17Z"}],
                       "open_now": [{"seq": 5900, "sym": "X", "iv": 60}]}}}
    recs = kdrx_live.records_from_vr(vr, 1.0)
    assert len(recs) == 1 and recs[0]["strategy"] == "KDRX_REAL" and recs[0]["claimed_outcome"] == "TP1"
    store = {}; sent = []
    get = lambda k, d=None: store.get(k, d); put = lambda k, v: store.__setitem__(k, v)
    t = recs[0]["signal_time"] + 1
    cs = [_c(t, 0.01025, 0.0105, 0.0102, 0.0104)]
    tracker.update(get, put, lambda s, tf, n: cs, [], now=t / 1000 + 7200, notify=sent.append, extra_records=recs)
    assert sent == [] and store[tracker.KEY]["active"][0]["stage"] == 1


def test_market_mood_levels():
    up = [{"close": 100 * 1.01 ** i} for i in range(220)]
    down = [{"close": 100 * 0.99 ** i} for i in range(220)]
    m = market_mood.compute(["A", "B", "C"], lambda s: up if s != "C" else down, 1.0)
    assert m["coins"] == 3 and m["above_ema200_pct"] == 66.7 and m["level"] == "healthy"


def test_weekly_summary_text():
    closed = [{"status": "closed", "strategy": "KDRX_V3", "tf": "4h", "symbol": "X", "filled_at": 8_000_000, "ret_pct": 2.0, "r_multiple": 1.0, "closed_at": 9_000_000}]
    txt = tracker.weekly_summary(closed, now=10_000)
    assert "KDRX V3 4h: 1 trades" in txt


def test_new_job_first_pass_only_seeds_no_alerts():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["KDRX_V2:1h"], "his_filter": False})
    store[STATE_KEY] = {"seeded_jobs": ["KDRX_V2|1h"]}
    coins = [f"C{i}USDT" for i in range(10)]
    sent = []
    store[SETTINGS_KEY]["jobs"] = ["KDRX_V2:1h", "KDRX_CLONE:1h"]        # user ticks a new strategy
    r1 = run_auto_scan(coins, get, put, lambda m: sent.append(m) or True, True, _fake_scan_factory({"C1USDT"}),
                       now=1_800_000_000 + 1 * 3600, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert r1["new_signals"] == ["C1USDT KDRX_V2 1h"]                     # clone only seeded
    r2 = run_auto_scan(coins, get, put, lambda m: sent.append(m) or True, True, _fake_scan_factory({"C1USDT", "C2USDT"}),
                       now=1_800_000_000 + 2 * 3600, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert sorted(r2["new_signals"]) == ["C2USDT KDRX_CLONE 1h", "C2USDT KDRX_V2 1h"]


def test_tracker_one_trade_per_coin_and_stats_skip_overlaps():
    store = {}
    get = lambda k, d=None: store.get(k, d); put = lambda k, v: store.__setitem__(k, v)
    def sig(t):
        return {"symbol": "X", "setup_type": "KDRX_V3", "signal_time": t, "price": 100,
                "trade_plan": {"entry_type": "LIMIT", "entry": 99.0, "stop": 97.0, "tp1": 103.0, "exits": "single", "limit_valid_candles": 3}}
    tracker.update(get, put, lambda s, tf, n: [], [(sig(3_599_999), "1h")], now=1)
    tracker.update(get, put, lambda s, tf, n: [], [(sig(7_199_999), "1h")], now=2)
    assert len(store[tracker.KEY]["active"]) == 1
    closed = [dict(strategy="A", tf="1h", symbol="X", status="closed", filled_at=1, closed_at=10, ret_pct=-2.8, r_multiple=-1),
              dict(strategy="A", tf="1h", symbol="X", status="closed", filled_at=5, closed_at=10, ret_pct=-2.8, r_multiple=-1),
              dict(strategy="A", tf="1h", symbol="X", status="closed", filled_at=11, closed_at=20, ret_pct=3.0, r_multiple=1)]
    s = tracker.stats(closed)[0]
    assert s["trades"] == 2 and s["win_rate"] == 0.5


# ---- Pump detector ----
from pump_detector import pump_early
from auto_scan import format_alert


def _pump_candles(last_vol=6000.0, last_close_mult=1.04, taker=0.7):
    cs = []
    for i in range(80):
        c = 100 + 0.3 * math.sin(i / 2)
        cs.append({"open_time": i, "close_time": i, "open": c - 0.05, "high": c + 0.4, "low": c - 0.4, "close": c,
                   "volume": 1000.0, "taker_buy_base": 500.0})
    o = cs[-1]["close"]; cl = o * last_close_mult
    cs.append({"open_time": 80, "close_time": 80, "open": o, "high": cl * 1.002, "low": o * 0.999, "close": cl,
               "volume": last_vol, "taker_buy_base": last_vol * taker})
    return cs


def test_pump_early_detects_volume_breakout():
    r = pump_early("PUMPUSDT", "15m", _pump_candles())
    assert r["signal"] is True and r["status"] == "EARLY PUMP" and r["match_count"] == 5
    p = r["trade_plan"]
    assert p["stop"] < p["entry"] < p["tp1"] < p["tp2"] and 1.5 <= p["stop_pct"] <= 8
    assert "EARLY PUMP" in format_alert(r, "15m")


def test_pump_early_rejects_quiet_or_seller_driven_candles():
    assert pump_early("X", "15m", _pump_candles(last_vol=1200))["signal"] is False        # no volume spike
    weak = pump_early("X", "15m", _pump_candles(taker=0.3))
    assert weak["signal"] is False and weak["status"] == "PUMP WATCH"                      # 4/5 with spike
    assert pump_early("X", "15m", _pump_candles(last_close_mult=1.15))["signal"] is False # already pumped (>8% above EMA20)
    ran = _pump_candles()
    for k in range(70, 80):                                                               # +1.5% per candle before the breakout
        for f in ("open", "high", "low", "close"): ran[k][f] *= 1.015 ** (k - 69)
    o = ran[79]["close"]; cl = o * 1.04
    ran[80].update(open=o, close=cl, high=cl * 1.002, low=o * 0.999)                   # real breakout candle
    r = pump_early("X", "15m", ran)
    assert r["signal"] is False and {c["name"]: c["state"] for c in r["conditions"]}["still_early"] == "MISS"


def test_pump_without_taker_data_is_never_a_signal():
    cs = _pump_candles()
    for c in cs: c.pop("taker_buy_base")
    r = pump_early("X", "15m", cs)
    assert r["signal"] is False and r["complete_evaluation"] is False




def test_pump_plan_is_tracked_with_two_targets():
    r = pump_early("PUMPUSDT", "15m", _pump_candles())
    rec = tracker.make_record(r, "15m")
    assert rec and rec["kind"] == "market" and rec["exits"] == "two" and rec["tp2"] > rec["tp1"]


# ---- Paper account ----
import paper

POLYX_MSG = """صفقة سريعة في عملة
POLYX/USD - Halal coin
الدخول بالسعر الحالي: 0.0222
الأهداف:
✅ 0.0227
✅ 0.02355
✅ 0.02423
وقف الخسارة 🧨
عند 0.02152 $
التراك ريكورد لكل الصفقات 🔐
https://kdrx.online/vip-record"""


def _acc():
    return paper.load(lambda k, d=None: None)


def _c15(i, o, h, l, c, t0=1_000_000):
    return {"open_time": t0 * 1000 + i * 900_000, "close_time": t0 * 1000 + (i + 1) * 900_000 - 1, "open": o, "high": h, "low": l, "close": c}


def test_paper_parses_kdrx_message():
    p = paper.parse_signal(POLYX_MSG)
    assert p == {"symbol": "POLYXUSDT", "entry": 0.0222, "stop": 0.02152, "targets": [0.0227, 0.02355, 0.02423], "at_market": True}
    assert paper.parse_signal("SOL/USDT entry 120.5 targets 124 128 132 stop 116")["targets"] == [124.0, 128.0, 132.0]


def test_paper_position_size_is_1pct_risk():
    acc = _acc()
    pos = paper.open_position(acc, "XUSDT", 100.0, 97.0, [101.0, 106.0, 109.0], 1_000_000, kind="market", market_price=100.0)
    assert abs(pos["risk_usd"] - 10.0) < 1e-6 and abs(pos["value_usd"] - 333.33) < 0.01


def test_paper_tp1_half_then_breakeven_and_dollars():
    acc = _acc()
    pos = paper.open_position(acc, "XUSDT", 100.0, 97.0, [101.0, 106.0, 109.0], 1_000_000, kind="market", market_price=100.0)
    cs = [_c15(0, 100, 101.2, 99.5, 101), _c15(1, 101, 101.1, 99.9, 100.2)]
    paper.update(acc, lambda s, n: cs, 1_000_000 + 1800)
    done = acc["closed"][0]
    gross = 0.5 * pos["qty"] * 1.0                              # half sold at TP1 (+1), rest closed at entry
    assert done["exit_reason"] == "TP1 then entry" and abs(done["pnl_usd"] - (gross - done["fees_usd"])) < 0.01
    assert abs(paper.balance(acc) - (1000 + done["pnl_usd"])) < 1e-9


def test_paper_stop_loses_about_risk():
    acc = _acc()
    paper.open_position(acc, "XUSDT", 100.0, 97.0, [101.0, 106.0], 1_000_000, kind="market", market_price=100.0)
    paper.update(acc, lambda s, n: [_c15(0, 100, 100.3, 96.5, 96.8)], 1_000_000 + 900)
    assert acc["closed"][0]["exit_reason"] == "stop" and -11.01 < acc["closed"][0]["pnl_usd"] < -10


def test_paper_limit_fill_and_cancel():
    acc = _acc()
    paper.open_position(acc, "XUSDT", 99.0, 97.0, [103.0], 1_000_000, kind="limit")
    paper.update(acc, lambda s, n: [_c15(0, 100, 103.5, 99.5, 103)], 1_000_000 + 900)
    assert acc["closed"][0]["status"] == "cancelled"
    paper.open_position(acc, "YUSDT", 99.0, 97.0, [103.0], 1_000_000, kind="limit")
    paper.update(acc, lambda s, n: [_c15(0, 100, 100.2, 98.8, 99.4), _c15(1, 99.4, 103.4, 99.3, 103)], 1_000_000 + 1800)
    assert acc["closed"][0]["exit_reason"] == "TP1" and acc["closed"][0]["pnl_usd"] > 0


def test_paper_kdrx_market_keeps_his_distances():
    acc = _acc()
    pos = paper.open_position(acc, "POLYXUSDT", 0.0222, 0.02152, [0.0227, 0.02355, 0.02423], 1_000_000,
                              source="kdrx", kind="market", market_price=0.0224, his_entry=0.0222)
    assert abs(pos["entry"] - 0.0224) < 1e-12 and abs(pos["stop"] - (0.02152 + 0.0002)) < 1e-12


# ---- Signal history + enter from a signal ----
import signals_log


def test_signal_log_results_after_1h_4h_24h():
    r = {"symbol": "X", "setup_type": "TWO_GREEN", "signal_time": 1, "price": 100.0, "status": "SIGNAL", "reasons": ["a"]}
    log = []; e = signals_log.make(r, "1h", 1_000_000.0); signals_log.add(log, [e])
    t0 = 1_000_000 * 1000
    cs = [{"open_time": t0 + k * 3_600_000, "close_time": t0 + (k + 1) * 3_600_000 - 1, "open": 100 + k, "high": 101 + k, "low": 99 + k - 2,
           "close": 100 + k + 1} for k in range(26)]
    signals_log.update_results(log, lambda s, n: cs, 1_000_000 + 26 * 3600)
    res = log[0]["result"]
    assert res["chg_1h"] == 1.0 and res["chg_4h"] == 4.0 and res["chg_24h"] == 24.0 and res["done"] is True
    assert signals_log.stats(log)[0]["up_after_24h"] == 1.0


def test_enter_signal_without_plan_uses_default_stop():
    acc = _acc()
    sig = {"symbol": "XUSDT", "strategy": "EMA200_CROSS", "tf": "1h", "plan": None}
    pos = paper.open_from_signal(acc, sig, 50.0, 1_000_000)
    assert abs(pos["stop"] - 48.5) < 1e-9 and [round(t, 6) for t in pos["targets"]] == [51.5, 53.0, 54.5] and abs(pos["risk_usd"] - 10) < 1e-6


def test_enter_signal_with_plan_keeps_levels_or_limit():
    acc = _acc()
    sig = {"symbol": "XUSDT", "strategy": "KDRX_V3", "tf": "4h",
           "plan": {"entry_type": "LIMIT (FVG midpoint)", "entry": 99.0, "stop": 97.0, "tp1": 103.0, "tp2": None, "tp3": None}}
    pos = paper.open_from_signal(acc, sig, 100.0, 1_000_000)
    assert pos["status"] == "pending" and pos["entry"] == 99.0


def test_auto_scan_logs_signals_and_adds_enter_skip_buttons():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["TWO_GREEN:1h"]})
    sent = []
    def sender(text, buttons=None): sent.append((text, buttons)); return True
    run_auto_scan([f"C{i}USDT" for i in range(5)], get, put, sender, True, _fake_scan_factory({"C1USDT"}),
                  liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    log = store[signals_log.KEY]
    assert len(log) == 1 and log[0]["symbol"] == "C1USDT" and log[0]["decision"] == "waiting"
    assert sent[0][1][0][0][1] == f"e:{log[0]['id']}" and sent[0][1][0][1][1] == f"s:{log[0]['id']}"


def test_volume_filter_setting_is_used_and_can_be_off():
    from auto_scan import clean_settings
    assert clean_settings({})["min_volume_usdt"] > 0                      # default from env/config
    assert clean_settings({"min_volume_usdt": 0})["min_volume_usdt"] == 0
    for wanted in (0, 2_000_000):
        store, get, put = _store({"enabled": True, "telegram": False, "jobs": ["TWO_GREEN:1h"], "min_volume_usdt": wanted})
        seen = []
        def liq(coins, minimum): seen.append(minimum); return list(coins), [], None
        run_auto_scan(["AUSDT", "BUSDT"], get, put, lambda *a, **k: True, False, _fake_scan_factory(set()),
                      liquidity=liq, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
        assert seen == [wanted]


def test_auto_scan_waits_for_next_candle_after_full_sweep():
    store, get, put = _store({"enabled": True, "telegram": False, "jobs": ["TWO_GREEN:1h"]})
    calls = []; coins = [f"C{i}USDT" for i in range(5)]; t = 1_800_000_000 + 60
    run_auto_scan(coins, get, put, lambda *a, **k: True, False, _fake_scan_factory(set(), calls), now=t, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    r = run_auto_scan(coins, get, put, lambda *a, **k: True, False, _fake_scan_factory(set(), calls), now=t + 120, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert len(calls) == 1 and r["batch"].startswith("idle")             # same 1h candle -> no rescan
    run_auto_scan(coins, get, put, lambda *a, **k: True, False, _fake_scan_factory(set(), calls), now=t + 3600, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert len(calls) == 2                                                # new candle -> scan again


def test_coins_added_by_volume_filter_change_are_seeded_not_alerted():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["TWO_GREEN:1h"]})
    store[STATE_KEY] = {"seeded_jobs": ["TWO_GREEN|1h"]}
    sent = []; t = 1_800_000_000
    liq_small = lambda cs, m=0: (["AUSDT", "BUSDT"], [], None)
    run_auto_scan(["AUSDT", "BUSDT", "CUSDT"], get, put, lambda m, b=None: sent.append(m) or True, True, _fake_scan_factory(set()),
                  now=t, liquidity=liq_small, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    r = run_auto_scan(["AUSDT", "BUSDT", "CUSDT"], get, put, lambda m, b=None: sent.append(m) or True, True, _fake_scan_factory({"CUSDT"}),
                      now=t + 3600, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert r["new_signals"] == [] and sent == []                          # CUSDT newly added: seeded only
    r = run_auto_scan(["AUSDT", "BUSDT", "CUSDT"], get, put, lambda m, b=None: sent.append(m) or True, True, _fake_scan_factory({"CUSDT", "AUSDT"}),
                      now=t + 7200, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert r["new_signals"] == ["AUSDT TWO_GREEN 1h"]


def test_long_gap_reseeds_instead_of_alerting_old_setups():
    store, get, put = _store({"enabled": True, "telegram": True, "jobs": ["TWO_GREEN:1h"]})
    store[STATE_KEY] = {"seeded_jobs": ["TWO_GREEN|1h"], "last_run": 1_800_000_000}
    sent = []
    r = run_auto_scan(["AUSDT"], get, put, lambda m, b=None: sent.append(m) or True, True, _fake_scan_factory({"AUSDT"}),
                      now=1_800_000_000 + 4 * 86400, liquidity=_all_liquid, fetch_candles=_nofetch, fetch_kdrx=_nokdrx)
    assert r["new_signals"] == [] and sent == []


def test_kdrx_hidden_coins_are_skipped():
    vr = {"w": {"30": {"trades": [{"seq": 1, "sym": "★★★★", "iv": 60, "entry": 100, "stop": 97.5, "tp1": 101, "opened": "2026-12-24T08:45:17Z"},
                                   {"seq": 2, "sym": "IOUSDT", "iv": 60, "entry": 0.0705, "stop": 0.06868, "tp1": 0.0717, "opened": "2026-12-26T09:45:18Z"}]}}}
    assert [r["symbol"] for r in kdrx_live.records_from_vr(vr, 1.0)] == ["IOUSDT"]


def test_his_selection_filter_on_clone_alerts():
    from auto_scan import _his_filter_blocks
    st = {}; t = 1_800_000_000
    r = lambda sym, status="BUY_NOW": {"symbol": sym, "status": status}
    assert _his_filter_blocks(st, r("A", "WAIT_DIP"), "1h", t)          # never WAIT_DIP
    assert not _his_filter_blocks(st, r("A"), "1h", t)
    assert not _his_filter_blocks(st, r("B"), "1h", t)
    assert _his_filter_blocks(st, r("C"), "1h", t)                     # max 2 per candle
    assert not _his_filter_blocks(st, r("C"), "1h", t + 3600)          # next candle ok
    assert _his_filter_blocks(st, r("A"), "1h", t + 7200)              # same coin within 48 h
    assert not _his_filter_blocks(st, r("A"), "1h", t + 49 * 3600)


def test_clone_verify_record_and_score():
    import clone_verify
    step = {"1h": 3600000, "4h": 14400000, "1d": 86400000}
    def fetch(sym, tf, n, end):
        out, t0 = [], end - n * step[tf]
        for i in range(n):
            p = 100 * (1 + 0.0004 * i)
            out.append({"open_time": t0 + i * step[tf], "close_time": t0 + (i + 1) * step[tf] - 1, "open": p, "high": p * 1.004,
                        "low": p * 0.996, "close": p * 1.001, "volume": 1000, "quote_volume": 1e5, "taker_buy_base": 500})
        return out
    parsed = {"symbol": "XUSDT", "entry": 100.0, "stop": 97.0, "targets": [101.0, 106.0, 109.0]}
    res = clone_verify.verify(parsed, 1_800_000_000_000, fetch)
    assert res["his_stop_pct"] == 3.0 and res["his_R"] == [0.33, 2.0, 3.0]
    assert "agree" in res["1h"] and isinstance(res["match"], bool)
    log = clone_verify.add([], res); clone_verify.add(log, res)
    assert len(log) == 1 and clone_verify.stats(log)["checked"] == 1


def test_scanner_adds_trigger_time_to_signals():
    import scanner
    def fake_scan(sym, tf, data, key, tr=None, ht=None):
        return [{"symbol": sym, "setup_type": key, "signal": data[-1]["close"] > 100}]
    data = [{"close_time": i * 3600000 - 1, "close": 99 if i < 7 else 101} for i in range(1, 11)]
    res = [{"symbol": "X", "setup_type": "EMA200_CROSS", "signal": True}]
    old = scanner.scan_symbol; scanner.scan_symbol = fake_scan
    try:
        scanner._add_trigger_times(res, {"1h": {"X": data}}, "1h", {}, {})
    finally:
        scanner.scan_symbol = old
    assert res[0]["triggered_at"] == 7 * 3600000 - 1 and res[0]["triggered_candles_ago"] == 3
    import auto_scan
    assert "Triggered:" in auto_scan.format_alert({**res[0], "symbol": "X", "setup_type": "EMA200_CROSS", "reasons": []}, "1h")


def test_results_same_dates_period():
    import tracker
    rows = [{"strategy": "A", "status": "closed", "signal_time": t} for t in (100, 200, 300, 400, 500)] + \
           [{"strategy": "B", "status": "closed", "signal_time": t} for t in (350, 360, 370, 380, 390)] + \
           [{"strategy": "C", "status": "closed", "signal_time": 999}]            # under 5 trades: ignored
    assert tracker.period_start(rows, "same", 0) == 350
    assert tracker.period_start(rows, "all", 0) == 0
    assert tracker.period_start(rows, "7d", 10 * 86400000) == 3 * 86400000


def test_same_dates_uses_his_vs_clone_pair():
    import tracker
    rows = [{"strategy": "KDRX_REAL", "status": "closed", "signal_time": t} for t in (10, 20, 30, 40, 50)] + \
           [{"strategy": "KDRX_CLONE", "status": "closed", "signal_time": t} for t in (25, 26, 27, 28, 29)] + \
           [{"strategy": "PUMP_EARLY", "status": "closed", "signal_time": t} for t in (90, 91, 92, 93, 94)]
    assert tracker.period_start(rows, "same", 0) == 25
