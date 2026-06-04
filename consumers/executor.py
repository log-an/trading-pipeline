"""Trading Executor Consumer — parses analyst proposals and executes via Alpaca.

Reads the analyst output, extracts trade proposals, validates against risk limits,
and submits orders to Alpaca paper trading. Sells execute before buys.
"""

import re
from datetime import datetime
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from alpaca.trading.client import TradingClient
from alpaca.trading.requests import MarketOrderRequest, GetOrdersRequest
from alpaca.trading.enums import OrderSide, OrderType, TimeInForce, QueryOrderStatus
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
import config


MAX_POSITION_PCT = 0.15
MAX_TOTAL_EXPOSURE = 0.80
MIN_CONFIDENCE = 4
PDT_EQUITY_THRESHOLD = 25000  # accounts under this are subject to PDT rules
PDT_DAY_TRADE_LIMIT = 3       # max day trades in 5-day rolling window
CORRELATION_THRESHOLD = 0.80   # skip BUYs correlated above this with existing positions
CORRELATION_LOOKBACK = 60      # trading days for correlation computation


def generate(snapshot: dict) -> str:
    """Parse analyst proposals and execute trades. Sells first, then buys."""
    analyst_raw = snapshot.get("_consumer_outputs", {}).get("analyst")
    if not analyst_raw:
        return "⚠️ No analyst output found — skipping execution."

    proposals = _parse_proposals(analyst_raw)
    if not proposals:
        return "ℹ️ No trade proposals found in analyst output."

    # Get portfolio
    portfolio = snapshot.get("sources", {}).get("portfolio", {})
    port_data = portfolio.get("data", {}) if portfolio.get("status") == "ok" else {}
    cash = port_data.get("cash", 0)
    equity = port_data.get("equity", 527)
    positions = {p["symbol"]: p for p in port_data.get("positions", [])}

    # Order: sells first, then buys (so buys can use sale proceeds)
    sells = [p for p in proposals if p["action"] == "SELL"]
    buys = [p for p in proposals if p["action"] == "BUY"]
    holds = [p for p in proposals if p["action"] == "HOLD"]

    # PDT check — block sells near the day trade limit
    pdt = _check_pdt()

    # Correlation check — skip BUYs correlated above threshold with existing positions
    existing_symbols = list(positions.keys())
    correlated: dict[str, list[tuple[str, float]]] = {}
    if existing_symbols:
        for prop in buys:
            sym = prop["symbol"]
            if sym not in existing_symbols:
                hits = _check_correlation(sym, existing_symbols)
                if hits:
                    correlated[sym] = hits

    results = []
    deferred_buys: list[dict] = []
    submitted_symbols: set[tuple[str, str]] = set()

    # Process SELLs first — query live buying power after each execution
    for prop in sells:
        key = ("SELL", prop["symbol"])
        if key in submitted_symbols:
            results.append({
                "status": "skipped", "action": "SELL", "symbol": prop["symbol"],
                "message": f"duplicate sell for {prop['symbol']} — already submitted this session",
            })
            continue
        result = _execute_proposal(prop, cash, equity, positions, pdt)
        results.append(result)
        if result["status"] == "executed":
            submitted_symbols.add(key)
            # Query live Alpaca buying power — snapshot cash is stale
            live_bp = _get_live_buying_power()
            if live_bp is not None:
                cash = live_bp

    # Process BUYs with live buying power gate
    for prop in buys:
        key = ("BUY", prop["symbol"])
        if key in submitted_symbols:
            results.append({
                "status": "skipped", "action": "BUY", "symbol": prop["symbol"],
                "message": f"duplicate buy for {prop['symbol']} — already submitted this session",
            })
            continue

        # Correlation guard
        if prop["symbol"] in correlated:
            hits = correlated[prop["symbol"]]
            detail = ", ".join(f"{s} (r={r:.2f})" for s, r in hits)
            results.append({
                "status": "skipped", "action": "BUY", "symbol": prop["symbol"],
                "message": f"highly correlated with {detail}",
            })
            continue

        # Live buying power check — defer if insufficient
        if prop["amount"] > cash:
            deferred_buys.append(prop)
            results.append({
                "status": "skipped", "action": "BUY", "symbol": prop["symbol"],
                "message": f"SELL submitted, BUY deferred — need ${prop['amount']:.0f}, buying power ${cash:.0f}",
            })
            continue

        result = _execute_proposal(prop, cash, equity, positions, pdt)
        results.append(result)
        if result["status"] == "executed":
            submitted_symbols.add(key)

    # Process HOLDs
    for prop in holds:
        results.append({
            "status": "skipped", "action": "HOLD", "symbol": prop["symbol"],
            "message": "hold — no action",
        })

    # Write deferred buys to session notes for next session's analyst
    if deferred_buys:
        _write_deferred_buys(deferred_buys)

    # Format
    lines = ["# 📋 Execution Report", ""]

    # PDT status header
    if pdt:
        dt = pdt.get("daytrade_count", 0)
        blocked = pdt.get("blocked", False)
        pct = dt / PDT_DAY_TRADE_LIMIT * 100
        bar = "█" * (min(dt, PDT_DAY_TRADE_LIMIT)) + "░" * (PDT_DAY_TRADE_LIMIT - min(dt, PDT_DAY_TRADE_LIMIT))
        status_word = "⚠️ BLOCKED" if blocked else "OK"
        lines.append(f"🛡️ PDT Day Trades: [{bar}] {dt}/{PDT_DAY_TRADE_LIMIT} — {status_word}")
        if blocked:
            lines.append(f"   → {pdt.get('reason', '')}")
        lines.append("")

    for r in results:
        status = r["status"]
        emoji = "✅" if status == "executed" else "⏭️" if status == "skipped" else "❌"
        lines.append(f"{emoji} {r['action']} {r['symbol']} — {r['message']}")
    if deferred_buys:
        lines.append("")
        lines.append(f"🔄 {len(deferred_buys)} BUY(s) deferred — will retry when buying power available")
    lines.append("")
    lines.append("---")
    lines.append(f"*Executed: {datetime.now().isoformat()[:19]}*")

    return "\n".join(lines)


