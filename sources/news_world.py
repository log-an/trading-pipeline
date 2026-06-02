"""World News Source — NewsAPI top headlines + everything endpoint.

NewsAPI free tier: 100 requests/day, 7-day lookback on /everything.
Sign up: https://newsapi.org/register

Requirements:
  NEWSAPI_KEY in .env
"""

import requests
import config

PRIORITY = 15
REQUIRED_KEYS = ["NEWSAPI_KEY"]

# Categories that matter for market impact
CATEGORIES = ["business", "technology", "general"]

# Keywords for market-relevant filtering on /everything
MARKET_QUERIES = [
    "federal reserve OR fed interest rates",
    "inflation OR CPI OR consumer prices",
    "oil prices OR crude oil OR energy",
    "supply chain OR chip shortage OR semiconductor",
    "geopolitical OR war OR sanctions OR trade war",
]


def collect() -> dict:
    """Fetch top headlines and market-relevant stories."""
    errors = []
    headlines = []
    market_stories = []

    # Top headlines by category
    for category in CATEGORIES:
        try:
            resp = _call("top-headlines", {
                "country": "us",
                "category": category,
                "pageSize": 10,
            })
            articles = resp.get("articles", [])
            for a in articles:
                a["_category"] = category
            headlines.extend(articles)
        except Exception as e:
            errors.append(f"headlines/{category}: {e}")

    # Market-relevant stories
    for query in MARKET_QUERIES:
        try:
            resp = _call("everything", {
                "q": query,
                "language": "en",
                "sortBy": "publishedAt",
                "pageSize": 5,
            })
            market_stories.extend(resp.get("articles", []))
        except Exception as e:
            errors.append(f"everything/{query[:40]}: {e}")

    # Deduplicate by title
    seen = set()
    unique_headlines = []
    for a in headlines:
        title = a.get("title", "")
        if title and title not in seen:
            seen.add(title)
            unique_headlines.append(a)

    unique_market = []
    for a in market_stories:
        title = a.get("title", "")
        if title and title not in seen:
            seen.add(title)
            unique_market.append(a)

    return {
        "status": "ok" if not errors else "partial",
        "data": {
            "top_headlines": [
                {
                    "title": a.get("title"),
                    "source": a.get("source", {}).get("name"),
                    "url": a.get("url"),
                    "category": a.get("_category", ""),
                    "published": a.get("publishedAt", ""),
                }
                for a in unique_headlines[:20]
            ],
            "market_stories": [
                {
                    "title": a.get("title"),
                    "source": a.get("source", {}).get("name"),
                    "url": a.get("url"),
                    "description": (a.get("description") or "")[:200],
                    "published": a.get("publishedAt", ""),
                }
                for a in unique_market[:15]
            ],
        },
        "errors": errors,
    }


def _call(endpoint: str, params: dict) -> dict:
    """Make a NewsAPI request."""
    url = f"https://newsapi.org/v2/{endpoint}"
    params["apiKey"] = config.NEWSAPI_KEY
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    data = r.json()
    if data.get("status") != "ok":
        raise Exception(data.get("message", "Unknown NewsAPI error"))
    return data
