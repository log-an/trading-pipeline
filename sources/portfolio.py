"""Portfolio Source — fetches current Alpaca paper account state.

Provides portfolio context for the analyst.
"""

from alpaca.trading.client import TradingClient
import config

PRIORITY = 5  # run before markets, so portfolio state is available


def collect() -> dict:
    """Fetch current portfolio state."""
    if not config.APCA_API_KEY_ID or "your_paper_key" in config.APCA_API_KEY_ID:
        return {"status": "skipped", "data": None, "errors": []}

    try:
        tc = TradingClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
            paper=True,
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
                "unrealized_pl": float(p.unrealized_pl or 0),
                "unrealized_plpc": float(p.unrealized_plpc or 0) * 100,
            })

        return {
            "status": "ok",
            "data": {
                "cash": float(acct.cash),
                "equity": float(acct.equity),
                "buying_power": float(acct.buying_power),
                "positions": pos_list,
                "daytrade_count": int(acct.daytrade_count) if acct.daytrade_count else 0,
                "pattern_day_trader": bool(acct.pattern_day_trader),
            },
            "errors": [],
        }
    except Exception as e:
        return {"status": "error", "data": None, "errors": [str(e)]}
