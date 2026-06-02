"""Morning Briefing Consumer — weather + world news + calendar + portfolio.

Reads from weather, news_world, markets, portfolio, portfolio_live sources.
Session-aware: header adapts for open/midday/close vs standalone morning brief.
"""

from datetime import datetime

SESSION = None  # set by ingest.py before generate() call


def generate(snapshot: dict) -> str:
    """Generate a personal briefing — session-aware."""
    now = datetime.now()
    session = SESSION

    # Header adapts to session
    if session == "open":
        header = f"📊 Market Open Briefing — {now.strftime('%A, %B %d %Y')}"
    elif session == "midday":
        header = f"📊 Midday Check — {now.strftime('%A, %B %d %Y - %H:%M')}"
    elif session == "close":
        header = f"📊 Market Close Wrap-Up — {now.strftime('%A, %B %d %Y')}"
    else:
        header = f"🌅 Good morning — {now.strftime('%A, %B %d %Y')}"

    lines = [header, "=" * 40]

    # ── Weather ──
    weather = snapshot.get("sources", {}).get("weather", {})
    if weather.get("status") == "ok":
        w = weather.get("data", {})
        current = w.get("current", {})
        location = w.get("location", {})

        loc_str = ""
        if location.get("city"):
            loc_str = f" in {location['city']}, {location['state']}"

        temp = current.get("temp")
        cond = current.get("condition", "")
        wind = current.get("wind", "")

        lines.append(f"\n## 🌤️ Weather{loc_str}")
        if temp is not None:
            lines.append(f"  {temp}°F, {cond}")
        if wind:
            lines.append(f"  Wind: {wind}")

        forecast = w.get("forecast", [])
        if forecast:
            lines.append("\n  **Forecast:**")
            for f in forecast[:4]:
                name = f.get("name", "")
                t = f.get("temp")
                short = f.get("short", "")
                t_str = f"{t}°F" if t is not None else ""
                lines.append(f"  {name:20s} {t_str:>6s}  {short}")

        alerts = w.get("alerts", [])
        if alerts:
            lines.append(f"\n  ⚠️  **{len(alerts)} active alert(s):**")
            for a in alerts[:3]:
                lines.append(f"  • {a.get('event')} — {a.get('headline', '')[:120]}")
    else:
        lines.append("\n## 🌤️ Weather")
        lines.append("  (unavailable)")

    # ── Top World News ──
    lines.append("\n## 📰 Top Headlines")
    news_world = snapshot.get("sources", {}).get("news_world", {})
    if news_world.get("status") in ("ok", "partial"):
        data = news_world.get("data", {})
        headlines = data.get("top_headlines", [])
        market = data.get("market_stories", [])

        if headlines:
            for a in headlines[:5]:
                title = a.get("title", "")
                source = a.get("source", "")
                cat = a.get("category", "")
                lines.append(f"  • {title}")
                if source:
                    lines.append(f"    — {source}" + (f" [{cat}]" if cat else ""))

        if market:
            lines.append("\n  **Market-moving stories:**")
            for a in market[:3]:
                title = a.get("title", "")
                desc = a.get("description", "")
                source = a.get("source", "")
                lines.append(f"  • {title}")
                if desc:
                    lines.append(f"    {desc}")
                if source:
                    lines.append(f"    — {source}")
    elif news_world.get("status") == "skipped":
        lines.append("  (NewsAPI key not configured — add NEWSAPI_KEY to .env)")
    else:
        lines.append("  (unavailable)")

    # ── Markets Snapshot ──
    lines.append("\n## 💹 Markets Snapshot")
    markets = snapshot.get("sources", {}).get("markets", {})
    if markets.get("status") in ("ok", "partial"):
        mkt = markets.get("data", {}).get("market_data", {})
        if mkt:
            for sym in ["SPY", "QQQ"]:
                d = mkt.get(sym)
                if d:
                    lines.append(f"  {sym}: ${d['price']:,.2f}")
        else:
            lines.append("  (market closed)")

        signals = _quick_signals(markets.get("data", {}))
        if signals:
            lines.append("\n  **Notable:**")
            for s in signals[:3]:
                lines.append(f"  {s}")
    else:
        lines.append("  (unavailable)")

    # ── Paper Account ──
    paper = snapshot.get("sources", {}).get("portfolio", {})
    if paper.get("status") == "ok":
        pd = paper.get("data", {})
        lines.append("\n## 🧪 Paper Account (Trading)")
        lines.append(f"  Equity: ${pd.get('equity', 0):,.2f}")
        lines.append(f"  Cash: ${pd.get('cash', 0):,.2f}")
        lines.append(f"  Buying Power: ${pd.get('buying_power', 0):,.2f}")
        positions = pd.get("positions", [])
        if positions:
            lines.append("  Positions:")
            for p in positions[:10]:
                pl = p.get("unrealized_pl", 0)
                plpc = p.get("unrealized_plpc", 0)
                pl_str = f"${pl:+,.2f} ({plpc:+.1f}%)" if pl else "$0.00"
                lines.append(
                    f"    {p['symbol']}: {p['qty']} sh @ ${p['avg_entry']:.2f} — {pl_str}"
                )
        else:
            lines.append("  No open positions.")
    elif paper.get("status") == "skipped":
        lines.append("\n## 🧪 Paper Account (Trading)")
        lines.append("  (paper keys not configured)")
    else:
        lines.append("\n## 🧪 Paper Account (Trading)")
        lines.append("  (unavailable)")

    # ── Live Account ──
    live = snapshot.get("sources", {}).get("portfolio_live", {})
    if live.get("status") == "ok":
        ld = live.get("data", {})
        lines.append("\n## 💼 Live Account")
        lines.append(f"  Equity: ${ld.get('equity', 0):,.2f}")
        lines.append(f"  Cash: ${ld.get('cash', 0):,.2f}")
        lines.append(f"  Today: ${ld.get('day_pnl', 0):+,.2f}")
        positions = ld.get("positions", [])
        if positions:
            lines.append("  Positions:")
            for p in positions[:5]:
                pl = p.get("unrealized_pl", 0)
                pl_str = f"${pl:+,.2f}" if pl else "$0.00"
                lines.append(
                    f"    {p['symbol']}: {p['qty']} sh @ ${p['avg_entry']:.2f} — {pl_str}"
                )

    # ── Calendar ──
    lines.append("\n## 📅 Today")
    calendar = snapshot.get("sources", {}).get("calendar", {})
    if calendar.get("status") == "ok":
        events = calendar.get("data", {}).get("events", [])
        if events:
            for ev in events[:5]:
                lines.append(f"  • {ev.get('time', '')} — {ev.get('title', '')}")
        else:
            lines.append("  No events scheduled")
    elif calendar.get("status") == "skipped":
        lines.append("  (calendar not configured yet)")
    else:
        lines.append("  No events scheduled")

    lines.append("\n" + "=" * 40)
    if not session:
        lines.append("Have a good one.")
    return "\n".join(lines)


def _quick_signals(data: dict) -> list[str]:
    """One-line signals for the brief."""
    signs = []
    for sym, s in data.get("sentiment", {}).items():
        bull = s.get("bullish_pct", 0)
        bear = s.get("bearish_pct", 0)
        if bull > 60:
            signs.append(f"🟢 {sym} news very positive ({bull:.0f}%)")
        if bear > 50:
            signs.append(f"🔴 {sym} news notably negative ({bear:.0f}%)")
    for sym, ins in data.get("insider", {}).items():
        sells = ins.get("sells", 0)
        if sells >= 5:
            signs.append(f"⚠️  {sym}: {sells} insider sales this week")
    return signs
