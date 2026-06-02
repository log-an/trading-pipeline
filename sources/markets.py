"""Market data source — Alpaca (price/volume) + Finnhub (news, analysts, earnings).

Port of the alpaca-trading pipeline, refactored as a source plugin.
"""

from datetime import datetime, timedelta
from collections import Counter

from alpaca.trading.client import TradingClient
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

import finnhub
import config

PRIORITY = 20

# Fallback universe — used only when screener didn't run (e.g., manual ingest without screener).
# Normal operation: universe comes from screener source output in the snapshot.
FALLBACK_UNIVERSE = ["SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "TSLA", "GME"]

# --- Simple sentiment word lists ---
BULLISH_WORDS = [
    "beat", "surge", "rally", "jump", "gain", "bull", "upgrade",
    "outperform", "strong", "growth", "record", "boost", "rise",
    "positive", "buy", "raised", "target", "opportunity",
]
BEARISH_WORDS = [
    "drop", "fall", "plunge", "decline", "cut", "downgrade",
    "underperform", "weak", "loss", "crash", "fear", "risk",
    "negative", "sell", "warning", "layoff", "probe", "lawsuit",
    "investigation", "recall",
]


def collect() -> dict:
    """Gather market data from Alpaca and Finnhub."""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    week_ago = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    month_ago = (now - timedelta(days=30)).strftime("%Y-%m-%d")

    # Read dynamic universe from screener output, fall back to static list
    universe = _read_universe()

    errors = []
    market_data = {}
    sentiment = {}
    insider = {}
    analysts = {}
    earnings = {}
    fundamentals = {}

    alpaca_ok = config.APCA_API_KEY_ID and "your_paper_key" not in config.APCA_API_KEY_ID
    finnhub_ok = config.FINNHUB_API_KEY and "your_finnhub" not in config.FINNHUB_API_KEY

    for symbol in universe:
        # --- Price data (Alpaca) ---
        if alpaca_ok:
            try:
                bars = _get_bars(symbol)
                if bars:
                    latest = bars[-1]
                    market_data[symbol] = {
                        "price": latest.close,
                        "volume": latest.volume,
                        "high": latest.high,
                        "low": latest.low,
                        "open": latest.open,
                        "date": str(latest.timestamp.date()),
                    }
            except Exception as e:
                errors.append(f"{symbol} price: {e}")

        # --- Finnhub data ---
        if finnhub_ok:
            fh = _get_fh_client()
            # News → simple sentiment
            try:
                articles = fh.company_news(symbol, _from=month_ago, to=today)
                if articles:
                    sentiment[symbol] = _sentiment_from_articles(articles)
            except Exception as e:
                errors.append(f"{symbol} news: {e}")

            # Insider trades
            try:
                txns = fh.stock_insider_transactions(symbol, week_ago, today)
                data = txns.get("data", []) if isinstance(txns, dict) else txns
                if data:
                    buys = sum(1 for t in data if t.get("change", 0) > 0)
                    sells = sum(1 for t in data if t.get("change", 0) < 0)
                    insider[symbol] = {"total": len(data), "buys": buys, "sells": sells}
            except Exception:
                pass

            # Analyst ratings
            try:
                recs = fh.recommendation_trends(symbol)
                if recs:
                    r = recs[0]
                    analysts[symbol] = {
                        "strong_buy": r.get("strongBuy", 0),
                        "buy": r.get("buy", 0),
                        "hold": r.get("hold", 0),
                        "sell": r.get("sell", 0),
                        "strong_sell": r.get("strongSell", 0),
                        "period": r.get("period", "?"),
                    }
            except Exception:
                pass

            # Earnings
            try:
                eps = fh.company_earnings(symbol, limit=4)
                if eps:
                    e = eps[0]
                    earnings[symbol] = {
                        "quarter": e.get("period", "?"),
                        "actual": e.get("actual"),
                        "estimate": e.get("estimate"),
                        "surprise_pct": e.get("surprisePercent"),
                    }
            except Exception:
                pass

            # Company profile
            try:
                profile = fh.company_profile2(symbol=symbol)
                if profile:
                    fundamentals[symbol] = {
                        "name": profile.get("name"),
                        "sector": profile.get("finnhubIndustry"),
                        "market_cap": profile.get("marketCapitalization"),
                    }
            except Exception:
                pass

    return {
        "status": "ok" if not errors else "partial",
        "data": {
            "market_data": market_data,
            "sentiment": sentiment,
            "insider": insider,
            "analysts": analysts,
            "earnings": earnings,
            "fundamentals": fundamentals,
            "universe": universe,
        },
        "errors": errors,
    }


def _read_universe() -> list[str]:
    """Read the dynamic universe from screener output, or fall back to static list."""
    try:
        import json
        path = config.DATA_DIR / "current_universe.json"
        if path.exists():
            data = json.loads(path.read_text())
            return data.get("universe", FALLBACK_UNIVERSE)
    except Exception:
        pass
    return FALLBACK_UNIVERSE


# --- Internal helpers ---

def _get_bars(symbol: str):
    """Fetch recent daily bars from Alpaca."""
    dc = StockHistoricalDataClient(
        api_key=config.APCA_API_KEY_ID,
        secret_key=config.APCA_API_SECRET_KEY,
    )
    req = StockBarsRequest(
        symbol_or_symbols=symbol,
        timeframe=TimeFrame.Day,
        limit=50,
    )
    bars = dc.get_stock_bars(req)
    return bars.data.get(symbol, [])


def _get_fh_client():
    return finnhub.Client(api_key=config.FINNHUB_API_KEY)


def _sentiment_from_articles(articles: list[dict]) -> dict:
    """Derive a simple sentiment score from article headlines."""
    if not articles:
        return {"bullish_pct": 0, "bearish_pct": 0, "neutral_pct": 0, "article_count": 0}

    bull = bear = 0
    for a in articles:
        text = (a.get("headline", "") + " " + a.get("summary", "")).lower()
        b = sum(1 for w in BULLISH_WORDS if w in text)
        br = sum(1 for w in BEARISH_WORDS if w in text)
        if b > br:
            bull += 1
        elif br > b:
            bear += 1

    total = len(articles)
    return {
        "bullish_pct": round(bull / total * 100, 1) if total else 0,
        "bearish_pct": round(bear / total * 100, 1) if total else 0,
        "neutral_pct": round((total - bull - bear) / total * 100, 1) if total else 0,
        "article_count": total,
    }
