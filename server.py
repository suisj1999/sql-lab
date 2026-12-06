#!/usr/bin/env python3
"""SQL Lab entry point.

    .venv/bin/python sql-lab/server.py [--host 127.0.0.1] [--port 8787]
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sql_lab.api import serve  # noqa: E402
from sql_lab.logging_setup import LEVELS, configure_logging  # noqa: E402


def main() -> None:
    """Parse command line arguments and start the server."""
    parser = argparse.ArgumentParser(description="SQL Lab, a local web SQL workbench")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--log-level", default="INFO", choices=LEVELS,
                        help="the lowest level to record (default: INFO)")
    parser.add_argument("--log-file", default=None,
                        help="also append the log to this file")
    args = parser.parse_args()
    configure_logging(args.log_level, args.log_file)
    serve(args.host, args.port)


if __name__ == "__main__":
    main()
