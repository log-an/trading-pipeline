"""Dynamic Universe Screener — scores ~90 candidates each session, selects top 15-20.

Runs before markets source (PRIORITY=0). Uses Alpaca snapshots and historical
bars to compute 1d/5d/20d momentum, volume surge, range, and relative strength
vs SPY for all candidates.
Enforces sector diversification and always-includes (SPY, QQQ, IWM + portfolio positions).
"""

import json
import logging
from datetime import datetime, timedelta
from collections import defaultdict

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockSnapshotRequest, StockBarsRequest
from alpaca.data.timeframe import TimeFrame
import config

PRIORITY = 0  # run first, before markets

logger = logging.getLogger(__name__)

# Symbols that are always selected regardless of screener score
ALWAYS_INCLUDE = {"SPY", "QQQ", "IWM"}


def collect() -> dict:
    """Score all seed candidates and return the selected dynamic universe.

    Returns:
        {"status": "ok", "data": {"universe": [...], "scores": {...}, "drop_reasons": {...}}}
    """
    errors = []
    universe = []
    scores = {}
    drop_reasons = {}

    # ── 1. Get portfolio positions (for always-include) ──
    portfolio_positions = _get_portfolio_positions()
    always_include = ALWAYS_INCLUDE | portfolio_positions

    # ── 2. Fetch snapshots for all candidates ──
    candidates = config.SEED_UNIVERSE
    try:
        snapshots = _fetch_snapshots(candidates)
    except Exception as e:
        return {
            "status": "error",
            "data": {"universe": list(always_include), "scores": {}, "drop_reasons": {}},
            "errors": [f"Snapshot fetch failed: {e}"],
        }

    if not snapshots:
        return {
            "status": "error",
            "data": {"universe": list(always_include), "scores": {}, "drop_reasons": {}},
            "errors": ["No snapshot data returned from Alpaca"],
        }

    # ── 2b. Fetch historical bars for multi-timeframe momentum ──
    try:
        bars_data = _fetch_bars(candidates)
    except Exception as e:
        logger.warning("Bars fetch failed, falling back to 1d-only momentum: %s", e)
        bars_data = {}

    # ── 3. Compute raw signals for each candidate ──
    raw_signals = {}
    for sym in candidates:
        snap = snapshots.get(sym)
        if not snap or not snap.daily_bar or not snap.previous_daily_bar:
            continue
        daily = snap.daily_bar
        prev = snap.previous_daily_bar

        # Skip tickers with zero/negative prices (data errors)
        if daily.close <= 0 or prev.close <= 0:
            continue

        momentum = (daily.close - prev.close) / prev.close  # fractional return
        prev_vol = prev.volume if prev.volume and prev.volume > 0 else 1
        volume_surge = daily.volume / prev_vol if daily.volume else 0
        range_pct = (daily.high - daily.low) / daily.close if daily.close > 0 else 0

        # Multi-timeframe momentum from historical bars
        bars_list = bars_data.get(sym, [])
        if len(bars_list) >= 6:
            momentum_5d = (daily.close - bars_list[-6].close) / bars_list[-6].close
        elif len(bars_list) >= 2:
            # Not enough for 5d — use oldest available
            momentum_5d = (daily.close - bars_list[0].close) / bars_list[0].close
        else:
            momentum_5d = momentum  # fall back to 1d

        if len(bars_list) >= 21:
            momentum_20d = (daily.close - bars_list[-21].close) / bars_list[-21].close
        elif len(bars_list) >= 2:
            momentum_20d = (daily.close - bars_list[0].close) / bars_list[0].close
        else:
            momentum_20d = momentum  # fall back to 1d

        raw_signals[sym] = {
            "momentum": momentum,
            "momentum_5d": momentum_5d,
            "momentum_20d": momentum_20d,
            "volume_surge": volume_surge,
            "range": range_pct,
            "close": daily.close,
            "volume": daily.volume,
        }

    if not raw_signals:
        return {
            "status": "partial",
            "data": {"universe": list(always_include), "scores": {}, "drop_reasons": {"_all": "No valid snapshot data"}},
            "errors": errors,
        }

    # ── 3b. Compute relative strength vs SPY ──
    spy_bars = bars_data.get("SPY", [])
    spy_snap = snapshots.get("SPY")
    if spy_snap and spy_snap.daily_bar and spy_bars and "SPY" in raw_signals:
        spy_close = spy_snap.daily_bar.close
        spy_1d = raw_signals["SPY"]["momentum"]

        if len(spy_bars) >= 6:
            spy_5d = (spy_close - spy_bars[-6].close) / spy_bars[-6].close
        else:
            spy_5d = spy_1d

        if len(spy_bars) >= 21:
            spy_20d = (spy_close - spy_bars[-21].close) / spy_bars[-21].close
        else:
            spy_20d = spy_1d

        for sym, sig in raw_signals.items():
            if sym == "SPY":
                sig["relative_strength"] = 0.0  # neutral vs itself
            else:
                rs_1d = sig["momentum"] - spy_1d
                rs_5d = sig["momentum_5d"] - spy_5d
                rs_20d = sig["momentum_20d"] - spy_20d
                sig["relative_strength"] = (rs_1d + rs_5d + rs_20d) / 3.0
    else:
        # No SPY data — neutral relative strength for everyone
        for sig in raw_signals.values():
            sig["relative_strength"] = 0.0

    # ── 4. Convert to percentile scores (0-10) ──
    scored = _score_candidates(raw_signals, always_include)

    # ── 5. Select top N with sector diversification ──
    universe, drop_reasons = _select_diversified(scored, config.SCREENER_TOP_N, always_include)

    # ── 6. Log to history ──
    _log_selection(universe, raw_signals, drop_reasons)

    # ── 7. Write universe file for downstream sources ──
    _write_universe_file(universe)

    return {
        "status": "ok" if not errors else "partial",
        "data": {
            "universe": universe,
            "scores": {sym: round(scored[sym]["composite"], 1) for sym in universe if sym in scored},
            "candidate_count": len(raw_signals),
            "selected_count": len(universe),
            "drop_reasons": drop_reasons,
            "always_include": sorted(always_include),
        },
        "errors": errors,
    }


