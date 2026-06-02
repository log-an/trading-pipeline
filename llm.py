"""LLM client — thin wrapper around DeepSeek's OpenAI-compatible API."""

import json
from openai import OpenAI
import config


def chat(system: str, user: str, model: str = None, temperature: float = 0.3) -> str:
    """Send a chat completion and return the response text."""
    client = OpenAI(
        api_key=config.LLM_API_KEY,
        base_url=config.LLM_BASE_URL,
    )

    response = client.chat.completions.create(
        model=model or config.LLM_MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        temperature=temperature,
        max_tokens=4096,
    )

    return response.choices[0].message.content


def analyze(system: str, user: str, model: str = None) -> dict:
    """Send a chat completion and attempt to parse structured JSON from the response.

    Falls back to returning raw text if JSON parsing fails.
    """
    raw = chat(system, user, model, temperature=0.3)

    # Try to extract JSON block if present
    json_str = raw
    if "```json" in raw:
        start = raw.index("```json") + 7
        end = raw.index("```", start)
        json_str = raw[start:end].strip()
    elif "```" in raw:
        start = raw.index("```") + 3
        end = raw.index("```", start)
        json_str = raw[start:end].strip()

    try:
        return {"raw": raw, "parsed": json.loads(json_str), "format": "json"}
    except (json.JSONDecodeError, ValueError):
        return {"raw": raw, "parsed": None, "format": "text"}
