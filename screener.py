#!/usr/bin/env python3
"""
Cash-Secured Put Options Screener
Filters stocks and options contracts based on quality metrics and return potential.
"""

import json
import sys
import time
import math
from datetime import datetime, timedelta
from pathlib import Path

try:
    import yfinance as yf
    import pandas as pd
    from scipy.stats import norm
except ImportError:
    print("Missing dependencies. Install with:")
    print("  pip3 install yfinance pandas scipy")
    sys.exit(1)


class OptionsScreener:
    def __init__(self, config_path="config.json", watchlist_path="watchlist.json"):
        self.config = self._load_json(config_path)
        self.watchlist = self._load_json(watchlist_path)
        self.results = []
        
    def _load_json(self, path):
        with open(Path(__file__).parent / path) as f:
            return json.load(f)
    
    def _fetch_with_retry(self, fetch_fn, max_retries=3, delay=2):
        """Fetch data with retry logic for transient failures."""
        for attempt in range(max_retries):
            try:
                return fetch_fn()
            except Exception as e:
                if attempt < max_retries - 1:
                    time.sleep(delay * (attempt + 1))  # Exponential backoff
                    continue
                raise e
        return None
    
    def _get_vix(self):
        """Check current VIX level."""
        try:
            def fetch_vix():
                vix = yf.Ticker("^VIX")
                return vix.history(period="1d")["Close"].iloc[-1]
            return self._fetch_with_retry(fetch_vix)
        except Exception as e:
            print(f"⚠️  Could not fetch VIX after retries: {e}")
            return None
    
    def _check_market_conditions(self):
        """Check if market conditions support options selling."""
        vix = self._get_vix()
        vix_min = self.config["market_conditions"]["vix_min"]
        vix_max = self.config["market_conditions"]["vix_max"]

        if vix is None:
            return False, "VIX unavailable"

        if vix <= vix_min:
            return False, f"VIX too low ({vix:.1f} ≤ {vix_min}) — premiums not worth selling"

        if vix >= vix_max:
            return False, f"VIX too high ({vix:.1f} ≥ {vix_max}) — market stressed, avoid selling puts"

        return True, f"VIX: {vix:.1f} ✅ (in {vix_min}–{vix_max} range)"
    
    def _get_all_tickers(self):
        """Flatten watchlist into single list with category tags."""
        tickers = []
        for category, symbols in self.watchlist.items():
            for symbol in symbols:
                tickers.append({"symbol": symbol, "category": category})
        return tickers
    
    def _batch_fetch_prices(self, symbols):
        """Fetch current prices for all symbols in one call."""
        try:
            def fetch_prices():
                tickers_str = " ".join(symbols)
                data = yf.download(tickers_str, period="1d", progress=False, threads=True)
                return data["Close"]
            return self._fetch_with_retry(fetch_prices)
        except Exception as e:
            print(f"⚠️  Batch price fetch failed after retries: {e}")
            return None
    
    def _calculate_200ema(self, symbol):
        """Calculate 200-day EMA."""
        try:
            ticker = yf.Ticker(symbol)
            hist = ticker.history(period="1y")
            if len(hist) < 200:
                return None
            ema_200 = hist["Close"].ewm(span=200, adjust=False).mean().iloc[-1]
            return ema_200
        except:
            return None
    
    def _get_fundamentals(self, symbol):
        """Fetch fundamental data (D/E, FCF)."""
        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info
            
            # Debt to Equity
            debt_equity = info.get("debtToEquity")
            if debt_equity:
                debt_equity = debt_equity / 100  # Yahoo returns as percentage
            
            # Free Cash Flow
            fcf = info.get("freeCashflow")
            
            return {
                "debt_equity": debt_equity,
                "fcf": fcf,
                "market_cap": info.get("marketCap"),
                "sector": info.get("sector", "Unknown")
            }
        except:
            return None
    
    def _is_near_ath(self, symbol, current_price):
        """Check if stock is within the ATH buffer of its 52-week high."""
        try:
            ticker = yf.Ticker(symbol)
            hist = ticker.history(period="1y")
            ath = hist["High"].max()
            buffer = self.config["quality_filters"]["ath_buffer_percent"]
            threshold = ath * (1 - buffer / 100)
            return current_price >= threshold
        except:
            return False

    def _earnings_within(self, symbol, start, end):
        """Return next earnings date (datetime) if one falls in [start, end], else None."""
        try:
            ticker = yf.Ticker(symbol)
            dates = ticker.get_earnings_dates(limit=8)
            if dates is None or dates.empty:
                return None
            for idx in dates.index:
                try:
                    d = idx.to_pydatetime().replace(tzinfo=None)
                except Exception:
                    continue
                if start <= d <= end:
                    return d
            return None
        except Exception:
            return None
    
    def _get_options_chain(self, symbol):
        """Fetch options chain for a symbol."""
        try:
            ticker = yf.Ticker(symbol)
            if not ticker.options:
                return None, None
            return ticker.options, ticker
        except Exception as e:
            print(f"⚠️  {symbol}: Could not fetch options chain: {e}")
            return None, None
    
    def _is_friday(self, date_str):
        """Check if expiration date is a Friday."""
        try:
            date = datetime.strptime(date_str, "%Y-%m-%d")
            return date.weekday() == 4  # Friday = 4
        except:
            return False
    
    def _days_to_expiration(self, exp_date_str):
        """Calculate days to expiration."""
        try:
            exp_date = datetime.strptime(exp_date_str, "%Y-%m-%d")
            today = datetime.now()
            return (exp_date - today).days
        except:
            return None
    
    def _calculate_put_delta(self, stock_price, strike, dte, iv, risk_free_rate=0.045):
        """Calculate put delta using Black-Scholes formula."""
        try:
            if dte <= 0 or iv <= 0:
                return None
            
            T = dte / 365.0  # Time to expiration in years
            
            d1 = (math.log(stock_price / strike) + (risk_free_rate + 0.5 * iv ** 2) * T) / (iv * math.sqrt(T))
            
            # Put delta = N(d1) - 1
            put_delta = norm.cdf(d1) - 1
            
            return abs(put_delta)  # Return absolute value
        except:
            return None
    
    def _analyze_put_options(self, symbol, category, current_price, exp_dates, ticker):
        """Analyze put options for a given stock.

        Returns (candidates, near_misses). A near-miss is a contract that
        passes all preconditions (Friday, DTE, bid/strike > 0) but fails
        exactly one of: OTM, return, delta, IV.
        """
        params = self.config["contract_params"]
        quality = self.config["quality_filters"]
        iv_min = quality["iv_min_percent"] / 100
        iv_max = quality["iv_max_percent"] / 100
        candidates = []
        near_misses = []

        for exp_date in exp_dates:
            if params["friday_only"] and not self._is_friday(exp_date):
                continue

            dte = self._days_to_expiration(exp_date)
            if dte is None or dte < params["dte_min"] or dte > params["dte_max"]:
                continue

            try:
                opt_chain = ticker.option_chain(exp_date)
                puts = opt_chain.puts

                for _, put in puts.iterrows():
                    strike = put["strike"]
                    bid = put["bid"]
                    iv = put.get("impliedVolatility", 0)

                    if bid <= 0 or strike <= 0:
                        continue

                    delta = abs(put.get("delta", 0)) if "delta" in put and put.get("delta") else None
                    if delta is None and iv > 0:
                        delta = self._calculate_put_delta(current_price, strike, dte, iv)

                    otm_pct = ((current_price - strike) / current_price) * 100
                    return_pct = (bid / strike) * 100

                    fails = []
                    if otm_pct < params["otm_min_percent"]:
                        fails.append(f"OTM {otm_pct:.1f}% < {params['otm_min_percent']}%")
                    if return_pct < params["return_min_percent"]:
                        fails.append(f"Return {return_pct:.2f}% < {params['return_min_percent']}%")
                    if delta is not None and (delta < params["delta_min"] or delta > params["delta_max"]):
                        fails.append(f"Δ {delta:.2f} outside [{params['delta_min']:.2f}, {params['delta_max']:.2f}]")
                    if iv and (iv < iv_min or iv > iv_max):
                        fails.append(f"IV {iv*100:.0f}% outside [{quality['iv_min_percent']}%, {quality['iv_max_percent']}%]")

                    earnings_warn = None
                    if self.config["contract_params"].get("earnings_warn"):
                        ed = self._earnings_within(symbol, datetime.now(), datetime.strptime(exp_date, "%Y-%m-%d"))
                        if ed:
                            earnings_warn = ed.strftime("%Y-%m-%d")

                    record = {
                        "symbol": symbol,
                        "category": category,
                        "expiration": exp_date,
                        "dte": dte,
                        "strike": strike,
                        "bid": bid,
                        "delta": delta,
                        "otm_pct": otm_pct,
                        "return_pct": return_pct,
                        "iv": iv * 100 if iv else None,
                        "current_price": current_price,
                        "earnings_warn": earnings_warn,
                    }

                    if not fails:
                        candidates.append(record)
                    elif len(fails) == 1:
                        near_misses.append({**record, "fail_reason": fails[0]})

            except Exception:
                continue

        return candidates, near_misses
    
    def _filter_quality(self, symbol, current_price, category=None):
        """Apply quality filters to a stock."""
        filters = self.config["quality_filters"]

        if filters["price_above_200ema"]:
            ema_200 = self._calculate_200ema(symbol)
            if ema_200 is None or current_price < ema_200:
                return False, "Below 200 EMA"

        fundamentals = self._get_fundamentals(symbol)
        if fundamentals is None:
            return False, "No fundamental data"

        if filters.get("debt_equity_max"):
            exempt_cats = filters.get("debt_equity_exempt_categories", [])
            exempt_syms = filters.get("debt_equity_exempt_symbols", [])
            if category not in exempt_cats and symbol not in exempt_syms:
                de = fundamentals.get("debt_equity")
                if de is None or de > filters["debt_equity_max"]:
                    return False, f"D/E too high ({de})"

        if self._is_near_ath(symbol, current_price):
            return False, "Near ATH"

        return True, fundamentals
    
    def run_full_screen(self):
        """Run complete screening process."""
        print("🔍 OPTIONS SCREENER\n")
        
        # Step 1: Market conditions
        ok, msg = self._check_market_conditions()
        print(f"Market Conditions: {msg}")
        if not ok:
            print("❌ Market conditions not favorable. Exiting.\n")
            return []
        
        print()
        
        # Step 2: Batch fetch prices
        all_tickers = self._get_all_tickers()
        symbols = [t["symbol"] for t in all_tickers]
        
        print(f"📊 Fetching prices for {len(symbols)} stocks...")
        prices = self._batch_fetch_prices(symbols)
        
        if prices is None:
            print("❌ Could not fetch prices. Exiting.\n")
            return []
        
        print()
        
        # Step 3: Quality filter
        passing_stocks = []
        print("🔬 Applying quality filters...\n")
        
        for ticker_info in all_tickers:
            symbol = ticker_info["symbol"]
            category = ticker_info["category"]
            
            try:
                current_price = prices[symbol].iloc[-1] if symbol in prices else None
                if current_price is None:
                    print(f"  {symbol}: No price data")
                    continue
                
                passed, result = self._filter_quality(symbol, current_price, category)
                
                if passed:
                    fcf = result.get("fcf")
                    fcf_warn = fcf is None or fcf <= 0
                    fcf_tag = "  ⚠ FCF" if fcf_warn else ""
                    print(f"  ✅ {symbol} ({category}): Price ${current_price:.2f}{fcf_tag}")
                    passing_stocks.append({
                        "symbol": symbol,
                        "category": category,
                        "price": current_price,
                        "fundamentals": result,
                        "fcf_warn": fcf_warn,
                    })
                else:
                    print(f"  ❌ {symbol}: {result}")
            
            except Exception as e:
                print(f"  ❌ {symbol}: {e}")
        
        print(f"\n✅ {len(passing_stocks)} stocks passed quality filters\n")
        
        # Step 4: Fetch options chains (with rate limiting)
        print("📈 Analyzing options chains...\n")
        
        all_candidates = []
        all_near_misses = []
        rate_limit_delay = self.config["api"]["rate_limit_delay_seconds"]

        for i, stock in enumerate(passing_stocks):
            symbol = stock["symbol"]
            category = stock["category"]
            price = stock["price"]

            print(f"  [{i+1}/{len(passing_stocks)}] {symbol}...", end=" ", flush=True)

            exp_dates, ticker = self._get_options_chain(symbol)

            if exp_dates is None:
                print("No options data")
                continue

            candidates, near_misses = self._analyze_put_options(symbol, category, price, exp_dates, ticker)

            if stock.get("fcf_warn"):
                for c in candidates:
                    c["fcf_warn"] = True
                for c in near_misses:
                    c["fcf_warn"] = True

            all_candidates.extend(candidates)
            all_near_misses.extend(near_misses)
            print(f"{len(candidates)} passing, {len(near_misses)} near-miss")

            if i < len(passing_stocks) - 1:
                time.sleep(rate_limit_delay)

        print(f"\n✅ {len(all_candidates)} passing contracts, {len(all_near_misses)} near-misses\n")

        all_candidates.sort(key=lambda x: x["return_pct"], reverse=True)
        all_near_misses.sort(key=lambda x: x["return_pct"], reverse=True)
        near_miss_limit = self.config.get("output", {}).get("near_misses_count", 5)
        top_near_misses = all_near_misses[:near_miss_limit]

        self._display_results(all_candidates, top_near_misses)

        return all_candidates
    
    def _display_results(self, contracts, near_misses):
        """Display passing contracts and near-misses in table format."""
        print(f"🎯 PASSING CONTRACTS ({len(contracts)})\n")

        if not contracts:
            print("❌ No contracts match all criteria\n")
        else:
            print(f"{'Ticker':<6} {'Cat':<8} {'Exp':<12} {'DTE':<5} {'Strike':<8} {'Bid':<7} {'Delta':<7} {'OTM%':<7} {'Return%':<8} {'IV%':<6} {'Warn':<12}")
            print("=" * 97)
            for c in contracts:
                delta_str = f"{c['delta']:.2f}" if c['delta'] else "N/A"
                iv_str = f"{c['iv']:.0f}" if c['iv'] else "N/A"
                warns = []
                if c.get('earnings_warn'):
                    warns.append(f"ER {c['earnings_warn']}")
                if c.get('fcf_warn'):
                    warns.append("FCF")
                warn_str = "⚠ " + ", ".join(warns) if warns else ""
                print(f"{c['symbol']:<6} {c['category']:<8} {c['expiration']:<12} "
                      f"{c['dte']:<5} ${c['strike']:<7.2f} ${c['bid']:<6.2f} "
                      f"{delta_str:<7} {c['otm_pct']:<6.1f}% {c['return_pct']:<7.2f}% {iv_str:<6} {warn_str:<20}")

            er_warned = [c for c in contracts if c.get("earnings_warn")]
            if er_warned:
                print()
                print("⚠  Earnings during contract DTE (not filtered — review before selling):")
                for c in er_warned:
                    print(f"   {c['symbol']} exp {c['expiration']} — earnings {c['earnings_warn']}")

            fcf_symbols = sorted({c['symbol'] for c in contracts if c.get('fcf_warn')})
            if fcf_symbols:
                print()
                print("⚠  Negative or missing FCF (not filtered — review before selling):")
                print(f"   {', '.join(fcf_symbols)}")

            category_counts = {}
            for c in contracts:
                cat = c["category"]
                category_counts[cat] = category_counts.get(cat, 0) + 1
            print()
            print("Category breakdown:", ", ".join([f"{k}: {v}" for k, v in category_counts.items()]))

        print()
        print(f"🔍 NEAR-MISSES ({len(near_misses)})\n")

        if not near_misses:
            print("(none)\n")
            return

        print(f"{'Ticker':<6} {'Exp':<12} {'DTE':<5} {'Strike':<8} {'Bid':<7} {'Why it failed':<50}")
        print("=" * 92)
        for c in near_misses:
            print(f"{c['symbol']:<6} {c['expiration']:<12} {c['dte']:<5} "
                  f"${c['strike']:<7.2f} ${c['bid']:<6.2f} {c['fail_reason']:<50}")
        print()
    
    def run_summary(self):
        """Run high-level environment check for weekly cron."""
        vix = self._get_vix()
        vix_min = self.config["market_conditions"]["vix_min"]
        vix_max = self.config["market_conditions"]["vix_max"]

        all_tickers = self._get_all_tickers()
        symbols = [t["symbol"] for t in all_tickers]
        prices = self._batch_fetch_prices(symbols)

        if prices is None:
            return "❌ Could not fetch market data"

        passing_count = 0
        for ticker_info in all_tickers:
            symbol = ticker_info["symbol"]
            category = ticker_info["category"]
            try:
                current_price = prices[symbol].iloc[-1] if symbol in prices else None
                if current_price:
                    passed, _ = self._filter_quality(symbol, current_price, category)
                    if passed:
                        passing_count += 1
            except:
                pass

        if vix is None:
            vix_line = "**VIX:** unavailable ⚠️"
        elif vix <= vix_min:
            vix_line = f"**VIX:** {vix:.1f} ⚠️ (too low — ≤ {vix_min}, wait for IV to pick up)"
        elif vix >= vix_max:
            vix_line = f"**VIX:** {vix:.1f} ⚠️ (too high — ≥ {vix_max}, market stressed)"
        else:
            vix_line = f"**VIX:** {vix:.1f} ✅ (in {vix_min}–{vix_max} range — premiums available)"

        summary = f"""**OPTIONS ENVIRONMENT CHECK**

{vix_line}
**Passing stocks:** {passing_count}/{len(symbols)} (quality filters)

Run `./options-screener/run.sh` for full analysis.
"""
        return summary


def main():
    screener = OptionsScreener()
    
    # Check for --summary flag
    if "--summary" in sys.argv:
        print(screener.run_summary())
    else:
        screener.run_full_screen()


if __name__ == "__main__":
    main()
