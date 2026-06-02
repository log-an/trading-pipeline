"""Dynamic Universe Screener — scores ~90 candidates each session, selects top 15-20.

Runs before markets source (PRIORITY=0). Uses a single Alpaca snapshot request
to compute momentum, volume surge, and range scores for all candidates.
Enforces sector diversification and always-includes (SPY, QQQ, IWM + portfolio positions).
"""

import json
import logging
from datetime import datetime
from collections import defaultdict

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockSnapshotRequest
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

        raw_signals[sym] = {
            "momentum": momentum,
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


def _score_candidates(raw_signals: dict, always_include: set[str]) -> dict:
    """Convert raw signals to percentile scores (0-10), then compute weighted composite."""
    weights = config.SCREENER_WEIGHTS

    # Collect all values for each signal (for percentile calculation)
    momentum_vals = sorted(s["momentum"] for s in raw_signals.values())
    vol_vals = sorted(s["volume_surge"] for s in raw_signals.values())
    range_vals = sorted(s["range"] for s in raw_signals.values())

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
        v_score = percentile_rank(sig["volume_surge"], vol_vals)
        r_score = percentile_rank(sig["range"], range_vals)

        composite = (
            m_score * weights["momentum"]
            + v_score * weights["volume_surge"]
            + r_score * weights["range"]
        )

        scored[sym] = {
            "momentum_score": m_score,
            "volume_score": v_score,
            "range_score": r_score,
            "composite": round(composite, 2),
            "momentum_raw": round(sig["momentum"] * 100, 2),
            "volume_surge_raw": round(sig["volume_surge"], 2),
            "range_raw": round(sig["range"] * 100, 2),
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