def _get_portfolio_positions() -> set[str]:
    """Read current portfolio positions from Alpaca for always-include."""
    try:
        from alpaca.trading.client import TradingClient
        tc = TradingClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
            paper=True,
        )
        positions = tc.get_all_positions()
        return {p.symbol for p in positions}
    except Exception:
        return set()


def _fetch_snapshots(symbols: list[str]) -> dict:
    """Fetch Alpaca snapshots for all symbols in one request."""
    dc = StockHistoricalDataClient(
        api_key=config.APCA_API_KEY_ID,
        secret_key=config.APCA_API_SECRET_KEY,
    )
    # Alpaca limit: 50 symbols per snapshot request
    # Batch in groups of 50
    all_snapshots = {}
    for i in range(0, len(symbols), 50):
        batch = symbols[i:i + 50]
        req = StockSnapshotRequest(symbol_or_symbols=batch)
        result = dc.get_stock_snapshot(req)
        all_snapshots.update(result)
    return all_snapshots


def _fetch_bars(symbols: list[str], lookback_days: int = 30) -> dict:
    """Fetch daily OHLCV bars for the last `lookback_days` calendar days.

    Returns a dict of symbol -> list[Bar] (most recent last).
    Tickers with no bars are omitted from the result.
    """
    dc = StockHistoricalDataClient(
        api_key=config.APCA_API_KEY_ID,
        secret_key=config.APCA_API_SECRET_KEY,
    )
    now = datetime.now()
    start = now - timedelta(days=lookback_days)

    all_bars = {}
    for i in range(0, len(symbols), 50):
        batch = symbols[i:i + 50]
        req = StockBarsRequest(
            symbol_or_symbols=batch,
            timeframe=TimeFrame.Day,
            start=start,
            end=now,
        )
        result = dc.get_stock_bars(req)
        # result is a BarSet — use .df property (MultiIndex DataFrame)
        if hasattr(result, 'df') and result.df is not None and not result.df.empty:
            df = result.df
            for sym in df.index.get_level_values('symbol').unique():
                sym_df = df.loc[sym]
                # Convert DataFrame rows to Bar-like objects with .close attribute
                bars = []
                for _, row in sym_df.iterrows():
                    bars.append(row)
                if bars:
                    all_bars[sym] = bars

    return all_bars


