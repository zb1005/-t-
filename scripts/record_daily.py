#!/usr/bin/env python3
"""Daily post-close objective ETF archive runner (National Team 5D + official shares + 5m bars)."""

from __future__ import annotations

import json

from etf_t.data.recorder import record_daily_archive


def main() -> None:
    summary = record_daily_archive()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
