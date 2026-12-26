# Trade-HHJ — Multi-Strategy Spot Scanner

This build contains the preserved strategy scanners plus the separate KDRX V1 matcher. The scanner is decision-support only and never places real orders.

## Strategies

1. **EMA200 Cross** — previous closed candle close <= its EMA200, and the latest closed candle close > its EMA200. This cross is the signal by itself; RSI, MACD, volume, liquidity, score, MTF and divergence do not gate it.
2. **RSI Regular Bullish Divergence + EMA200** — long-only regular bullish RSI divergence with the EMA200 trend filter and confirmed 5-candle pivot interpretation.
3. **5m VWAP + RSI Bullish Divergence + 15m EMA200** — 5m execution, 15m EMA200 trend filter, bullish RSI divergence near session VWAP.
4. **Bollinger Band Pullback + EMA200** — price above EMA200, close below the lower Bollinger Band, then close back inside the lower band.
5. **Kijun-sen + SSL Channel** — price above Kijun 26, bullish SSL cross confirmed on candle close, with the red SSL line available as the trailing stop after +2R.

Short setups are excluded. No automatic trading is included.

## Core behavior

- Uses the **242-symbol `coins.txt`** supplied with the project.
- Binance **Spot** public market data only.
- Closed candles are used for signal confirmation.
- Supported timeframes: 5m / 15m / 1h / 4h / 1d.
- Browser-driven batches prevent the full universe from being scanned in one Vercel invocation.
- Optional browser auto-scan every 60 seconds while the page is open. No server cron is used.
- Website alerts are generated for full strategy setups.
- Telegram sending remains optional and controlled by the existing Telegram environment variables and website toggle.
- Informational context metrics do not replace the individual strategy rules.
- TradingView and Binance links are included in result details.
- Paper trades can use the existing Upstash configuration; no real trading API is included.

## Existing environment configuration

The existing configuration was intentionally preserved. In particular, this build does **not** replace, regenerate, or hard-code the existing:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `TELEGRAM_ENABLED_DEFAULT`
- `UPSTASH_REDIS_REST_URL`
- `UPSTASH_REDIS_REST_TOKEN`
- `SCAN_SECRET`
- existing scanner threshold environment variables

The scanner reads those values from the deployment environment exactly as before.

## Coin universe

`coins.txt` is treated as the **user-provided coin universe**. The software does not independently certify assets as halal and does not add coins automatically.

## Deployment

Deploy the project as a fresh version of this folder. After deployment, open the site and verify that the strategy selector contains exactly:

- EMA200 Cross
- RSI Divergence + EMA200
- 5m VWAP + RSI Divergence + 15m EMA200
- Bollinger Pullback + EMA200
- Kijun-sen + SSL Channel


## Private Two-Green Strategy

Added `TWO_GREEN` as a separate strategy module. It scans the user-provided coin universe using closed Binance Spot candles.

- Indicator 1: Trend Speed Analyzer (Zeiierman)
- Indicator 2: Adaptive Trend Expansion Bands (BigBeluga)
- Signal: both indicators green on the latest closed candle.
- Non-signal states are retained and shown as `TREND SPEED ONLY`, `EXPANSION BANDS ONLY`, or `NEITHER GREEN`.
- No Pump/Dump logic is used by this strategy.
- Auto scan remains browser/client driven at 60 seconds.
- Telegram is optional.

## Two-Green ordering and fresh transition
For `TWO_GREEN`, the scanner records the latest closed candle on which a coin **changed into BOTH GREEN** (previous closed candle was not BOTH GREEN; current closed candle is BOTH GREEN). Results are ordered by that transition time: newest transition first, oldest transition last. Coins that have never reached BOTH GREEN in the loaded history are placed after transitioned coins.

A coin that remains BOTH GREEN does not get a new timestamp on every scan; it keeps the original transition candle. A website/Telegram signal is emitted only for a newly detected transition on the latest closed candle.

Daily (`1d`) scanning is supported.


## KDRX historical context panel (added 2026-10-17)

