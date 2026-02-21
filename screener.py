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
    
    def _get_vix(self):
        """Check current VIX level."""
        try:
            vix = yf.Ticker("^VIX")
            return vix.history(period="1d")["Close"].iloc[-1]
        except Exception as e:
            print(f"⚠️  Could not fetch VIX: {e}")
            return None
    
    def _check_market_conditions(self):
        """Check if market conditions support options selling."""
        vix = self._get_vix()
        vix_max = self.config["market_conditions"]["vix_max"]
        
        if vix is None:
            return False, "VIX unavailable"
        
        if vix >= vix_max:
            return False, f"VIX too high ({vix:.1f} >= {vix_max})"
        
        return True, f"VIX: {vix:.1f} ✅"
    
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
            tickers_str = " ".join(symbols)
            data = yf.download(tickers_str, period="1d", progress=False, threads=True)
            return data["Close"]
        except Exception as e:
            print(f"⚠️  Batch price fetch failed: {e}")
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
        """Check if stock is within 5% of 52-week high."""
        try:
            ticker = yf.Ticker(symbol)
            hist = ticker.history(period="1y")
            ath = hist["High"].max()
            buffer = self.config["market_conditions"]["ath_buffer_percent"]
            threshold = ath * (1 - buffer / 100)
            return current_price >= threshold
        except:
            return False
    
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
        """Analyze put options for a given stock."""
        params = self.config["contract_params"]
        candidates = []
        
        for exp_date in exp_dates:
            # Check if Friday expiration
            if params["friday_only"] and not self._is_friday(exp_date):
                continue
            
            # Check DTE range
            dte = self._days_to_expiration(exp_date)
            if dte is None or dte < params["dte_min"] or dte > params["dte_max"]:
                continue
            
            try:
                # Get put options for this expiration
                opt_chain = ticker.option_chain(exp_date)
                puts = opt_chain.puts
                
                for _, put in puts.iterrows():
                    strike = put["strike"]
                    bid = put["bid"]
                    iv = put.get("impliedVolatility", 0)
                    
                    # Skip if missing critical data
                    if bid <= 0 or strike <= 0:
                        continue
                    
                    # Calculate delta (use yfinance if available, otherwise calculate)
                    delta = abs(put.get("delta", 0)) if "delta" in put and put.get("delta") else None
                    if delta is None and iv > 0:
                        delta = self._calculate_put_delta(current_price, strike, dte, iv)
                    
                    # Calculate OTM %
                    otm_pct = ((current_price - strike) / current_price) * 100
                    
                    # Check OTM constraint
                    if otm_pct < params["otm_min_percent"]:
                        continue
                    
                    # Calculate return if expired
                    return_pct = (bid / strike) * 100
                    
                    # Check return constraint
                    if return_pct < params["return_min_percent"]:
                        continue
                    
                    # Check delta constraint (if available)
                    if delta is not None:
                        if delta < params["delta_min"] or delta > params["delta_max"]:
                            continue
                    
                    # Add to candidates
                    candidates.append({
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
                        "current_price": current_price
                    })
            
            except Exception as e:
                # Silently skip errors for individual expirations
                continue
        
        return candidates
    
    def _filter_quality(self, symbol, current_price):
        """Apply quality filters to a stock."""
        filters = self.config["quality_filters"]
        
        # Check 200 EMA
        if filters["price_above_200ema"]:
            ema_200 = self._calculate_200ema(symbol)
            if ema_200 is None or current_price < ema_200:
                return False, "Below 200 EMA"
        
        # Check fundamentals
        fundamentals = self._get_fundamentals(symbol)
        if fundamentals is None:
            return False, "No fundamental data"
        
        # Debt/Equity check
        if filters.get("debt_equity_max"):
            de = fundamentals.get("debt_equity")
            if de is None or de > filters["debt_equity_max"]:
                return False, f"D/E too high ({de})"
        
        # FCF check
        if filters["fcf_positive"]:
            fcf = fundamentals.get("fcf")
            if fcf is None or fcf <= 0:
                return False, "Negative FCF"
        
        # Check if near ATH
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
                
                passed, result = self._filter_quality(symbol, current_price)
                
                if passed:
                    print(f"  ✅ {symbol} ({category}): Price ${current_price:.2f}")
                    passing_stocks.append({
                        "symbol": symbol,
                        "category": category,
                        "price": current_price,
                        "fundamentals": result
                    })
                else:
                    print(f"  ❌ {symbol}: {result}")
            
            except Exception as e:
                print(f"  ❌ {symbol}: {e}")
        
        print(f"\n✅ {len(passing_stocks)} stocks passed quality filters\n")
        
        # Step 4: Fetch options chains (with rate limiting)
        print("📈 Analyzing options chains...\n")
        
        all_candidates = []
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
            
            candidates = self._analyze_put_options(symbol, category, price, exp_dates, ticker)
            
            if candidates:
                all_candidates.extend(candidates)
                print(f"Found {len(candidates)} contracts")
            else:
                print("No contracts match criteria")
            
            # Rate limiting (skip for last item)
            if i < len(passing_stocks) - 1:
                time.sleep(rate_limit_delay)
        
        print(f"\n✅ Found {len(all_candidates)} total contracts\n")
        
        # Step 5: Apply constraints and select top 6
        selected = self._apply_constraints(all_candidates)
        
        # Step 6: Display results
        self._display_results(selected)
        
        return selected
    
    def _apply_constraints(self, candidates):
        """Apply diversity constraints and select top contracts."""
        if not candidates:
            return []
        
        constraints = self.config["constraints"]
        max_per_category = constraints["max_per_category"]
        max_per_week = constraints["max_per_week"]
        top_n = constraints["top_n"]
        
        # Sort by return % (descending)
        sorted_candidates = sorted(candidates, key=lambda x: x["return_pct"], reverse=True)
        
        selected = []
        category_counts = {}
        week_counts = {}
        used_symbols = set()
        
        for candidate in sorted_candidates:
            symbol = candidate["symbol"]
            category = candidate["category"]
            exp_date = candidate["expiration"]
            
            # Check if already used this symbol
            if symbol in used_symbols:
                continue
            
            # Check category limit
            if category_counts.get(category, 0) >= max_per_category:
                continue
            
            # Check week limit
            if week_counts.get(exp_date, 0) >= max_per_week:
                continue
            
            # Add to selected
            selected.append(candidate)
            used_symbols.add(symbol)
            category_counts[category] = category_counts.get(category, 0) + 1
            week_counts[exp_date] = week_counts.get(exp_date, 0) + 1
            
            # Stop when we have enough
            if len(selected) >= top_n:
                break
        
        return selected
    
    def _display_results(self, contracts):
        """Display selected contracts in table format."""
        if not contracts:
            print("❌ No contracts match all criteria\n")
            return
        
        # Sort by return % descending before displaying
        contracts = sorted(contracts, key=lambda x: x["return_pct"], reverse=True)
        
        print(f"🎯 TOP {len(contracts)} CONTRACTS\n")
        
        # Header
        print(f"{'Ticker':<6} {'Cat':<8} {'Exp':<12} {'DTE':<5} {'Strike':<8} {'Bid':<7} {'Delta':<7} {'OTM%':<7} {'Return%':<8} {'IV%':<6}")
        print("=" * 85)
        
        # Rows
        for c in contracts:
            delta_str = f"{c['delta']:.2f}" if c['delta'] else "N/A"
            iv_str = f"{c['iv']:.0f}" if c['iv'] else "N/A"
            
            print(f"{c['symbol']:<6} {c['category']:<8} {c['expiration']:<12} "
                  f"{c['dte']:<5} ${c['strike']:<7.2f} ${c['bid']:<6.2f} "
                  f"{delta_str:<7} {c['otm_pct']:<6.1f}% {c['return_pct']:<7.2f}% {iv_str:<6}")
        
        print()
        
        # Category breakdown
        category_counts = {}
        for c in contracts:
            cat = c["category"]
            category_counts[cat] = category_counts.get(cat, 0) + 1
        
        print("Category breakdown:", ", ".join([f"{k}: {v}" for k, v in category_counts.items()]))
        print()
    
    def run_summary(self):
        """Run high-level environment check for weekly cron."""
        vix = self._get_vix()
        vix_max = self.config["market_conditions"]["vix_max"]
        
        all_tickers = self._get_all_tickers()
        symbols = [t["symbol"] for t in all_tickers]
        prices = self._batch_fetch_prices(symbols)
        
        if prices is None:
            return "❌ Could not fetch market data"
        
        # Quick quality check count
        passing_count = 0
        for ticker_info in all_tickers:
            symbol = ticker_info["symbol"]
            try:
                current_price = prices[symbol].iloc[-1] if symbol in prices else None
                if current_price:
                    passed, _ = self._filter_quality(symbol, current_price)
                    if passed:
                        passing_count += 1
            except:
                pass
        
        summary = f"""**OPTIONS ENVIRONMENT CHECK**

**VIX:** {vix:.1f} {'✅' if vix < vix_max else '⚠️'} ({'premiums available' if vix < vix_max else 'too high, wait'})
**Passing stocks:** {passing_count}/{len(symbols)} (quality filters)

Run `python3 ~/clawd/options-screener/screener.py` for full analysis.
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
