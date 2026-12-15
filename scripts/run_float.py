#!/usr/bin/env python3
"""Launch the Windows/Desktop Always-on-Top ETF Intraday T Floating Monitor (auto-keeps Web UI running)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from etf_t.desktop.float_widget import main

if __name__ == "__main__":
    main()