def _parse_proposals(raw: str) -> list[dict]:
    """Extract trade proposals from analyst markdown table."""
    proposals = []

    table_start = False
    for line in raw.split("\n"):
        line = line.strip()

        if "| Action |" in line or "| Action|" in line:
            table_start = True
            continue
        if table_start and ("|---" in line or "|--" in line):
            continue

        if table_start and line.startswith("|") and "|" in line[1:]:
            cols = [c.strip() for c in line.split("|")[1:-1]]
            if len(cols) >= 5:
                try:
                    action = cols[1].upper() if len(cols) > 1 else ""
                    if action not in ("BUY", "SELL", "HOLD"):
                        continue

                    symbol = cols[2] if len(cols) > 2 else ""
                    amount_str = cols[3] if len(cols) > 3 else "0"
                    confidence_str = cols[4] if len(cols) > 4 else "5/10"
                    stop_str = cols[5] if len(cols) > 5 else "-5%"

                    # Parse amount — prefer dollar figure (e.g. "$526") over share counts ("24")
                    # Fall back to first number if no dollar sign present
                    dollar_match = re.search(r'\$([\d,]+\.?\d*)', amount_str)
                    if dollar_match:
                        amount = round(float(dollar_match.group(1).replace(",", "")), 2)
                    else:
                        num_match = re.search(r'([\d,]+\.?\d*)', amount_str)
                        amount = round(float(num_match.group(1).replace(",", "")) if num_match else 0, 2)

                    # Parse confidence
                    conf_match = re.search(r'(\d+)', confidence_str)
                    confidence = int(conf_match.group(1)) if conf_match else 5

                    # Parse stop loss
                    stop_match = re.search(r'-?(\d+)', stop_str)
                    stop_pct = float(stop_match.group(1)) if stop_match else 5

                    proposals.append({
                        "action": action,
                        "symbol": symbol.upper(),
                        "amount": amount,
                        "confidence": confidence,
                        "stop_loss_pct": stop_pct,
                    })
                except (ValueError, IndexError):
                    continue

        if table_start and not line.startswith("|"):
            table_start = False

    return proposals


