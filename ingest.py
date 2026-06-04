#!/usr/bin/env python3
"""Data Pipeline Ingest — collect all sources, then run consumers in order.

Usage:
  python ingest.py                  # morning brief only (no trading)
  python ingest.py --session open   # full trading run (open session)
  python ingest.py --session midday
  python ingest.py --session close
"""

import atexit
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import config
from sources import discover as discover_sources
from consumers import discover as discover_consumers


def collect_all(session: str = None) -> dict:
    """Run all source plugins and return a snapshot dict.

    When session is set (trading mode), skips sources that are irrelevant:
      - weather: not needed for trading decisions
      - calendar: not needed for trading decisions
      - portfolio_live: skipped in midday/close (paper focus), kept at open
    """
    snapshot = {
        "timestamp": datetime.now().isoformat(),
        "run_id": datetime.now().strftime("%Y%m%d_%H%M%S"),
        "sources": {},
    }

    # Source filtering for trading sessions
    if session:
        skip_sources = {"weather", "calendar"}
        if session in ("midday", "close"):
            skip_sources.add("portfolio_live")
    else:
        skip_sources = set()

    srcs = discover_sources()
    run_srcs = [s for s in srcs if s["name"] not in skip_sources]

    if skip_sources:
        skipped = ", ".join(sorted(skip_sources))
        print(f"📡 Running {len(run_srcs)}/{len(srcs)} source(s) (skipped: {skipped})...")
    else:
        print(f"📡 Running {len(run_srcs)} source(s)...")

    for s in run_srcs:
        name = s["name"]
        print(f"  🔄 {name}...", end=" ", flush=True)

        try:
            result = s["module"].collect()
            snapshot["sources"][name] = result
            status = result.get("status", "?")
            if status == "ok":
                emoji = "✅"
            elif status == "skipped":
                emoji = "⏭️"
            elif status == "partial":
                emoji = "⚠️"
            else:
                emoji = "❌"
            n_errors = len(result.get("errors", []))
            err_str = f" ({n_errors} errors)" if n_errors else ""
            print(f"{emoji}{err_str}")
        except Exception as e:
            snapshot["sources"][name] = {
                "status": "error",
                "data": None,
                "errors": [str(e)],
            }
            print(f"❌ {e}")

    return snapshot


def save_snapshot(snapshot: dict) -> Path:
    ts = snapshot["run_id"]
    path = config.DATA_DIR / f"snapshot_{ts}.json"
    path.write_text(json.dumps(snapshot, indent=2, default=str))
    print(f"\n📦 Snapshot saved: {path}")
    return path


def run_consumers(snapshot: dict, session: str = None) -> dict[str, str]:
    """Run consumers in order. Returns {name: output_text}.

    Order matters: analyst runs before executor (executor reads analyst output).
    Non-trading consumers (morning, trading brief) always run.
    Analyst + executor only run when --session is set.
    """
    all_consumers = discover_consumers()

    # Define run order
    consumer_names = [c["name"] for c in all_consumers]
    consumer_map = {c["name"]: c["module"] for c in all_consumers}

    # Decide which to run
    if session:
        # Trading mode: run all, but ensure order (analyst before executor)
        run_order = ["morning", "trading", "analyst", "executor", "performance"]
    else:
        # Briefing mode: skip trading consumers
        run_order = ["morning", "trading"]

    # Filter to what's actually available
    to_run = [name for name in run_order if name in consumer_map]

    print(f"\n📰 Running {len(to_run)} consumer(s)...")

    outputs = {}
    for name in to_run:
        mod = consumer_map[name]
        print(f"  📝 {name}...", end=" ", flush=True)

        # Set session on session-aware consumers before calling generate
        if name in ("morning", "analyst") and session:
            mod.SESSION = session

        try:
            result = mod.generate(snapshot)

            # Store output for downstream consumers
            outputs[name] = result

            # Make consumer outputs available to downstream consumers
            snapshot.setdefault("_consumer_outputs", {})[name] = result

            ts = snapshot["run_id"]
            path = config.BRIEFING_DIR / f"{name}_{ts}.md"
            path.write_text(result)
            print(f"✅ → {path}")
        except Exception as e:
            print(f"❌ {e}")
            outputs[name] = f"Error: {e}"

    return outputs


