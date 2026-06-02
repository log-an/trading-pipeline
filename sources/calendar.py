"""Calendar Source — placeholder.

Uncomment and configure when ready to connect Google Calendar, CalDAV, etc.
"""

PRIORITY = 5


def collect() -> dict:
    """Placeholder — returns empty calendar."""
    return {
        "status": "skipped",
        "data": {"events": []},
        "errors": [],
    }