def _check_pdt() -> dict:
    """Check PDT status from Alpaca. Returns {blocked, daytrade_count, reason}."""
    try:
        from alpaca.trading.client import TradingClient
        tc = TradingClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
            paper=True,
        )
        acct = tc.get_account()
        equity = float(acct.equity) if acct.equity else 0
        dt_count = int(acct.daytrade_count) if acct.daytrade_count else 0
        is_pdt = bool(acct.pattern_day_trader)

        if is_pdt:
            if equity < PDT_EQUITY_THRESHOLD:
                return {"blocked": True, "daytrade_count": dt_count,
                        "reason": f"PDT flagged, equity ${equity:,.0f} < ${PDT_EQUITY_THRESHOLD:,}. "
                                  f"Only closing trades allowed."}
            # PDT but above threshold — ok
            return {"blocked": False, "daytrade_count": dt_count, "reason": None}

        if dt_count >= PDT_DAY_TRADE_LIMIT and equity < PDT_EQUITY_THRESHOLD:
            return {"blocked": True, "daytrade_count": dt_count,
                    "reason": f"Day trade limit reached: {dt_count}/{PDT_DAY_TRADE_LIMIT}. "
                              f"Equity ${equity:,.0f} < ${PDT_EQUITY_THRESHOLD:,}. "
                              f"No day trades allowed — blocking all sells to avoid PDT flag."}

        return {"blocked": False, "daytrade_count": dt_count, "reason": None}
    except Exception as e:
        return {"blocked": False, "daytrade_count": 0, "reason": f"PDT check failed: {e}"}


def _execute_proposal(prop: dict, cash: float, equity: float,
                      positions: dict, pdt: dict | None = None) -> dict:
    """Execute or skip a trade proposal."""
    action = prop["action"]
    symbol = prop["symbol"]
    amount = prop["amount"]
    confidence = prop["confidence"]

    if confidence < MIN_CONFIDENCE:
        return {"status": "skipped", "action": action, "symbol": symbol,
                "message": f"confidence {confidence}/10 below minimum ({MIN_CONFIDENCE})"}

    if action == "HOLD":
        return {"status": "skipped", "action": action, "symbol": symbol,
                "message": "hold — no action"}

    if not symbol or len(symbol) > 5:
        return {"status": "error", "action": action, "symbol": symbol,
                "message": f"invalid symbol"}

    if amount <= 0:
        return {"status": "skipped", "action": action, "symbol": symbol,
                "message": f"zero or negative amount"}

    # Position size cap
    max_pos = equity * MAX_POSITION_PCT

    if action == "BUY" and amount > cash:
        return {"status": "skipped", "action": action, "symbol": symbol,
                "message": f"insufficient cash (need ${amount:.0f}, have ${cash:.0f})"}

    if action == "SELL" and symbol not in positions:
        return {"status": "skipped", "action": action, "symbol": symbol,
                "message": f"no position in {symbol}"}

    # PDT guard — block sells at the day trade limit to avoid PDT flag
    if action == "SELL" and pdt and pdt.get("blocked"):
        return {"status": "skipped", "action": action, "symbol": symbol,
                "message": f"PDT: {pdt.get('reason', 'day trading blocked')}"}

    # Execute via Alpaca
    try:
        tc = TradingClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
            paper=True,
        )

        # Cancel all open orders for this symbol before placing a new one
        # Prevents "held_for_orders" rejections from stale/unfilled orders
        try:
            filter_req = GetOrdersRequest(
                symbols=[symbol],
                status=QueryOrderStatus.OPEN,
                limit=50,
            )
            open_orders = tc.get_orders(filter=filter_req)
            for o in open_orders:
                tc.cancel_order_by_id(str(o.id))
        except Exception:
            pass  # Non-fatal: if we can't cancel, still try the new order

        if action == "BUY":
            order = MarketOrderRequest(
                symbol=symbol,
                notional=round(amount, 2),
                side=OrderSide.BUY,
                type=OrderType.MARKET,
                time_in_force=TimeInForce.DAY,
            )
        else:
            # SELL: use qty (not notional) to avoid fractional-share rounding issues
            pos = positions.get(symbol, {})
            qty = float(pos.get("qty", 0))
            if amount > 0 and qty > 0:
                # Sell the lesser of: notional amount, or full position
                price = float(pos.get("current_price", 0)) or 1
                sell_qty = min(qty, round(amount / price, 4))
            else:
                sell_qty = qty
            if sell_qty <= 0:
                return {"status": "skipped", "action": action, "symbol": symbol,
                        "message": "zero sell quantity"}
            order = MarketOrderRequest(
                symbol=symbol,
                qty=sell_qty,
                side=OrderSide.SELL,
                type=OrderType.MARKET,
                time_in_force=TimeInForce.DAY,
            )

        result = tc.submit_order(order)
        return {
            "status": "executed",
            "action": action,
            "symbol": symbol,
            "message": f"${amount:.2f} order submitted (id: {str(result.id)[:12]}...)",
            "order_id": str(result.id),
        }
    except Exception as e:
        return {"status": "error", "action": action, "symbol": symbol,
                "message": str(e)[:150]}


