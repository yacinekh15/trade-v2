"""Paper account: trade signals with pretend money on real Binance prices.

You stay in control: open a trade yourself (paste a KDRX message, type your own levels, or click
"Paper trade" on a scanner signal), close it yourself at the current price, or let selected
strategies open trades automatically.

Money management
  balance  : starts at `start_balance` (default $1,000)
  size     : risk `risk_pct` of the current balance (default 1%) between entry and stop
             -> quantity = risk $ / (entry - stop); position value is capped at the balance
  exits    : 3 targets -> 50% at TP1 then stop to entry, 30% TP2, 20% TP3
             2 targets -> 50% TP1 then stop to entry, 50% TP2;  1 target -> 100%
  costs    : 0.1% fee + 0.05% slippage per side (same as the tracker)
Prices are checked on 15-minute candles after the trade was opened (same-candle stop and target =
stop first, conservative). Does not change any strategy.
"""
import re
import time

KEY = "paper:v1"
COST_PCT = 0.15
TF_MS = 900_000                       # positions are followed on 15m candles
MAX_OPEN = 25
DEFAULT_SETTINGS = {"start_balance": 1000.0, "risk_pct": 1.0, "auto_strategies": [], "time_stop_hours": 96,
                    "default_stop_pct": 3.0}


# ---------------------------------------------------------------- parsing KDRX / free-text signals
_NUM = r"(\d+(?:[.,]\d+)?)"


def _num(s):
    return float(s.replace(",", "."))


def parse_signal(text):
    """Read coin, entry, targets and stop from a KDRX Telegram post (Arabic or English) or a simple
    text like 'BTC entry 100 tp 105 110 sl 95'. Returns dict or raises ValueError."""
    t = text.replace("\u200f", " ").replace("\u200e", " ")
    m = re.search(r"\b([A-Z0-9]{2,15})\s*/\s*(USDT|USD)\b", t) or re.search(r"\b([A-Z0-9]{2,15})(USDT)\b", t)
    if not m:
        raise ValueError("Coin not found (expected something like POLYX/USD)")
    symbol = m.group(1).upper() + "USDT"
    one = re.search(r"(?:entry|buy)\D*?" + _NUM + r".*?(?:targets?|tps?)\s*[:=]?\s*((?:\d+(?:[.,]\d+)?[\s,/]*)+).*?(?:stop|sl)\D*?" + _NUM, t, re.I | re.S)
    if one and len([l for l in t.splitlines() if l.strip()]) <= 2:
        entry = _num(one.group(1)); targets = sorted(_num(x) for x in re.findall(_NUM, one.group(2)) if _num(x) > entry)[:3]
        stop = _num(one.group(3))
        if targets and stop < entry:
            return {"symbol": symbol, "entry": entry, "stop": stop, "targets": targets,
                    "at_market": bool(re.search(r"market|current|now", t, re.I))}
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    entry = stop = None; targets = []; at_market = False; mode = None
    for l in lines:
        low = l.lower()
        if "الدخول" in l or re.search(r"\bentry\b|\bbuy\b", low):
            at_market = at_market or ("الحالي" in l or "current" in low or "market" in low)
            n = re.findall(_NUM, l)
            if n: entry = _num(n[-1])
            mode = None; continue
        if "الأهداف" in l or "الاهداف" in l or re.search(r"\btargets?\b|\btp\b", low):
            mode = "tp"
            n = re.findall(_NUM, l)
            targets += [_num(x) for x in n if not re.fullmatch(r"[123]", x)]
            continue
        if "وقف" in l or re.search(r"\bstop\b|\bsl\b", low):
            mode = "sl"
            n = re.findall(_NUM, l)
            if n: stop = _num(n[-1]); mode = None
            continue
        if mode == "tp":
            n = re.findall(_NUM, l)
            if n and not l.startswith("http"): targets.append(_num(n[-1]))
        elif mode == "sl":
            n = re.findall(_NUM, l)
            if n: stop = _num(n[-1]); mode = None
    if entry is None or stop is None or not targets:
        raise ValueError("Could not read entry, targets and stop")
    targets = [x for x in targets if x > entry][:3]
    if not targets or stop >= entry:
        raise ValueError("Levels look wrong (targets must be above entry, stop below)")
    return {"symbol": symbol, "entry": entry, "stop": stop, "targets": sorted(targets), "at_market": at_market}


# ---------------------------------------------------------------- account helpers
def load(get_json):
    d = get_json(KEY, None) or {}
    s = {**DEFAULT_SETTINGS, **(d.get("settings") or {})}
    return {"settings": s, "open": d.get("open", []), "closed": d.get("closed", []), "equity": d.get("equity", [])}


def realized(acc):
    return sum(p.get("pnl_usd", 0.0) for p in acc["closed"])


