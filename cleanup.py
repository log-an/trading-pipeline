#!/usr/bin/env python3
"""Cleanup old data pipeline files — 30-day retention.

Run via cron or manually:
  python cleanup.py          # dry-run (print what would be deleted)
  python cleanup.py --run    # actually delete
"""

import argparse
from datetime import datetime, timedelta
from pathlib import Path

PIPELINE_DIR = Path(__file__).resolve().parent
DATA_DIR = PIPELINE_DIR / "data"
BRIEFING_DIR = PIPELINE_DIR / "briefings"
RETENTION_DAYS = 30


def find_old_files(directory: Path, prefix: str, suffix: str) -> list[Path]:
    """Find files in directory older than RETENTION_DAYS."""
    cutoff = datetime.now() - timedelta(days=RETENTION_DAYS)
    old = []
    for f in sorted(directory.glob(f"{prefix}*{suffix}")):
        mtime = datetime.fromtimestamp(f.stat().st_mtime)
        if mtime < cutoff:
            old.append(f)
    return old


def main():
    parser = argparse.ArgumentParser(description="Prune old pipeline files")
    parser.add_argument("--run", action="store_true", help="Actually delete (default: dry-run)")
    args = parser.parse_args()

    total = 0
    total_bytes = 0

    for label, directory, prefix, suffix in [
        ("snapshots", DATA_DIR, "snapshot_", ".json"),
        ("briefings", BRIEFING_DIR, "", ".md"),
    ]:
        if not directory.exists():
            continue

        old = find_old_files(directory, prefix, suffix)
        size = sum(f.stat().st_size for f in old)

        if not old:
            print(f"  {label}: nothing to prune ({len(list(directory.glob(prefix + '*' + suffix)))} files, all within {RETENTION_DAYS} days)")
            continue

        if args.run:
            for f in old:
                f.unlink()
            print(f"  {label}: deleted {len(old)} files ({size / 1024:.0f} KB)")
        else:
            print(f"  {label}: would delete {len(old)} files ({size / 1024:.0f} KB) [dry-run]")
            for f in old[:5]:
                age = (datetime.now() - datetime.fromtimestamp(f.stat().st_mtime)).days
                print(f"    - {f.name} ({age}d old)")
            if len(old) > 5:
                print(f"    ... and {len(old) - 5} more")

        total += len(old)
        total_bytes += size

    if total == 0:
        print("\n✅ Nothing to clean up.")
    elif not args.run:
        print(f"\n💡 Run with --run to delete {total} files ({total_bytes / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
