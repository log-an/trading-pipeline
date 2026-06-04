"""Trading Analyst Consumer — LLM-powered synthesis and trade proposals.

Uses DeepSeek to analyze the snapshot and produce structured trade recommendations.
Designed for full autonomy — output includes executable trade instructions.
"""

import json
from datetime import datetime

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config

# Session context — set by ingest or cron
SESSION = "close"  # "open", "midday", "close"


def generate(snapshot: dict) -> str:
    """Run LLM analysis on the snapshot and return trade proposals."""
    prompt = _build_prompt(snapshot, SESSION)
    system = _build_system_prompt()

    print(f"    🤔 Analyzing ({SESSION} session)...", end=" ", flush=True)
    try:
        from llm import analyze as llm_analyze
        result = llm_analyze(system, prompt)
        raw = result["raw"]
        print(f"✓ ({len(raw)} chars)")

        # Extract and save session notes for continuity
        _save_session_notes(raw)

        return _format_output(raw, snapshot)
    except Exception as e:
        print(f"❌ {e}")
        return f"⚠️ Analyst error: {e}"


def _build_system_prompt() -> str:
    return """You are a quantitative market analyst running autonomously. Your analysis drives real paper trades.

Your job:
1. Synthesize macro news, market data, sentiment, analyst ratings, and portfolio state
2. Identify patterns, anomalies, and trade opportunities
3. Produce SPECIFIC, ACTIONABLE trade proposals

Rules:
- Be decisive. "wait and see" is only valid if there's genuinely no edge
- Propose at most 3 trades per session (market open can propose up to 5)
- Every proposal MUST include: symbol, action (BUY/SELL/HOLD), dollar amount, confidence (1-10), stop loss %, and rationale
- Explain your reasoning chain — what data led to what conclusion
- Flag your uncertainty explicitly: "low confidence because..."
- Consider portfolio context: don't overallocate, respect existing positions
- Don't trade just to trade — if nothing looks good, say so
- Paper account only. Capital is dynamic — use the Max capital value in the session context below.

Output format: use the structured markdown template below exactly.

---

## Macro Assessment

[2-3 sentences on current regime, key risks, dominant themes]

## Cross-Market Observations

[Notable correlations, divergences, crowded trades, sector rotations]

## Individual Analysis

For each ticker in the universe: 1-2 sentences with your read.

## Trade Proposals

| # | Action | Symbol | Amount | Confidence | Stop Loss | Rationale |
|---|--------|--------|--------|------------|-----------|-----------|
| 1 | BUY    | MSFT   | $50    | 7/10       | -5%       | ... |

If no trades: explain why you're sitting out.

## Risk Warnings

[What could invalidate these trades. Be specific.]

## Session Notes

[Any observations to carry forward to the next session.]"""


def _get_regime_guidance(regime: str) -> str:
    """Return regime-specific trading guidance for the analyst prompt."""
    guidance = {
        "RISK_ON": (
            "Momentum-driven market. Favor strong-trending tickers with volume confirmation. "
            "Consider growth/tech sectors. Position sizing can be moderately aggressive."
        ),
        "RISK_OFF": (
            "Defensive market. Favor quality names with low beta, strong balance sheets, and dividends. "
            "Reduce position sizes. Prefer consumer staples, utilities, healthcare over growth/tech."
        ),
        "NEUTRAL": (
            "Mixed signals. Maintain balanced approach. "
            "Favor tickers with strong individual narratives over macro bets."
        ),
    }
    return guidance.get(regime, guidance["NEUTRAL"])