def balance(acc):
    return acc["settings"]["start_balance"] + realized(acc)


def _legs(targets):
    if len(targets) >= 3: return [(0.5, targets[0]), (0.3, targets[1]), (0.2, targets[2])]
    if len(targets) == 2: return [(0.5, targets[0]), (0.5, targets[1])]
    return [(1.0, targets[0])]


def open_position(acc, symbol, entry, stop, targets, now, source="manual", kind="market", note="", market_price=None,
                  his_entry=None, time_stop_hours=None):
    if len([p for p in acc["open"] if p["status"] in ("open", "pending")]) >= MAX_OPEN:
        raise ValueError(f"Too many open positions (max {MAX_OPEN})")
    if kind == "market":
        if not market_price:
            raise ValueError("No market price")
        shift = market_price - (his_entry or entry)
        his = his_entry or entry
        entry_px = market_price
        # keep his distances when buying at a different price than he quoted
        stop = stop + shift if his_entry else stop
        targets = [x + shift for x in targets] if his_entry else targets
    else:
        entry_px = entry; his = his_entry or entry
    if stop >= entry_px or not targets or min(targets) <= entry_px:
        raise ValueError("Levels look wrong after pricing (check entry/stop/targets)")
    bal = balance(acc); s = acc["settings"]
    risk_usd = bal * s["risk_pct"] / 100
    qty = risk_usd / (entry_px - stop)
    value = min(qty * entry_px, bal)
    qty = value / entry_px
    pos = {"id": f"{int(now * 1000)}-{symbol}", "symbol": symbol, "source": source, "note": note, "kind": kind,
           "status": "open" if kind == "market" else "pending", "opened_at": now, "entry": entry_px, "his_entry": his,
           "stop": stop, "targets": targets, "qty": qty, "value_usd": round(value, 2), "risk_usd": round(qty * (entry_px - stop), 2),
           "stage": 0, "left": 1.0, "realized_usd": 0.0, "sl": stop, "valid_until": now + 12 * 3600,
           "time_stop_at": now + (time_stop_hours if time_stop_hours is not None else s["time_stop_hours"]) * 3600
           if (time_stop_hours or s["time_stop_hours"]) else None,
           "events": [{"t": now, "text": f"Opened {'at market' if kind == 'market' else 'limit order'} {entry_px:.8g}"}]}
    acc["open"].insert(0, pos)
    return pos


def _close(pos, price, now, reason):
    leg_pnl = pos["left"] * pos["qty"] * (price - pos["entry"])
    pos["realized_usd"] += leg_pnl
    fees = pos["value_usd"] * COST_PCT / 100 * 2
    pos.update(status="closed", closed_at=now, exit_reason=reason, left=0.0,
               pnl_usd=round(pos["realized_usd"] - fees, 2), fees_usd=round(fees, 2),
               ret_pct=round((pos["realized_usd"] - fees) / pos["value_usd"] * 100, 3) if pos["value_usd"] else 0.0)
    pos["events"].append({"t": now, "text": f"Closed ({reason}) at {price:.8g} • P/L {pos['pnl_usd']:+.2f}$"})


def step(pos, candles, now):
    """Advance one position with new 15m candles. Returns list of event texts."""
    ev = []
    last_seen = pos.get("last_candle", 0)
    start_from = max(last_seen, pos["opened_at"] * 1000)
    for c in [c for c in candles if c["open_time"] >= start_from and c["open_time"] > last_seen]:
        t = c["close_time"] / 1000
        if pos["status"] == "pending":
            if c["high"] >= pos["targets"][0] and c["low"] > pos["entry"]:
                pos.update(status="cancelled", closed_at=t, exit_reason="target reached before fill", pnl_usd=0.0, ret_pct=0.0)
                ev.append("⚪ Cancelled — price reached the target before your limit filled"); break
            if c["low"] <= pos["entry"]:
                pos["status"] = "open"; ev.append(f"✅ Limit filled at {pos['entry']:.8g}")
            elif t > pos["valid_until"]:
                pos.update(status="cancelled", closed_at=t, exit_reason="limit not filled", pnl_usd=0.0, ret_pct=0.0)
                ev.append("⚪ Cancelled — limit not filled in 12 hours"); break
            else:
                pos["last_candle"] = c["open_time"]; continue
        if pos.get("time_stop_at") and t >= pos["time_stop_at"]:
            _close(pos, c["open"], t, "time stop"); ev.append(pos["events"][-1]["text"]); break
        if c["low"] <= pos["sl"]:
            _close(pos, pos["sl"], t, "stop" if pos["stage"] == 0 else f"TP{pos['stage']} then entry"); ev.append(pos["events"][-1]["text"]); break
        legs = _legs(pos["targets"])
        while pos["stage"] < len(legs) and c["high"] >= legs[pos["stage"]][1]:
            w, lv = legs[pos["stage"]]
            pnl = w * pos["qty"] * (lv - pos["entry"])
            pos["realized_usd"] += pnl; pos["left"] -= w; pos["stage"] += 1
            txt = f"🎯 TP{pos['stage']} hit at {lv:.8g} • sold {int(w * 100)}% • {pnl:+.2f}$"
            if pos["stage"] == 1 and len(legs) > 1:
                pos["sl"] = pos["entry"]; txt += " • stop moved to entry (risk-free)"
            pos["events"].append({"t": t, "text": txt}); ev.append(txt)
        if pos["left"] <= 1e-9:
            _close(pos, legs[-1][1], t, f"TP{pos['stage']}"); ev.append(pos["events"][-1]["text"]); break
        pos["last_candle"] = c["open_time"]
    if candles and pos["status"] == "open":
        px = candles[-1]["close"]
        pos["last_price"] = px
        pos["open_pnl_usd"] = round(pos["realized_usd"] + pos["left"] * pos["qty"] * (px - pos["entry"]), 2)
    return ev


