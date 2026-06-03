"""Data pipeline config. Loads from .env, falls back to env vars."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")
# Also load Hermes config for LLM keys
load_dotenv(Path.home() / ".hermes" / ".env")

# --- API Keys ---
APCA_API_KEY_ID = os.getenv("APCA_API_KEY_ID", "")
APCA_API_SECRET_KEY = os.getenv("APCA_API_SECRET_KEY", "")
# Live account (read-only for now — executor uses paper only)
APCA_LIVE_KEY_ID = os.getenv("APCA_LIVE_KEY_ID", "") or os.getenv("APCA_LIVE_API_KEY_ID", "")
APCA_LIVE_SECRET_KEY = os.getenv("APCA_LIVE_SECRET_KEY", "") or os.getenv("APCA_LIVE_API_SECRET_KEY", "")
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "")
NEWSAPI_KEY = os.getenv("NEWSAPI_KEY", "")
WEATHER_API_KEY = os.getenv("WEATHER_API_KEY", "")  # optional — NWS is free

# --- Location (for weather, timezone) ---
LAT = float(os.getenv("LAT", "0"))
LON = float(os.getenv("LON", "0"))
TIMEZONE = os.getenv("TIMEZONE", "America/Chicago")

# --- Paths ---
DATA_DIR = PROJECT_ROOT / "data"
BRIEFING_DIR = PROJECT_ROOT / "briefings"
SOURCES_DIR = PROJECT_ROOT / "sources"
CONSUMERS_DIR = PROJECT_ROOT / "consumers"

for d in (DATA_DIR, BRIEFING_DIR):
    d.mkdir(exist_ok=True)

# --- DeepSeek / LLM config (read from Hermes config) ---
def _load_hermes_config() -> dict:
    """Load deepseek config from ~/.hermes/."""
    import yaml
    hermes_cfg = Path.home() / ".hermes" / "config.yaml"
    if not hermes_cfg.exists():
        return {}
    with open(hermes_cfg) as f:
        cfg = yaml.safe_load(f)
    model_entry = cfg.get("model", {})
    return {
        "llm_api_key": os.getenv("DEEPSEEK_API_KEY", ""),
        "llm_base_url": model_entry.get("base_url", "https://api.deepseek.com"),
        "llm_model": model_entry.get("default", "deepseek-v4-pro"),
    }

_hermes = _load_hermes_config()
LLM_API_KEY = _hermes.get("llm_api_key", "")
LLM_BASE_URL = _hermes.get("llm_base_url", "https://api.deepseek.com")
LLM_MODEL = _hermes.get("llm_model", "deepseek-v4-pro")


# --- Dynamic Universe Screener ---
# Seed candidates (~90 liquid tickers across all sectors).
# The screener scores these each session and selects the top 15-20.
SEED_UNIVERSE = [
    # Broad market ETFs (always included)
    "SPY", "QQQ", "IWM", "DIA",
    # Sector ETFs (for sector-relative scoring)
    "XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLY", "XLB", "XLU", "XLRE",
    # Technology
    "AAPL", "MSFT", "NVDA", "GOOGL", "META", "AMZN", "AMD", "INTC",
    "AVGO", "ADBE", "CRM", "ORCL", "CSCO", "QCOM", "TXN", "NOW",
    "IBM", "UBER", "ABNB", "PLTR", "SNOW", "NET", "CRWD", "ZS",
    # Financials
    "JPM", "BAC", "WFC", "GS", "MS", "C", "V", "MA", "AXP", "BLK",
    "SCHW", "COIN", "HOOD",
    # Healthcare
    "JNJ", "UNH", "PFE", "ABBV", "MRK", "LLY", "TMO", "ABT",
    "DHR", "BMY", "GILD", "AMGN", "ISRG", "VRTX",
    # Energy
    "XOM", "CVX", "COP", "SLB", "EOG", "MPC", "PSX", "VLO", "OXY",
    # Consumer
    "WMT", "COST", "HD", "MCD", "NKE", "SBUX", "DIS", "LOW",
    "TJX", "TGT", "PG", "KO", "PEP", "AMZN",
    # Industrials
    "CAT", "BA", "GE", "HON", "LMT", "RTX", "UPS", "UNP", "DE",
    "EMR", "ETN", "ITW", "MMM",
    # Materials
    "LIN", "APD", "NEM", "FCX", "SHW",
    # Real Estate
    "AMT", "PLD", "SPG", "O", "CCI",
    # Utilities
    "NEE", "SO", "DUK", "AEP",
    # Auto / EV / Meme
    "TSLA", "F", "GM", "RIVN", "LCID", "GME", "AMC",
    # Consumer discret / other
    "SQ", "SNAP", "RBLX", "DKNG", "DASH",
]

# Deduplicate (AMZN appears in both tech and consumer)
SEED_UNIVERSE = list(dict.fromkeys(SEED_UNIVERSE))

# Screener settings
SCREENER_TOP_N = 15          # how many tickers to select
SCREENER_MAX_PER_SECTOR = 3  # sector diversification cap
SCREENER_WEIGHTS = {         # composite scoring weights (sum = 1.0)
    "momentum_1d": 0.13,
    "momentum_5d": 0.13,
    "momentum_20d": 0.08,
    "volume_surge": 0.30,
    "range": 0.21,
    "relative_strength": 0.15,
}

# Sector classification for seed tickers (GICS-based, kept in-repo for speed).
# Only covers seed universe tickers — no API call needed during screening.
SECTOR_MAP: dict[str, str] = {
    "SPY": "Broad Market", "QQQ": "Broad Market", "IWM": "Broad Market", "DIA": "Broad Market",
    "XLK": "Technology", "XLF": "Financials", "XLE": "Energy", "XLV": "Healthcare",
    "XLI": "Industrials", "XLP": "Consumer Staples", "XLY": "Consumer Discretionary",
    "XLB": "Materials", "XLU": "Utilities", "XLRE": "Real Estate",
    "AAPL": "Technology", "MSFT": "Technology", "NVDA": "Technology", "GOOGL": "Technology",
    "META": "Technology", "AMZN": "Technology", "AMD": "Technology", "INTC": "Technology",
    "AVGO": "Technology", "ADBE": "Technology", "CRM": "Technology", "ORCL": "Technology",
    "CSCO": "Technology", "QCOM": "Technology", "TXN": "Technology", "NOW": "Technology",
    "IBM": "Technology", "UBER": "Technology", "ABNB": "Technology", "PLTR": "Technology",
    "SNOW": "Technology", "NET": "Technology", "CRWD": "Technology", "ZS": "Technology",
    "JPM": "Financials", "BAC": "Financials", "WFC": "Financials", "GS": "Financials",
    "MS": "Financials", "C": "Financials", "V": "Financials", "MA": "Financials",
    "AXP": "Financials", "BLK": "Financials", "SCHW": "Financials",
    "COIN": "Financials", "HOOD": "Financials",
    "JNJ": "Healthcare", "UNH": "Healthcare", "PFE": "Healthcare", "ABBV": "Healthcare",
    "MRK": "Healthcare", "LLY": "Healthcare", "TMO": "Healthcare", "ABT": "Healthcare",
    "DHR": "Healthcare", "BMY": "Healthcare", "GILD": "Healthcare", "AMGN": "Healthcare",
    "ISRG": "Healthcare", "VRTX": "Healthcare",
    "XOM": "Energy", "CVX": "Energy", "COP": "Energy", "SLB": "Energy",
    "EOG": "Energy", "MPC": "Energy", "PSX": "Energy", "VLO": "Energy", "OXY": "Energy",
    "WMT": "Consumer Staples", "COST": "Consumer Staples", "PG": "Consumer Staples",
    "KO": "Consumer Staples", "PEP": "Consumer Staples",
    "HD": "Consumer Discretionary", "MCD": "Consumer Discretionary", "NKE": "Consumer Discretionary",
    "SBUX": "Consumer Discretionary", "DIS": "Consumer Discretionary", "LOW": "Consumer Discretionary",
    "TJX": "Consumer Discretionary", "TGT": "Consumer Discretionary",
    "SQ": "Technology", "SNAP": "Technology", "RBLX": "Technology", "DKNG": "Consumer Discretionary",
    "DASH": "Technology",
    "CAT": "Industrials", "BA": "Industrials", "GE": "Industrials", "HON": "Industrials",
    "LMT": "Industrials", "RTX": "Industrials", "UPS": "Industrials", "UNP": "Industrials",
    "DE": "Industrials", "EMR": "Industrials", "ETN": "Industrials", "ITW": "Industrials",
    "MMM": "Industrials",
    "LIN": "Materials", "APD": "Materials", "NEM": "Materials", "FCX": "Materials",
    "SHW": "Materials",
    "AMT": "Real Estate", "PLD": "Real Estate", "SPG": "Real Estate", "O": "Real Estate",
    "CCI": "Real Estate",
    "NEE": "Utilities", "SO": "Utilities", "DUK": "Utilities", "AEP": "Utilities",
    "TSLA": "Consumer Discretionary", "F": "Consumer Discretionary", "GM": "Consumer Discretionary",
    "RIVN": "Consumer Discretionary", "LCID": "Consumer Discretionary",
    "GME": "Consumer Discretionary", "AMC": "Consumer Discretionary",
}


def validate() -> dict[str, bool]:
    """Check which sources can run. Returns {source_name: ready}."""
    status = {}
    # Alpaca
    if APCA_API_KEY_ID and APCA_API_SECRET_KEY and "your_paper_key" not in APCA_API_KEY_ID:
        status["markets"] = True
    else:
        status["markets"] = False
    # Finnhub
    if FINNHUB_API_KEY and "your_finnhub" not in FINNHUB_API_KEY:
        status["finnhub"] = True
    else:
        status["finnhub"] = False
    # Weather (NWS works without key for US locations)
    status["weather"] = True
    # NewsAPI
    if NEWSAPI_KEY and "your_newsapi" not in NEWSAPI_KEY:
        status["news_world"] = True
    else:
        status["news_world"] = False
    return status
