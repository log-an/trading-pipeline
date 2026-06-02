"""Live Portfolio Source — read-only peek at the real Alpaca account.

NEVER trades. Only collects balances, positions, and account status.
Separate from portfolio.py (paper) to prevent accidental live execution.
"""

from alpaca.trading.client import TradingClient
import config

PRIORITY = 6  # run right after paper portfolio


def collect() -> dict:
    """Fetch live account state — read-only."""
    if not config.APCA_LIVE_KEY_ID or "your_" in config.APCA_LIVE_KEY_ID:
        return {"status": "skipped", "data": None, "errors": ["Live keys not configured"]}

    try:
        tc = TradingClient(
            api_key=config.APCA_LIVE_KEY_ID,
            secret_key=config.APCA_LIVE_SECRET_KEY,
            paper=False,
        )
        acct = tc.get_account()
        positions = tc.get_all_positions()

        pos_list = []
        for p in positions:
            pos_list.append({
                "symbol": p.symbol,
                "qty": p.qty,
                "avg_entry": float(p.avg_entry_price),
                "current_price": float(p.current_price) if p.current_price else 0,
                "market_value": float(p.market_value) if p.market_value else 0,
                "unrealized_pl": float(p.unrealized_pl or 0),
                "unrealized_plpc": float(p.unrealized_plpc or 0) * 100,
                "cost_basis": float(p.cost_basis) if p.cost_basis else 0,
            })

        return {
            "status": "ok",
            "data": {
                "account_id": str(acct.id)[:8] + "...",
                "status": str(acct.status),
                "currency": acct.currency if hasattr(acct, 'currency') else "USD",
                "cash": float(acct.cash),
                "equity": float(acct.equity),
                "buying_power": float(acct.buying_power),
                "long_market_value": float(acct.long_market_value) if acct.long_market_value else 0,
                "portfolio_value": float(acct.portfolio_value) if acct.portfolio_value else float(acct.equity),
                "last_equity": float(acct.last_equity) if acct.last_equity else 0,
                "day_pnl": float(acct.equity) - float(acct.last_equity) if acct.last_equity else 0,
                "daytrade_count": int(acct.daytrade_count),
                "pattern_day_trader": bool(acct.pattern_day_trader),
                "positions": pos_list,
            },
            "errors": [],
        }
    except Exception as e:
        return {"status": "error", "data": None, "errors": [str(e)]}
