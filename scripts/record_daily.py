#!/usr/bin/env python3
"""Run daily post-close incremental recording of ETF daily, 1m/5m bars, and shares."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from etf_t.data.recorder import record_daily_snapshot


if __name__ == "__main__":
    summary = record_daily_snapshot(include_1m=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
