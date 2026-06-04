"""Performance Consumer — trade logging and P&L tracking.

Parses executor output for trade results, logs to trade_log.jsonl,
and computes daily/rolling performance metrics. Runs after executor.
"""

import json
import re
from datetime import datetime, date
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config


def generate(snapshot: dict) -> str:
    """Log trades and produce a performance summary."""
    errors = []

    # ── 1. Parse executed trades from executor output ──
    executor_raw = snapshot.get("_consumer_outputs", {}).get("executor", "")
    trades = _parse_trades(executor_raw)

    # ── 2. Log trades to trade_log.jsonl ──
    if trades:
        _log_trades(trades)

    # ── 3. Get current portfolio state ──
    portfolio = snapshot.get("sources", {}).get("portfolio", {})
    port_data = portfolio.get("data", {}) if portfolio.get("status") == "ok" else {}
    equity = port_data.get("equity", 0)
    cash = port_data.get("cash", 0)
    positions = port_data.get("positions", [])

    # ── 4. Compute daily stats ──
    lines = ["# 📈 Performance Summary", ""]

    # Portfolio snapshot
    lines.append("## Portfolio")
    lines.append(f"Equity: ${equity:,.2f}")
    lines.append(f"Cash: ${cash:,.2f}")

    if positions:
        total_pl = sum(p.get("unrealized_pl", 0) for p in positions)
        emoji = "🟢" if total_pl >= 0 else "🔴"
        lines.append(f"Unrealized P&L: {emoji} ${total_pl:,.2f}")
        lines.append("")
        lines.append("| Symbol | Shares | Avg Entry | Current | P&L | P&L % |")
        lines.append("|--------|--------|-----------|---------|-----|-------|")
        for p in positions:
            pl = p.get("unrealized_pl", 0)
            plpc = p.get("unrealized_plpc", 0)
            pl_emoji = "🟢" if pl >= 0 else "🔴"
            lines.append(
                f"| {p['symbol']} | {p['qty']} | ${p['avg_entry']:.2f} | "
                f"${p['current_price']:.2f} | {pl_emoji} ${pl:.2f} | {plpc:+.1f}% |"
            )
    else:
        lines.append("No open positions.")
    lines.append("")

    # ── 5. Today's trades ──
    if trades:
        lines.append("## Today's Trades")
        total_buys = sum(t["amount"] for t in trades if t["action"] == "BUY")
        total_sells = sum(t["amount"] for t in trades if t["action"] == "SELL")
        lines.append(f"Buys: ${total_buys:,.2f} | Sells: ${total_sells:,.2f} | Net: ${total_sells - total_buys:+,.2f}")
        lines.append("")
        lines.append("| Action | Symbol | Amount | Order ID |")
        lines.append("|--------|--------|--------|----------|")
        for t in trades:
            oid = t.get("order_id", "?")[:12]
            lines.append(f"| {t['action']} | {t['symbol']} | ${t['amount']:,.2f} | {oid}... |")
    else:
        lines.append("## Today's Trades")
        lines.append("No trades executed this session.")
    lines.append("")

    # ── 6. Rolling stats from trade log ──
    all_trades = _load_trade_log()
    if all_trades:
        today_trades = [t for t in all_trades if t.get("date") == date.today().isoformat()]
        lines.append("## Rolling Stats")
        lines.append(f"Total trades (all time): {len(all_trades)}")
        lines.append(f"Today's trades: {len(today_trades)}")
    lines.append("")

    lines.append("---")
    lines.append(f"*Performance snapshot: {datetime.now().isoformat()[:19]}*")

    return "\n".join(lines)


def _parse_trades(executor_output: str) -> list[dict]:
    """Extract executed trades from executor output text.

    Looks for lines like:
      ✅ BUY AAPL — $50.00 order submitted (id: abcd1234...)
      ✅ SELL NVDA — $75.00 order submitted (id: efgh5678...)

    Uses the executor's *Executed: ...* footer timestamp for all trades
    in this batch, falling back to datetime.now() if not found.
    """
    # ── Extract executor timestamp from footer ──
    ts_match = re.search(r'\*Executed:\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\*', executor_output)
    if ts_match:
        try:
            exec_ts = datetime.fromisoformat(ts_match.group(1))
        except ValueError:
            exec_ts = datetime.now()
    else:
        exec_ts = datetime.now()

    ts_str = exec_ts.isoformat()
    date_str = exec_ts.date().isoformat()

    trades = []
    pattern = re.compile(
        r'✅\s+(BUY|SELL)\s+(\w+)\s+—\s+\$([\d,]+\.?\d*)\s+order submitted\s+\(id:\s+(\S+)\)',
        re.IGNORECASE,
    )
    for match in pattern.finditer(executor_output):
        trades.append({
            "action": match.group(1).upper(),
            "symbol": match.group(2).upper(),
            "amount": float(match.group(3).replace(",", "")),
            "order_id": match.group(4),
            "timestamp": ts_str,
            "date": date_str,
        })
    return trades


def _log_trades(trades: list[dict]) -> None:
    """Append trades to trade_log.jsonl."""
    try:
        log_path = config.DATA_DIR / "trade_log.jsonl"
        with open(log_path, "a") as f:
            for t in trades:
                f.write(json.dumps(t) + "\n")
    except Exception:
        pass


def _load_trade_log() -> list[dict]:
    """Load all past trades from trade_log.jsonl."""
    try:
        log_path = config.DATA_DIR / "trade_log.jsonl"
        if not log_path.exists():
            return []
        trades = []
        with open(log_path) as f:
            for line in f:
                line = line.strip()
                if line:
                    trades.append(json.loads(line))
        return trades
    except Exception:
        return []