def _build_prompt(snapshot: dict, session: str) -> str:
    """Build a dense, information-rich prompt from the snapshot."""
    parts = []
    parts.append(f"=== TRADING SESSION: {session.upper()} ===\n")

    # ── World News ──
    news = snapshot.get("sources", {}).get("news_world", {})
    if news.get("status") in ("ok", "partial"):
        data = news.get("data", {})
        market_stories = data.get("market_stories", [])
        if market_stories:
            parts.append("## World News (Market-Moving)")
            for s in market_stories[:8]:
                parts.append(f"- {s['title']}")
                desc = s.get("description", "")
                if desc:
                    parts.append(f"  {desc[:200]}")
                parts.append(f"  Source: {s.get('source', '?')}")
            parts.append("")

    # ── Market Data ──
    markets = snapshot.get("sources", {}).get("markets", {})
    if markets.get("status") in ("ok", "partial"):
        data = markets.get("data", {})
        mkt = data.get("market_data", {})

        if mkt:
            parts.append("## Price Data")
            parts.append("| Symbol | Price | Volume |")
            parts.append("|--------|-------|--------|")
            # Dynamically include all tickers in the markets data
            for sym in mkt:
                d = mkt[sym]
                parts.append(f"| {sym} | ${d['price']:.2f} | {d['volume']:,} |")
            parts.append("")

        # Sentiment
        sent = data.get("sentiment", {})
        if sent:
            parts.append("## News Sentiment (30-day)")
            parts.append("| Symbol | Bullish% | Bearish% | Articles |")
            parts.append("|--------|----------|----------|----------|")
            for sym, s in sent.items():
                parts.append(f"| {sym} | {s['bullish_pct']}% | {s['bearish_pct']}% | {s['article_count']} |")
            parts.append("")

        # Analysts
        anl = data.get("analysts", {})
        if anl:
            parts.append("## Analyst Consensus")
            parts.append("| Symbol | StrongBuy | Buy | Hold | Sell | StrongSell | Total |")
            parts.append("|--------|-----------|-----|------|------|------------|-------|")
            for sym, r in anl.items():
                total = r.get('strong_buy',0) + r.get('buy',0) + r.get('hold',0) + r.get('sell',0) + r.get('strong_sell',0)
                parts.append(f"| {sym} | {r.get('strong_buy',0)} | {r.get('buy',0)} | {r.get('hold',0)} | {r.get('sell',0)} | {r.get('strong_sell',0)} | {total} |")
            parts.append("")

        # Earnings
        eps = data.get("earnings", {})
        if eps:
            parts.append("## Recent Earnings")
            for sym, e in eps.items():
                parts.append(f"- {sym}: actual ${e.get('actual')} vs ${e.get('estimate')} est ({e.get('surprise_pct', 0):+.1f}%)")
            parts.append("")

        # Insider
        insider = data.get("insider", {})
        if insider:
            parts.append("## Insider Trading (7-day)")
            for sym, t in insider.items():
                if t.get("total", 0) > 0:
                    parts.append(f"- {sym}: {t['buys']} buys / {t['sells']} sells ({t['total']} total)")
            parts.append("")

    # ── Portfolio State ──
    portfolio = snapshot.get("sources", {}).get("portfolio", {})
    if portfolio.get("status") == "ok":
        p = portfolio.get("data", {})
        parts.append("## Current Portfolio")
        parts.append(f"Cash: ${p.get('cash', 0):.2f}")
        parts.append(f"Equity: ${p.get('equity', 0):.2f}")
        parts.append(f"Buying Power: ${p.get('buying_power', 0):.2f}")
        positions = p.get("positions", [])
        if positions:
            parts.append("| Symbol | Shares | Avg Entry | Current | P&L |")
            parts.append("|--------|--------|-----------|---------|-----|")
            for pos in positions:
                parts.append(f"| {pos['symbol']} | {pos['qty']} | ${pos['avg_entry']:.2f} | ${pos['current_price']:.2f} | ${pos['unrealized_pl']:.2f} |")
        else:
            parts.append("No open positions.")
        parts.append("")

    # Extract paper portfolio equity for dynamic capital limit
    portfolio = snapshot.get("sources", {}).get("portfolio", {})
    paper_equity = 527.0  # fallback
    if portfolio.get("status") == "ok":
        paper_equity = portfolio.get("data", {}).get("equity", 527.0)

    parts.append(f"## Session Context")
    parts.append(f"- Session: {session}")
    parts.append(f"- Time: {datetime.now().strftime('%H:%M %Z')}")
    parts.append(f"- Max capital: ${paper_equity:,.2f} (paper)")

    # PDT status
    portfolio_data = portfolio.get("data", {}) if portfolio.get("status") == "ok" else {}
    dt_count = portfolio_data.get("daytrade_count", 0)
    is_pdt = portfolio_data.get("pattern_day_trader", False)
    parts.append(f"- Day trades used: {dt_count}/3 (accounts < $25k are limited to 3 in a 5-day rolling window)")
    if is_pdt:
        parts.append(f"- ⚠️ ACCOUNT IS FLAGGED PDT — no day trades allowed. Do NOT propose SELLs on positions opened today.")
    elif dt_count >= 3:
        parts.append(f"- ⚠️ DAY TRADE LIMIT REACHED — do NOT propose SELL orders (any sell today = day trade #4 = PDT flag). "
                      f"Only propose BUYs or HOLDs. If you must exit a position, note it but the executor will block it.")
    elif dt_count == 2:
        parts.append(f"- ⚠️ Only 1 day trade remaining. Avoid proposing SELLs on positions bought today unless it's critical.")

    if session == "open":
        parts.append("- This is MARKET OPEN. Look for entry opportunities.")
    elif session == "midday":
        parts.append("- This is MIDDAY. Check existing positions, adjust if needed.")
    elif session == "close":
        parts.append("- This is MARKET CLOSE. Consider closing positions, taking profits, cutting losses.")
    parts.append("")

    # ── Market Regime ──
    regime_src = snapshot.get("sources", {}).get("regime", {})
    if regime_src.get("status") in ("ok", "partial") and regime_src.get("data"):
        rd = regime_src["data"]
        regime_label = rd.get("regime", "NEUTRAL")
        regime_score = rd.get("score", 0.0)
        parts.append(f"## Market Regime: {regime_label} (score: {regime_score:.3f})")
        parts.append("")
        parts.append(_get_regime_guidance(regime_label))
        parts.append("")

    # ── Prior Session Notes ──
    prior = _load_prior_notes()
    if prior:
        parts.append("## Prior Session Notes (carried forward)")
        parts.append("The analyst from the previous session left these notes. Consider them in your analysis.")
        parts.append(prior)
        parts.append("")

    parts.append("---")
    parts.append("Analyze the above data and produce your structured report.")
    parts.append("Be specific. Propose real trades or explain why you're sitting out.")

    return "\n".join(parts)