def update(acc, fetch_15m, now, notify=None):
    moved, messages = [], []
    for pos in list(acc["open"]):
        if pos["status"] not in ("open", "pending"):
            continue
        need = int((now - pos["opened_at"]) * 1000 / TF_MS) + 3
        try:
            candles = fetch_15m(pos["symbol"], min(1000, max(5, need)))
        except Exception:
            continue
        for e in step(pos, candles, now):
            messages.append((pos["symbol"], e))
        if pos["status"] in ("closed", "cancelled"):
            acc["open"].remove(pos); acc["closed"].insert(0, pos); moved.append(pos["id"])
    acc["closed"] = acc["closed"][:400]
    if moved or not acc["equity"] or now - acc["equity"][-1][0] > 3600:
        acc["equity"].append([now, round(balance(acc), 2)])
        acc["equity"] = acc["equity"][-1500:]
    if notify:
        for sym, e in messages:
            try:
                notify(f"💰 PAPER • {sym}\n{e}\nBalance: {balance(acc):.2f}$")
            except Exception:
                pass
    return moved


def summary(acc):
    closed = [p for p in acc["closed"] if p["status"] == "closed"]
    wins = [p for p in closed if p["pnl_usd"] > 0]; losses = [p for p in closed if p["pnl_usd"] < 0]
    gain = sum(p["pnl_usd"] for p in wins); loss = -sum(p["pnl_usd"] for p in losses)
    open_pnl = sum(p.get("open_pnl_usd", 0.0) for p in acc["open"] if p["status"] == "open")
    bal = balance(acc)
    return {"start_balance": acc["settings"]["start_balance"], "balance": round(bal, 2), "equity": round(bal + open_pnl, 2),
            "open_pnl_usd": round(open_pnl, 2), "realized_usd": round(realized(acc), 2), "trades": len(closed),
            "win_rate": round(len(wins) / len(closed), 3) if closed else None,
            "profit_factor": round(gain / loss, 2) if loss else None,
            "open_count": len([p for p in acc["open"] if p["status"] == "open"]),
            "pending_count": len([p for p in acc["open"] if p["status"] == "pending"])}


def open_from_signal(acc, sig, market_price, now):
    """Enter a logged scanner signal: its own trade plan if it has one, otherwise a stop
    `default_stop_pct` below the price and targets at 1R / 2R / 3R."""
    p = sig.get("plan") or {}
    tps = [x for x in (p.get("tp1"), p.get("tp2"), p.get("tp3")) if x]
    if p.get("stop") and tps:
        limit = any(k in str(p.get("entry_type", "")).upper() for k in ("LIMIT", "DIP"))
        if limit and market_price > float(p["entry"]):
            return open_position(acc, sig["symbol"], float(p["entry"]), float(p["stop"]), tps, now, source=sig["strategy"],
                                 kind="limit", note=f"signal {sig['tf']}")
        return open_position(acc, sig["symbol"], float(p["entry"]), float(p["stop"]), tps, now, source=sig["strategy"],
                             kind="market", note=f"signal {sig['tf']}", market_price=market_price, his_entry=float(p["entry"]))
    d = acc["settings"].get("default_stop_pct", 3.0) / 100
    stop = market_price * (1 - d); R = market_price - stop
    return open_position(acc, sig["symbol"], market_price, stop, [market_price + R, market_price + 2 * R, market_price + 3 * R], now,
                         source=sig["strategy"], kind="market", note=f"signal {sig['tf']} (default {d*100:.1f}% stop)", market_price=market_price)
