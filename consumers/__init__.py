"""Consumer auto-discovery.

Drop a .py file in consumers/ with a generate(snapshot) function.
"""

import importlib
import sys
from pathlib import Path


def discover() -> list[dict]:
    """Find all consumer modules. Returns [{name, module}...]."""
    consumers = []
    consumers_dir = Path(__file__).resolve().parent

    parent = str(consumers_dir.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)

    for f in sorted(consumers_dir.glob("*.py")):
        if f.name.startswith("_") or f.name.startswith("."):
            continue
        name = f.stem
        try:
            mod = importlib.import_module(f"consumers.{name}")
            if hasattr(mod, "generate") and callable(mod.generate):
                consumers.append({
                    "name": name,
                    "module": mod,
                })
        except Exception as e:
            print(f"  ⚠️ Failed to load consumer '{name}': {e}")
    return consumers