def _format_output(raw: str, snapshot: dict) -> str:
    """Wrap the LLM output with a header and session marker."""
    ts = snapshot.get("timestamp", datetime.now().isoformat())
    lines = [
        f"# 🔮 Trading Analysis — {SESSION.upper()} Session",
        f"*{ts[:19]}*",
        "",
        raw,
        "",
        "---",
        f"*Autonomous analysis via DeepSeek. Next session: {'midday' if SESSION == 'open' else 'close' if SESSION == 'midday' else 'open (tomorrow)'}.*",
    ]
    return "\n".join(lines)


def _save_session_notes(raw: str) -> None:
    """Extract '## Session Notes' from LLM output and persist for next run."""
    import re

    # Find the Session Notes section — starts with ## Session Notes, ends at next ## or EOF
    match = re.search(r'## Session Notes\s*\n(.*?)(?=\n## |\n---|\Z)', raw, re.DOTALL)
    if not match:
        return

    notes = match.group(1).strip()
    if not notes:
        return

    try:
        note_path = config.DATA_DIR / "session_notes.json"
        note_path.write_text(json.dumps({
            "session": SESSION,
            "timestamp": datetime.now().isoformat(),
            "notes": notes,
        }))
    except Exception:
        pass  # non-essential


def _load_prior_notes() -> str | None:
    """Load session notes and deferred buys from the previous run."""
    try:
        note_path = config.DATA_DIR / "session_notes.json"
        if not note_path.exists():
            return None
        data = json.loads(note_path.read_text())

        parts = []

        notes = data.get("notes", "").strip()
        if notes:
            parts.append(f"From {data.get('session', 'unknown')} session ({data.get('timestamp', '?')[:16]}):\n{notes}")

        deferred = data.get("deferred_buys", [])
        if deferred:
            parts.append("")
            parts.append("## 🔄 Deferred Buys (from prior session)")
            parts.append("These BUYs were deferred because buying power was unavailable after SELLs. Consider them for this session.")
            for db in deferred:
                parts.append(f"- BUY {db['symbol']}: ${db['amount']:.2f} (confidence: {db.get('confidence', '?')}/10)")

        if not parts:
            return None
        return "\n".join(parts)
    except Exception:
        return None
