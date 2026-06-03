"""Market Regime Detector — classify RISK_ON, RISK_OFF, or NEUTRAL.

Signals computed from Alpaca daily bars:
  1. Volatility proxy — VIX if available, else SPY 20-day historical vol
  2. SPY:QQQ ratio — rising = growth/tech leading = risk-on
  3. SPY:IWM ratio — falling = small caps leading = risk-on
  4. Bond proxy (TLT) — rising bonds = risk-off (optional, graceful degradation)

Each signal is normalized to a z-score over a 20-day rolling window.
Z-scores are combined with weights into a composite, then thresholded
into RISK_ON (> 0.5), RISK_OFF (< -0.5), or NEUTRAL.

Output saved to data/regime.json and injected into snapshot sources.regime.
"""

import json
import math
import statistics
from datetime import datetime
from pathlib import Path

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

import config

PRIORITY = 10  # after screener (0), before markets (20)

# Symbols for regime signals
BENCHMARKS = {
    "spy": "SPY",
    "qqq": "QQQ",
    "iwm": "IWM",
}
VIX_SYMBOL = "VIX"
BOND_SYMBOL = "TLT"

# How many daily bars to pull for rolling calculations
LOOKBACK = 30

# Signal weights for composite score
WEIGHTS = {
    "volatility": 0.35,
    "spy_qqq_ratio": 0.30,
    "spy_iwm_ratio": 0.25,
    "bonds": 0.10,
}

# Regime thresholds
RISK_ON_THRESHOLD = 0.5
RISK_OFF_THRESHOLD = -0.5


def collect() -> dict:
    """Gather regime signals and classify current market conditions."""
    errors = []
    data_dir = config.DATA_DIR

    if not config.APCA_API_KEY_ID or "your_paper_key" in config.APCA_API_KEY_ID:
        return {
            "status": "skipped",
            "data": None,
            "errors": ["Alpaca keys not configured"],
        }

    try:
        dc = StockHistoricalDataClient(
            api_key=config.APCA_API_KEY_ID,
            secret_key=config.APCA_API_SECRET_KEY,
        )

        signals = {}
        missing = []

        # ── 1. Volatility proxy ──
        vix_result = _get_vix_signal(dc)
        if vix_result is not None:
            signals["volatility"] = vix_result
            signals["volatility"]["source"] = "VIX"
        else:
            # Fall back to SPY historical volatility
            spy_bars = _fetch_bars(dc, "SPY")
            if spy_bars and len(spy_bars) >= 21:
                signals["volatility"] = _spy_historical_vol(spy_bars)
                signals["volatility"]["source"] = "SPY_hist_vol"
            else:
                missing.append("volatility (no VIX, no SPY bars)")

        # ── 2. SPY:QQQ ratio ──
        qqq_result = _get_ratio_signal(
            dc, BENCHMARKS["spy"], BENCHMARKS["qqq"],
            name="spy_qqq_ratio",
            direction="rising",  # rising = risk-on
        )
        if qqq_result is not None:
            signals["spy_qqq_ratio"] = qqq_result
        else:
            missing.append("spy_qqq_ratio")

        # ── 3. SPY:IWM ratio ──
        iwm_result = _get_ratio_signal(
            dc, BENCHMARKS["spy"], BENCHMARKS["iwm"],
            name="spy_iwm_ratio",
            direction="falling",  # falling = risk-on
        )
        if iwm_result is not None:
            signals["spy_iwm_ratio"] = iwm_result
        else:
            missing.append("spy_iwm_ratio")

        # ── 4. Bond proxy (TLT) — optional ──
        bond_result = _get_bond_signal(dc)
        if bond_result is not None:
            signals["bonds"] = bond_result
        else:
            missing.append("bonds (TLT unavailable)")

        # ── Composite score ──
        if not signals:
            return {
                "status": "error",
                "data": None,
                "errors": [f"No signals computed. Missing: {', '.join(missing)}"],
            }

        composite, regime = _compute_composite(signals)

        # ── Build output ──
        timestamp = datetime.now().isoformat()
        output = {
            "regime": regime,
            "score": round(composite, 3),
            "signals": signals,
            "timestamp": timestamp,
            "missing_signals": missing,
        }

        # Persist to data/regime.json
        try:
            path = data_dir / "regime.json"
            path.write_text(json.dumps(output, indent=2))
        except Exception as e:
            errors.append(f"Failed to write regime.json: {e}")

        return {
            "status": "partial" if missing else "ok",
            "data": output,
            "errors": errors,
        }

    except Exception as e:
        return {
            "status": "error",
            "data": None,
            "errors": [str(e)],
        }


