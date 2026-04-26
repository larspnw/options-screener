# Options Screener

Cash-secured put screener for income generation.

## Setup

Dependencies live in the parent project's `requirements.txt` (`yfinance`, `pandas`, `scipy`). Install once from the repo root:

```bash
pip install -r requirements.txt
```

## Usage

**On-demand (full analysis):**
```bash
./run.sh
```

**Weekly summary (high-level environment check):**
```bash
./run.sh --summary
```

## Configuration

- `watchlist.json` - Stock symbols by category
- `config.json` - Filter parameters and thresholds

## Strategy

Cash-secured put wheel — sell puts on quality names when IV is paying.

**Market gate (short-circuits):** `15 < VIX < 30`. Below: premiums not worth selling. Above: market stressed, avoid.

**Watchlist (38 tickers across cosmetic categories):** see `watchlist.json`.

**Quality filters (per stock, in order; any failure is reported):**
- Price ≥ 200-day EMA (true EMA, span=200)
- D/E ≤ 1.5 — skipped for `finance` category and for `QQQ`/`SPY` (D/E is meaningless for banks and ETFs); see `debt_equity_exempt_*` in `config.json`
- Not within 5% of 52-week high (price ≥ 0.95 × ATH fails)

**Flags (not filters):**
- Negative/missing FCF → stock annotated with `⚠ FCF`, carried onto every contract
- Earnings during a contract's DTE window → contract annotated with `⚠ ER <date>`

**Per-contract filters (for each Friday expiration):**
- 30 ≤ DTE ≤ 45
- bid > 0, strike > 0
- 25% ≤ IV ≤ 55%
- OTM ≥ 5%
- Return (bid / strike, collateral basis) ≥ 2.5%
- 0.20 ≤ |Δ| ≤ 0.30 — Black-Scholes put delta, 4.5% risk-free rate

**Output:**
- Passing contracts, unbounded, sorted by return % desc
- Top 5 near-misses — contracts passing all preconditions but failing exactly one of OTM / return / delta / IV, with per-contract fail reason (configurable via `output.near_misses_count`)

**Exit:** 50% profit target.

### Spec interpretations

- **"Return ≥ 2.5%"** → `bid / strike` (return on cash-secured collateral), not `bid / (strike − bid)`
- **"Earnings within DTE"** → flag if earnings falls within a specific contract's DTE window (per-contract, not per-stock)
- **"Not within 5% of 52-week high"** → `price ≥ 0.95 × 52w_high` fails (strict on the 5% line)
- **"200-day EMA"** → true EMA (`ewm(span=200)`), not SMA