def _score_candidates(raw_signals: dict, always_include: set[str]) -> dict:
    """Convert raw signals to percentile scores (0-10), then compute weighted composite."""
    weights = config.SCREENER_WEIGHTS

    # Collect all values for each signal (for percentile calculation)
    momentum_vals = sorted(s["momentum"] for s in raw_signals.values())
    mom5d_vals = sorted(s["momentum_5d"] for s in raw_signals.values())
    mom20d_vals = sorted(s["momentum_20d"] for s in raw_signals.values())
    vol_vals = sorted(s["volume_surge"] for s in raw_signals.values())
    range_vals = sorted(s["range"] for s in raw_signals.values())
    rs_vals = sorted(s["relative_strength"] for s in raw_signals.values())

    def percentile_rank(val: float, sorted_vals: list[float]) -> float:
        """Return percentile as 0-10 score."""
        if not sorted_vals:
            return 5.0
        # Count how many values are strictly less
        below = sum(1 for v in sorted_vals if v < val)
        return round(below / len(sorted_vals) * 10, 2)

    scored = {}
    for sym, sig in raw_signals.items():
        m_score = percentile_rank(sig["momentum"], momentum_vals)
        m5_score = percentile_rank(sig["momentum_5d"], mom5d_vals)
        m20_score = percentile_rank(sig["momentum_20d"], mom20d_vals)
        v_score = percentile_rank(sig["volume_surge"], vol_vals)
        r_score = percentile_rank(sig["range"], range_vals)

        # SPY gets neutral relative strength (50th percentile)
        if sym == "SPY":
            rs_score = 5.0
        else:
            rs_score = percentile_rank(sig["relative_strength"], rs_vals)

        composite = (
            m_score * weights["momentum_1d"]
            + m5_score * weights["momentum_5d"]
            + m20_score * weights["momentum_20d"]
            + v_score * weights["volume_surge"]
            + r_score * weights["range"]
            + rs_score * weights["relative_strength"]
        )

        scored[sym] = {
            "momentum_score": m_score,
            "momentum_5d_score": m5_score,
            "momentum_20d_score": m20_score,
            "volume_score": v_score,
            "range_score": r_score,
            "rs_score": rs_score,
            "composite": round(composite, 2),
            "momentum_raw": round(sig["momentum"] * 100, 2),
            "momentum_5d_raw": round(sig["momentum_5d"] * 100, 2),
            "momentum_20d_raw": round(sig["momentum_20d"] * 100, 2),
            "volume_surge_raw": round(sig["volume_surge"], 2),
            "range_raw": round(sig["range"] * 100, 2),
            "rs_raw": round(sig["relative_strength"] * 100, 2),
            "close": sig["close"],
        }

    return scored


def _select_diversified(
    scored: dict,
    top_n: int,
    always_include: set[str],
) -> tuple[list[str], dict]:
    """Select top N scored tickers, enforcing sector diversification.

    Rules:
    1. Always-include tickers are added first (skip sector caps for them)
    2. Remaining slots filled by highest composite score
    3. Max SCREENER_MAX_PER_SECTOR per sector
    """
    sector_counts: dict[str, int] = defaultdict(int)
    selected = []
    drop_reasons = {}

    # Phase 1: always-include
    for sym in sorted(always_include):
        if sym in scored:
            selected.append(sym)
            sector = config.SECTOR_MAP.get(sym, "Unknown")
            sector_counts[sector] += 1

    # Phase 2: fill remaining slots
    remaining_slots = top_n - len(selected)
    candidates_by_score = sorted(
        [(sym, s) for sym, s in scored.items() if sym not in always_include],
        key=lambda x: x[1]["composite"],
        reverse=True,
    )

    overflow = {}  # track tickers skipped due to sector cap (for logging)
    for sym, s in candidates_by_score:
        if remaining_slots <= 0:
            drop_reasons[sym] = f"out of slots (score: {s['composite']:.1f})"
            continue

        sector = config.SECTOR_MAP.get(sym, "Unknown")
        max_per = config.SCREENER_MAX_PER_SECTOR
        # Broad Market ETFs don't count toward sector cap
        if sector == "Broad Market":
            max_per = 99

        if sector_counts[sector] >= max_per:
            overflow.setdefault(sector, []).append((sym, s["composite"]))
            drop_reasons[sym] = f"sector cap ({sector}: {sector_counts[sector]}/{max_per}, score: {s['composite']:.1f})"
            continue

        selected.append(sym)
        sector_counts[sector] += 1
        remaining_slots -= 1

    # Phase 3: if we still have slots (rare — means candidate pool is thin), backfill
    # ignoring sector caps
    if remaining_slots > 0:
        for sym, s in candidates_by_score:
            if sym in selected:
                continue
            if remaining_slots <= 0:
                break
            selected.append(sym)
            drop_reasons.pop(sym, None)  # it's no longer dropped
            remaining_slots -= 1

    return selected, drop_reasons


def _log_selection(universe: list[str], raw_signals: dict, drop_reasons: dict) -> None:
    """Append session selection to universe_history.jsonl."""
    try:
        log_path = config.DATA_DIR / "universe_history.jsonl"
        entry = {
            "timestamp": datetime.now().isoformat(),
            "selected": universe,
            "candidate_count": len(raw_signals),
            "selected_count": len(universe),
            "n_dropped": len(drop_reasons),
        }
        with open(log_path, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass  # non-essential, don't fail the pipeline for this


def _write_universe_file(universe: list[str]) -> None:
    """Write current universe to a shared file for downstream sources."""
    try:
        path = config.DATA_DIR / "current_universe.json"
        path.write_text(json.dumps({"universe": universe, "updated": datetime.now().isoformat()}))
    except Exception:
        pass