# ── Signal builders ──

def _fetch_bars(dc: StockHistoricalDataClient, symbol: str, limit: int = LOOKBACK):
    """Fetch daily bars for a symbol. Returns list of bar objects or None."""
    try:
        from datetime import timedelta

        end = datetime.now()
        start = end - timedelta(days=int(limit * 1.5))  # pad for weekends/holidays

        req = StockBarsRequest(
            symbol_or_symbols=symbol,
            timeframe=TimeFrame.Day,
            start=start,
            end=end,
            limit=limit,
        )
        bars = dc.get_stock_bars(req)
        return bars.data.get(symbol, [])
    except Exception:
        return None


def _get_vix_signal(dc: StockHistoricalDataClient) -> dict | None:
    """Compute a VIX-based volatility signal.

    Returns {'value': current_vix, 'z_score': z, ...} or None.
    VIX is the current level; higher = more fear = risk-off.
    We NEGATE the z_score so that high VIX → negative contribution (risk-off).
    """
    bars = _fetch_bars(dc, VIX_SYMBOL)
    if not bars or len(bars) < 10:
        return None

    closes = [b.close for b in bars if b.close]
    if len(closes) < 10:
        return None

    current = closes[-1]
    mean_val = statistics.mean(closes)
    stdev_val = statistics.stdev(closes) if len(closes) >= 2 else 1.0

    if stdev_val == 0:
        z_score = 0.0
    else:
        z_score = (current - mean_val) / stdev_val

    # High vol = risk-off, so negate for risk-on composite
    return {
        "value": round(current, 2),
        "mean": round(mean_val, 2),
        "z_score": round(-z_score, 3),
        "raw_z": round(z_score, 3),
        "n_bars": len(closes),
    }


def _spy_historical_vol(bars) -> dict:
    """Compute SPY 20-day historical volatility (annualized).

    Falls back when VIX is unavailable. High vol = risk-off → negate z_score.
    """
    closes = [b.close for b in bars if b.close]
    if len(closes) < 6:
        return {
            "value": 0.0,
            "z_score": 0.0,
            "source": "SPY_hist_vol",
            "note": "insufficient bars",
        }

    # Daily log returns
    returns = [
        math.log(closes[i] / closes[i - 1])
        for i in range(1, len(closes))
    ]

    # Use last 20 days of returns (or all if fewer)
    window = returns[-20:] if len(returns) >= 20 else returns
    daily_std = statistics.stdev(window) if len(window) >= 2 else 0.0
    annual_vol = daily_std * math.sqrt(252)

    # Compute rolling 20-day vol to z-score the current vol
    rolling_vols = []
    for i in range(20, len(returns) + 1):
        w = returns[i - 20:i]
        if len(w) >= 2:
            rolling_vols.append(statistics.stdev(w) * math.sqrt(252))

    if rolling_vols and len(rolling_vols) >= 2:
        mean_vol = statistics.mean(rolling_vols)
        stdev_vol = statistics.stdev(rolling_vols)
        if stdev_vol > 0:
            z_score = (annual_vol - mean_vol) / stdev_vol
        else:
            z_score = 0.0
    else:
        z_score = 0.0

    # High vol = risk-off → negate
    return {
        "value": round(annual_vol, 4),
        "z_score": round(-z_score, 3),
        "raw_z": round(z_score, 3),
        "n_bars": len(closes),
    }


