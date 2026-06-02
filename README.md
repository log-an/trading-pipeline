# Trading Pipeline

Autonomous trading system: data ingestion → LLM analysis → paper trade execution.

Runs 3x daily via Hermes cron jobs (market open, midday, close).

## Setup

```bash
git clone <repo-url>
cd trading-pipeline
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your API keys
```

## Usage

```bash
# Briefing mode (morning brief only, no trading)
python ingest.py

# Trading mode (full analysis + execution)
python ingest.py --session open
python ingest.py --session midday
python ingest.py --session close
```

## Architecture

```
ingest.py
  ├── sources/         # Data collection
  │   ├── screener     # Dynamic ticker selection (~90 candidates → top 15)
  │   ├── portfolio    # Alpaca paper account state
  │   ├── markets      # Price, sentiment, analysts, earnings (Finnhub + Alpaca)
  │   └── news_world   # Macro headlines (NewsAPI)
  └── consumers/       # Analysis + execution
      ├── morning      # Daily brief
      ├── trading      # Market stats + anomaly detection
      ├── analyst      # LLM trade proposals (DeepSeek)
      └── executor     # Order submission + PDT guard (Alpaca paper)
```

## Cron

Shell scripts in `cron/` are referenced by Hermes cron jobs:

- `cron/trading-open.sh` — weekdays 8:25am CT
- `cron/trading-midday.sh` — weekdays 11:30am CT
- `cron/trading-close.sh` — weekdays 2:55pm CT

## API Keys Required

| Key | Service | Purpose |
|-----|---------|---------|
| `APCA_API_KEY_ID` | Alpaca | Paper trading + market data |
| `APCA_API_SECRET_KEY` | Alpaca | Paper trading + market data |
| `FINNHUB_API_KEY` | Finnhub | News sentiment, analysts, earnings, insider trades |
| `NEWSAPI_KEY` | NewsAPI | Macro headlines |
| `WEATHER_API_KEY` | OpenWeatherMap | Weather in morning brief (optional) |

Copy `.env.example` → `.env` and fill in what you have. Sources gracefully skip missing keys.
