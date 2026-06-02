#!/usr/bin/env python3
"""TP-7 Source Plugin for Data Pipeline.

Reports recent TP-7 pipeline activity — recordings processed, notes generated.
Reads from the activity log written by tp7-pipeline.py.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

ACTIVITY_LOG = Path.home() / "tp7-archive" / "activity.jsonl"


def collect() -> dict:
    """Return recent TP-7 activity for the data pipeline snapshot."""
    if not ACTIVITY_LOG.exists():
        return {"status": "skipped", "data": None, "errors": ["No TP-7 activity log yet"]}

    try:
        lines = ACTIVITY_LOG.read_text().strip().splitlines()
        if not lines:
            return {"status": "ok", "data": {"recent": [], "total_processed": 0}}

        # Parse all entries
        entries = []
        for line in lines:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue

        # Recent = last 24 hours
        cutoff = datetime.now(timezone.utc).timestamp() - 86400
        recent = [
            e for e in entries
            if datetime.fromisoformat(e["timestamp"]).timestamp() > cutoff
        ]

        return {
            "status": "ok",
            "data": {
                "total_processed": len(entries),
                "recent_count": len(recent),
                "recent": [
                    {
                        "filename": e["filename"],
                        "timestamp": e["timestamp"],
                        "transcript_chars": e.get("transcript_chars", 0),
                        "note_path": e.get("note_path"),
                    }
                    for e in recent[-10:]  # Last 10
                ],
            },
            "errors": [],
        }

    except Exception as e:
        return {"status": "error", "data": None, "errors": [str(e)]}