def _get_ratio_signal(
    dc: StockHistoricalDataClient,
    numerator_sym: str,
    denominator_sym: str,
    name: str,
    direction: str,  # "rising" or "falling" for risk-on
) -> dict | None:
    """Compute ratio signal: num/denom, z-scored vs 20-day history.

    direction='rising' → rising ratio = risk-on (z_score kept as is).
    direction='falling' → falling ratio = risk-on (z_score negated).
    """
    num_bars = _fetch_bars(dc, numerator_sym)
    denom_bars = _fetch_bars(dc, denominator_sym)

    if not num_bars or not denom_bars:
        return None

    # Align by date — use the shorter length
    num_map = {str(b.timestamp.date()): b.close for b in num_bars if b.close}
    denom_map = {str(b.timestamp.date()): b.close for b in denom_bars if b.close}

    common_dates = sorted(set(num_map) & set(denom_map))
    if len(common_dates) < 10:
        return None

    ratios = []
    for d in common_dates:
        if denom_map[d] != 0:
            ratios.append(num_map[d] / denom_map[d])

    if len(ratios) < 10:
        return None

    current = ratios[-1]
    mean_val = statistics.mean(ratios)
    stdev_val = statistics.stdev(ratios) if len(ratios) >= 2 else 1.0

    if stdev_val == 0:
        z_score = 0.0
    else:
        z_score = (current - mean_val) / stdev_val

    # Adjust direction
    if direction == "falling":
        z_score = -z_score  # falling ratio = risk-on → positive contribution

    return {
        "value": round(current, 6),
        "mean": round(mean_val, 6),
        "z_score": round(z_score, 3),
        "raw_z": round((current - mean_val) / stdev_val if stdev_val > 0 else 0, 3),
        "n_bars": len(ratios),
        "direction": direction,
    }


def _get_bond_signal(dc: StockHistoricalDataClient) -> dict | None:
    """Compute bond signal from TLT daily bars.

    Signal = recent return (5-day) vs 20-day mean return.
    Rising bonds (positive return) = risk-off → negate z_score.
    """
    bars = _fetch_bars(dc, BOND_SYMBOL)
    if not bars or len(bars) < 21:
        return None

    closes = [b.close for b in bars if b.close]
    if len(closes) < 21:
        return None

    # Compute 5-day rolling returns
    returns_5d = []
    for i in range(5, len(closes)):
        ret = (closes[i] - closes[i - 5]) / closes[i - 5]
        returns_5d.append(ret)

    if len(returns_5d) < 10:
        return None

    current_ret = returns_5d[-1]
    mean_ret = statistics.mean(returns_5d)
    stdev_ret = statistics.stdev(returns_5d) if len(returns_5d) >= 2 else 1.0

    if stdev_ret == 0:
        z_score = 0.0
    else:
        z_score = (current_ret - mean_ret) / stdev_ret

    # Rising bonds = risk-off → negate
    return {
        "value": round(current_ret, 6),
        "mean": round(mean_ret, 6),
        "z_score": round(-z_score, 3),
        "raw_z": round(z_score, 3),
        "symbol": BOND_SYMBOL,
        "n_bars": len(returns_5d),
    }


# ── Composite scoring ──

def _compute_composite(signals: dict) -> tuple[float, str]:
    """Combine signal z-scores into a weighted composite, classify to regime."""
    total_weight = 0.0
    composite = 0.0

    for name, weight in WEIGHTS.items():
        sig = signals.get(name)
        if sig is None:
            continue
        composite += sig["z_score"] * weight
        total_weight += weight

    if total_weight == 0:
        return 0.0, "NEUTRAL"

    # Normalize to available weights
    composite = composite / total_weight

    if composite > RISK_ON_THRESHOLD:
        regime = "RISK_ON"
    elif composite < RISK_OFF_THRESHOLD:
        regime = "RISK_OFF"
    else:
        regime = "NEUTRAL"

    return composite, regime
