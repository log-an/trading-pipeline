"""Trading Briefing Consumer — market overview with signals and anomalies.

Reads from the 'markets' source in the snapshot.
"""


def generate(snapshot: dict) -> str:
    """Generate a trading-focused briefing from the snapshot."""
    markets = snapshot.get("sources", {}).get("markets", {})
    if markets.get("status") not in ("ok", "partial"):
        return "⚠️ Trading Briefing: market data unavailable."

    data = markets.get("data", {})
    lines = [
        "📊 Market Briefing",
        "=" * 40,
    ]

    # Price overview
    mkt = data.get("market_data", {})
    if mkt:
        lines.append("\n## 💹 Prices")
        # ETFs first, then individual stocks
        etf_symbols = [s for s in mkt if s in ("SPY", "QQQ", "IWM", "DIA")]
        stock_symbols = [s for s in mkt if s not in etf_symbols]
        for sym in etf_symbols:
            d = mkt[sym]
            lines.append(f"  {sym:6s} ${d['price']:>8.2f}  vol {d['volume']:>12,}")
        for sym in stock_symbols:
            d = mkt[sym]
            lines.append(f"  {sym:6s} ${d['price']:>8.2f}  vol {d['volume']:>12,}")
    else:
        lines.append("\n## 💹 Prices")
        lines.append("  (market closed — no data)")

    # News sentiment
    lines.append("\n## 🗞️ News Sentiment (30-day)")
    sent = data.get("sentiment", {})
    if sent:
        for sym, s in sent.items():
            bull = s.get("bullish_pct", 0)
            bear = s.get("bearish_pct", 0)
            count = s.get("article_count", 0)
            emoji = "🟢" if bull > bear else "🔴" if bear > bull else "⚪"
            lines.append(f"  {emoji} {sym:6s}  {bull:.0f}% pos / {bear:.0f}% neg  ({count} articles)")
    else:
        lines.append("  (no sentiment data)")

    # Analyst consensus
    lines.append("\n## 📋 Analyst Consensus")
    anl = data.get("analysts", {})
    if anl:
        for sym, r in anl.items():
            sb = r.get("strong_buy", 0)
            b = r.get("buy", 0)
            h = r.get("hold", 0)
            s = r.get("sell", 0)
            ss = r.get("strong_sell", 0)
            total = sb + b + h + s + ss
            if total > 0:
                bullish = sb + b
                bearish = s + ss
                bar = "█" * max(1, round(bullish / total * 10)) + "░" * max(1, round(bearish / total * 10))
                lines.append(f"  {sym:6s}  [{bar}]  {bullish}B/{h}H/{bearish}S  ({total} analysts)")
    else:
        lines.append("  (no analyst data)")

    # Recent earnings
    lines.append("\n## 💰 Recent Earnings")
    eps = data.get("earnings", {})
    if eps:
        for sym, e in eps.items():
            actual = e.get("actual")
            est = e.get("estimate")
            spct = e.get("surprise_pct")
            if actual is not None and est is not None:
                beat = "✅" if (spct or 0) > 0 else "❌" if (spct or 0) < 0 else "➖"
                lines.append(f"  {beat} {sym:6s}  ${actual:.2f} vs ${est:.2f} est  ({spct:+.1f}%)")
    else:
        lines.append("  (no earnings data)")

    # Insider activity
    lines.append("\n## 🔍 Insider Trading (7 days)")
    insider = data.get("insider")
    if insider is not None:
        found = False
        for sym, t in insider.items():
            total = t.get("total", 0)
            if total > 0:
                found = True
                buys = t.get("buys", 0)
                sells = t.get("sells", 0)
                flag = "⚠️ " if sells > buys and sells >= 3 else "✅" if buys > sells else "➖"
                lines.append(f"  {flag} {sym:6s}  {buys}B / {sells}S ({total} total)")
        if not found:
            lines.append("  (no recent insider activity)")
    else:
        lines.append("  (no insider data)")

    # Signals
    lines.append("\n## 🚨 Signals & Anomalies")
    signals = _detect_signals(data)
    if signals:
        for s in signals:
            lines.append(f"  {s}")
    else:
        lines.append("  (nothing unusual — quiet day)")

    lines.append("\n" + "=" * 40)
    return "\n".join(lines)


def _detect_signals(data: dict) -> list[str]:
    signs = []

    # News volume spikes (relative to group median)
    counts = [s.get("article_count", 0) for s in data.get("sentiment", {}).values()]
    if counts:
        median_count = sorted(counts)[len(counts) // 2]
        outlier_threshold = max(median_count * 1.5, 100)  # at least 100 to filter noise
    else:
        outlier_threshold = 100

    for sym, s in data.get("sentiment", {}).items():
        count = s.get("article_count", 0)
        bull = s.get("bullish_pct", 0)
        bear = s.get("bearish_pct", 0)
        if count >= 15 and bull > 60:
            signs.append(f"🟢 {sym}: strongly bullish news ({bull:.0f}% pos, {count} articles)")
        if count >= 15 and bear > 50:
            signs.append(f"🔴 {sym}: elevated negative news ({bear:.0f}% neg, {count} articles)")
        if count >= outlier_threshold:
            signs.append(f"📢 {sym}: unusually high news volume ({count} articles vs median {median_count})")

    # Insider clusters
    for sym, t in data.get("insider", {}).items():
        buys = t.get("buys", 0)
        sells = t.get("sells", 0)
        if sells >= 5 and sells > buys * 3:
            signs.append(f"⚠️  {sym}: insider selling cluster ({sells}S vs {buys}B)")
        if buys >= 5 and buys > sells * 3:
            signs.append(f"💎 {sym}: insider buying cluster ({buys}B vs {sells}S)")

    # Analyst extremes
    for sym, r in data.get("analysts", {}).items():
        sb = r.get("strong_buy", 0)
        b = r.get("buy", 0)
        h = r.get("hold", 0)
        s = r.get("sell", 0)
        ss = r.get("strong_sell", 0)
        total = sb + b + h + s + ss
        if total >= 5:
            bull_pct = (sb + b) / total * 100
            bear_pct = (s + ss) / total * 100
            if bull_pct >= 80:
                signs.append(f"📊 {sym}: strong analyst consensus ({bull_pct:.0f}% bullish)")
            if bear_pct >= 30:
                signs.append(f"📉 {sym}: notable bearishness ({bear_pct:.0f}% bearish)")

    # Earnings beats/misses
    for sym, e in data.get("earnings", {}).items():
        spct = e.get("surprise_pct")
        if spct is not None:
            if spct > 10:
                signs.append(f"🎯 {sym}: big earnings beat ({spct:+.1f}%)")
            elif spct < -10:
                signs.append(f"💥 {sym}: big earnings miss ({spct:+.1f}%)")

    return signs
