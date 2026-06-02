"""Source auto-discovery.

Drop a .py file in sources/ with a collect() function, and it auto-loads.
"""

import importlib
import sys
import traceback
from pathlib import Path


def discover() -> list[dict]:
    """Find all source modules, sorted by priority. Returns [{name, module, priority}...]."""
    sources = []
    sources_dir = Path(__file__).resolve().parent

    # Ensure sources/ is on sys.path for imports
    parent = str(sources_dir.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)

    for f in sorted(sources_dir.glob("*.py")):
        if f.name.startswith("_") or f.name.startswith("."):
            continue
        name = f.stem
        try:
            mod = importlib.import_module(f"sources.{name}")
            if hasattr(mod, "collect") and callable(mod.collect):
                sources.append({
                    "name": name,
                    "module": mod,
                    "priority": getattr(mod, "PRIORITY", 50),
                })
        except Exception as e:
            print(f"  ⚠️ Failed to load source '{name}': {e}")
    sources.sort(key=lambda s: s["priority"])
    return sources
