# Options Screener

Cash-secured put screener for income generation.

## Setup

Dependencies are managed via venv (already set up). No manual installation needed.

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

- Income via cash-secured puts
- 30-45 DTE, Friday expirations only
- Delta 0.20-0.30, >5% OTM, >2.5% return if expired
- Quality filters: D/E <1.5, positive FCF, price >200 EMA, IV 25-45%
- Exit at 50% profit target
