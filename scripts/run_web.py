#!/usr/bin/env python3
"""Start the local A-share T+1 ETF Strategy & Real-time Signal Web Dashboard."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Run A-share ETF T+1 Web Monitoring Dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8050, help="Bind port (default: 8050)")
    args = parser.parse_args()
    uvicorn.run("etf_t.web.app:app", host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
