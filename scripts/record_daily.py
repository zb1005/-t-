#!/usr/bin/env python3
"""Daily post-close ETF archiver, strategy evolution tracker, and optional Git uploader.

Usage:
  python scripts/record_daily.py                      # Record & archive today's 1m/5m, shares & signals
  python scripts/record_daily.py --evolve             # Also re-run benchmark and append evolution_log.csv
  python scripts/record_daily.py --evolve --push      # Record, evolve, commit & push directly to GitHub
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from etf_t.data.recorder import record_daily_snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily post-close A-share ETF data archiver & strategy evolver")
    parser.add_argument("--no-1m", action="store_true", help="Skip 1m bar archiving")
    parser.add_argument("--no-archive", action="store_true", help="Only update local Parquet cache without archive/")
    parser.add_argument("--evolve", action="store_true", help="Re-run empirical benchmark and update archive/evolution_log.csv")
    parser.add_argument("--push", action="store_true", help="Automatically git commit and push archive/ & watchlist to origin")
    args = parser.parse_args()

    summary = record_daily_snapshot(
        include_1m=not args.no_1m,
        write_archive=not args.no_archive,
        run_evolution=args.evolve,
        push_to_git=args.push,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