The scanner now attaches a separate `kdrx_context` object to each standard strategy result. It describes EMA50/EMA200 trend alignment, price at/below EMA20, RSI 45–55, price 0–3% above EMA200, EMA gaps, support/resistance distance, and relative-volume state. The dashboard displays these values in the result detail view.

This is descriptive metadata only. It does **not** change the existing strategy signal conditions, context score, result ordering, or Telegram alert behavior. The live panel does not yet compute a fresh BTC/MTF context for every symbol; those fields remain part of the historical-analysis layer until separately implemented and validated.

## Historical KDRX pattern analyzer

Run `python kdrx_pattern_analyzer.py kdrx_feature_audit_v2.csv --out kdrx_analysis`. It writes outcome comparisons by timeframe, indicator-bucket distributions, selected KDRX-style combinations, and a data-quality report. TP1/TP2/TP3 are grouped as TP for the headline rate while their original labels remain in the input; SL, TIME and EXPIRED are reported separately. This is exploratory pattern analysis, not a trading recommendation.


## KDRX V1 — Pullback Match (new independent strategy)

KDRX V1 is a separate exploratory matcher based on the previously reviewed historical patterns. It does not alter any existing strategy rules. It evaluates five equally weighted conditions on closed candles:

1. EMA50 > EMA200.
2. Price > EMA50 and EMA200.
3. Price <= EMA20.
4. RSI(14) is 45–55.
5. Price is 0–3% above EMA200.

Each available condition contributes 20 points out of 100. Results are grouped from 5/5 down to 0/5, including partial matches. If indicator data is unavailable, that condition is marked unavailable and the score is marked incomplete rather than treating it as a failure. A score measures condition matching only; it is not a probability of profit. KDRX uses its own selected timeframe and a 15-minute browser auto-scan interval while enabled. Browser local storage preserves the current comparison state and event history on that browser. The first scan establishes a baseline; alerts begin on subsequent changes. KDRX website alerts and its Telegram toggle are independent of the other strategy alert behavior.

The existing strategy engines and their alert paths were left unchanged. The original user-provided `coins.txt` universe is reused; no coins are automatically added. Binance Spot public data only; no live order placement.


## KDRX V2 — Trend Pullback + Trade Plan (added 2026-12-17)

Separate strategy (`kdrx_v2.py`). KDRX V1 and all other strategies are unchanged.

Five conditions, 20 points each, closed candles only. Signal = 5/5.
The trend is checked on the next timeframe up (5m→15m, 15m→1h, 1h→4h, 4h→1d, 1d→1w).

1. Higher-TF close above higher-TF EMA50
2. Higher-TF EMA50 rising (vs 5 closed candles ago)
3. Higher-TF close at most 5% above EMA50 (not stretched)
4. Higher-TF ADX(14) ≤ 30
5. 1.7 × ATR(14) ≤ 4% of price on the scan timeframe (calm coin)

Every result carries a `trade_plan`: entry (BUY NOW if the higher TF is >3% above EMA50,
otherwise a limit at close − 0.5 × ATR), stop (entry − 1.7 × ATR, at least 2.5% below entry),
TP1 (20-candle resistance or 1R), TP2 (2R), TP3 (3R), position size for `KDRX_V2_RISK_PCT`
(default 1%) account risk, and a time stop (15m 48h, 1h 96h, 4h 168h).
Telegram alerts for KDRX V2 include the full plan.

Backtest (this code run on historical KDRX signals, Sep–Dec 2026): 325 trades, 64% win rate,
profit factor 1.69 (older trades 1.89, newer 1.50). Tested on 15m, 1h and 4h only.
Scanner only — never places orders.


## Server Auto Scan (alerts with the browser closed)

Controlled from the website's **Server Auto Scan** panel: ON/OFF switch, Telegram on/off,
and a grid to tick any strategy × timeframe. Settings are saved in Upstash.

An external timer must call `/api/auto-scan` every 2 minutes (e.g. a free cron-job.org job;
add `?secret=<SCAN_SECRET>` if you set one). Each call scans the next batch of coins for all
selected jobs (fewer coins per call when more is selected) and sends a Telegram alert only
when a coin newly becomes a signal. Status: `/api/auto-scan/status`.