def save_to_obsidian(outputs: dict[str, str], session: str = None) -> Path | None:
    """Save combined consumer output to Obsidian for searchable history.

    Goes to: ~/obsidian-vault/2-areas/trading/YYYY-MM-DD.md
    """
    from datetime import date

    vault_dir = Path.home() / "obsidian-vault" / "2-areas" / "trading"
    vault_dir.mkdir(parents=True, exist_ok=True)

    today = date.today().isoformat()
    note_path = vault_dir / f"{today}.md"

    # Build markdown content
    lines = []
    if session:
        lines.append("---")
        lines.append(f"date: {today}")
        lines.append(f"session: {session}")
        lines.append(f"tags: [trading, data-pipeline]")
        lines.append("---")
        lines.append("")

    for name, text in outputs.items():
        lines.append(text)
        lines.append("")

    content = "\n".join(lines)

    # Only write if content changed (avoid pointless edits)
    if note_path.exists() and note_path.read_text() == content:
        return note_path

    note_path.write_text(content)
    print(f"📓 Obsidian note: {note_path}")
    return note_path


def acquire_lock() -> bool:
    """Acquire PID lock file to prevent concurrent pipeline runs.

    Returns True if we hold the lock, exits the process if:
    - Another pipeline is running (alive PID in lock)
    - Last run was < 2 minutes ago (rapid-fire guard)
    """
    lock_file = config.PROJECT_ROOT / ".pipeline.lock"
    last_run_file = config.PROJECT_ROOT / ".last_run.txt"

    # --- Cooldown check: skip if last run was < 2 minutes ago ---
    if last_run_file.exists():
        try:
            last_run = float(last_run_file.read_text().strip())
            elapsed = time.time() - last_run
            if elapsed < 120:
                mins = int(elapsed // 60)
                secs = int(elapsed % 60)
                print(f"⏱️  Pipeline ran {mins}m{secs}s ago — skipping (min 2 min cooldown)")
                sys.exit(0)
        except (ValueError, OSError):
            pass  # corrupt file, proceed

    # --- PID lock check ---
    if lock_file.exists():
        try:
            pid = int(lock_file.read_text().strip())
            os.kill(pid, 0)  # signal 0 = check existence, no signal sent
            print(f"🔒 Pipeline already running (PID {pid})")
            return False
        except (ValueError, OSError, ProcessLookupError):
            # Stale lock — PID not alive or file unreadable
            print("🧹 Removing stale lock file...")
            try:
                lock_file.unlink()
            except OSError:
                pass

    # --- Acquire lock ---
    lock_file.write_text(str(os.getpid()))

    def _cleanup():
        """Remove lock file on exit and record last-run timestamp."""
        try:
            lock_file.unlink()
        except OSError:
            pass
        # Record run completion time for cooldown
        try:
            last_run_file.write_text(str(time.time()))
        except OSError:
            pass

    atexit.register(_cleanup)
    return True


def main():
    # --- Deduplication lock ---
    if not acquire_lock():
        sys.exit(0)

    # Parse --session flag
    session = None
    args = sys.argv[1:]
    for i, arg in enumerate(args):
        if arg == "--session" and i + 1 < len(args):
            session = args[i + 1]
        elif arg.startswith("--session="):
            session = arg.split("=", 1)[1]

    if session and session not in ("open", "midday", "close"):
        print(f"❌ Invalid session: {session}. Use open, midday, or close.")
        sys.exit(1)

    # Also check env var (for cron)
    if not session:
        session = os.environ.get("PIPELINE_SESSION", "")

    if session:
        print(f"📊 Trading mode — {session.upper()} session")
    else:
        print("📋 Briefing mode — morning + trading brief only")

    if not any(config.validate().values()):
        print("⚠️  No API keys configured. Sources will skip data they can't access.")
        print("   Run: cp .env.example .env  and fill in your keys")

    snapshot = collect_all(session)
    save_snapshot(snapshot)
    outputs = run_consumers(snapshot, session)
    save_to_obsidian(outputs, session)

    # Print combined output
    if outputs:
        print("\n" + "=" * 60)
        for i, (name, text) in enumerate(outputs.items()):
            if i > 0:
                print("\n" + "-" * 40 + "\n")
            print(text)


if __name__ == "__main__":
    main()