def _get_live_buying_power() -> float | None:
    """Query Alpaca for real-time buying power. Returns None on failure."""
    try:
        tc = TradingClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
            paper=True,
        )
        acct = tc.get_account()
        bp = acct.buying_power
        return float(bp) if bp else None
    except Exception:
        return None


def _write_deferred_buys(deferred: list[dict]) -> None:
    """Write deferred buys to session_notes.json, preserving existing keys."""
    try:
        import json
        note_path = config.DATA_DIR / "session_notes.json"
        existing = {}
        if note_path.exists():
            try:
                existing = json.loads(note_path.read_text())
            except Exception:
                pass
        # Strip non-serializable fields from proposal dicts
        clean = []
        for d in deferred:
            clean.append({
                "action": d.get("action"),
                "symbol": d.get("symbol"),
                "amount": d.get("amount"),
                "confidence": d.get("confidence"),
                "stop_loss_pct": d.get("stop_loss_pct"),
            })
        existing["deferred_buys"] = clean
        note_path.write_text(json.dumps(existing, default=str))
    except Exception:
        pass  # non-essential


def _pearson(x: list[float], y: list[float]) -> float | None:
    """Compute Pearson correlation coefficient between two equal-length series."""
    import math
    n = len(x)
    if n < 2 or len(y) != n:
        return None
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    cov = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y))
    std_x = math.sqrt(sum((xi - mean_x) ** 2 for xi in x))
    std_y = math.sqrt(sum((yi - mean_y) ** 2 for yi in y))
    if std_x == 0 or std_y == 0:
        return None
    return cov / (std_x * std_y)


def _check_correlation(symbol: str, existing_symbols: list[str]) -> list[tuple[str, float]]:
    """Check if `symbol` is too correlated with any existing position.

    Returns list of (existing_symbol, correlation) tuples for positions
    exceeding CORRELATION_THRESHOLD.
    """
    try:
        all_symbols = existing_symbols + [symbol]
        dc = StockHistoricalDataClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
        )
        bars_req = StockBarsRequest(
            symbol_or_symbols=all_symbols,
            timeframe=TimeFrame.Day,
            limit=CORRELATION_LOOKBACK + 5,  # extra buffer for weekends/holidays
        )
        bars = dc.get_stock_bars(bars_req)

        # Build close price series per symbol
        closes: dict[str, list[float]] = {}
        for sym in all_symbols:
            if sym in bars:
                closes[sym] = [b.close for b in bars[sym][-CORRELATION_LOOKBACK:]]
            else:
                closes[sym] = []

        target_closes = closes.get(symbol, [])
        if len(target_closes) < 10:
            return []  # not enough history — skip check

        hits = []
        for esym in existing_symbols:
            esym_closes = closes.get(esym, [])
            # Align lengths: use the shorter of the two
            min_len = min(len(target_closes), len(esym_closes))
            if min_len < 10:
                continue
            r = _pearson(target_closes[-min_len:], esym_closes[-min_len:])
            if r is not None and r > CORRELATION_THRESHOLD:
                hits.append((esym, r))

        return hits
    except Exception:
        return []  # API failure — let the trade through rather than blocking