## KDRX V3, KDRX Clone and the forward-test tracker (added 2026-12-25)

- **KDRX V3 — ICT Sweep + FVG (paper)** (`kdrx_v3.py`): liquidity sweep below a swing low -> close above the
  last swing high (structure shift) -> limit order at the fair value gap midpoint; stop under the sweep;
  target the next swing high. Backtest 78 coins, 4h, with fees: train (Jul 2025-Jun 2026) PF 1.49,
  untouched test (Jul-Dec 2026) PF 1.08 -> not proven.
- **KDRX Clone (paper)** (`kdrx_clone.py`): KDRX's rules rebuilt from his record (82% same decisions).
  Backtest after fees: PF 0.84 (1h) / 0.94 (4h) -> losing; kept for comparison.
- **Tracker** (`tracker.py`, `/api/tracker`, Results panel): every new signal with a trade plan from the
  Server Auto Scan is followed on real Binance candles (fill/cancel, stop, targets, time stop, 0.1% fee +
  0.05% slippage per side). Pass rules: >= 60 closed trades, PF >= 1.3, profitable in every month with
  >= 15 trades, still profitable without the best 2 coins. Paper only until a strategy passes.
- Existing strategies are unchanged. Tick KDRX V3 (4h, 1h) and KDRX Clone in Server Auto Scan to track them.

## Always-on upgrades (2026-12-26) — strategy logic unchanged
- **New interface**: tabs (Live signals, Scanner, Auto Scan, Results, Paper trades, Help); Live page reads
  the server's latest results (`/api/live`), no browser scanning needed.
- **KDRX real signals**: every 30 min the server reads https://kdrx.online/vr.json and tracks each of KDRX's
  published VIP trades at the price you could really get (next candle open), next to his claimed result.
- **Trade-management Telegram alerts** from the tracker: limit filled, TP1 (sell half, stop to entry), TP2,
  TP3, stopped, time stop, cancelled; **weekly summary** every Sunday from 18:00 UTC.
- **Market mood** banner: % of tradeable coins above their daily EMA200/EMA50 (`/api/market-mood`), saved with
  every tracked signal for later analysis.
- **No double Telegram**: browser scans skip alerts the server auto scan already sends.
- **ADMIN_PASSWORD** (optional Vercel env var): protects settings, Telegram switch and paper trades.
- Removed the failing GitHub Actions schedule (cron-job.org calls `/api/auto-scan` every minute).

## 💰 Paper account (2026-12-26)
Pretend money on real Binance prices, with you in control (`paper.py`, `/api/paper*`, Paper account tab):
- **Paste a KDRX Telegram post** (Arabic or English): coin, entry, targets and stop are read automatically;
  buy now at the market (his stop/target distances kept) or put a limit order at his price.
- **Your own trade**: coin, optional limit entry, stop, 1–3 targets. **Paper trade** button on any scanner signal.
- **Close or cancel** any position yourself at the current price.
- Size: risk `risk_pct` of the balance (default 1% of $1,000); 3 targets -> 50/30/20 with stop to entry after TP1;
  fees 0.1% + 0.05% slippage per side; checked on 15m candles every minute by the server.
- Optional **auto-open** for KDRX V2 / V3 / Clone / Pump signals; Telegram messages in $ for every step.

## 📜 Signal history + Enter / Skip (2026-12-26)
- Every new signal from the server auto scan (all strategies) is logged (`signals_log.py`, `/api/signals`)
  with the price after 1h / 4h / 24h and the best rise / worst dip within 24h — entered or not.
- **You choose**: press **💰 Enter** or **Skip** in the Signals tab, or tap the buttons under the Telegram alert
  (connect once with "🔔 Connect Telegram buttons", which sets the bot's webhook to `/api/telegram/webhook`).
- Enter opens a paper trade at the current price with the signal's own stop/targets; signals without a plan get a
  default stop (`default_stop_pct`, 3%) and targets at 1R / 2R / 3R. The paper trade's result in $ is shown next to it.
