"""Follows KDRX's own published VIP signals (https://kdrx.online/vr.json) at the price you could really get.

Each published trade becomes a tracker record (strategy KDRX_REAL): it fills at the open of the first
candle after his signal time (not at his quoted price), with his stop and targets, half at TP1 then stop
to entry, fees included. His own claimed outcome is stored next to it for comparison.
Does not change any strategy; it only adds records to the forward-test tracker.
"""
from datetime import datetime
import requests

URL = "https://kdrx.online/vr.json"
TF = {"15": "15m", "60": "1h", "240": "4h", "D": "1d"}


def _ms(s):
    return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp() * 1000)


def records_from_vr(vr, now):
    out, seen = [], set()
    for w in (vr.get("w") or {}).values():
        for t in w.get("trades", []):
            tf = TF.get(str(t.get("iv")))
            if not tf or t.get("seq") in seen or not t.get("entry") or not t.get("stop") or not t.get("tp1"):
                continue
            if not str(t.get("sym", "")).isalnum():          # hidden coins ("★★★★", prices scaled to 100) can't be followed
                continue
            seen.add(t["seq"])
            out.append({"id": f"KDRX_REAL|{tf}|{t['sym']}|{t['seq']}", "strategy": "KDRX_REAL", "tf": tf, "symbol": t["sym"],
                        "signal_time": _ms(t["opened"]) - 1, "created": now, "kind": "market",
                        "entry": float(t["entry"]), "stop": float(t["stop"]), "tp1": float(t["tp1"]),
                        "tp2": float(t["tp2"]) if t.get("tp2") else None, "tp3": float(t["tp3"]) if t.get("tp3") else None,
                        "exits": "kdrx" if t.get("tp3") else "single", "valid": 12, "time_stop": {"15m": 192, "1h": 96, "4h": 42, "1d": 21}[tf],
                        "status": "pending", "price_at_signal": float(t["entry"]),
                        "claimed_outcome": t.get("st"), "claimed_ret_pct": t.get("res"), "kdrx_seq": t["seq"]})
    return out


def fetch_records(now, timeout=20):
    r = requests.get(URL, timeout=timeout, headers={"User-Agent": "trade-v2 tracker"})
    r.raise_for_status()
    return records_from_vr(r.json(), now)
