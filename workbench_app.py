# -*- coding: utf-8 -*-
"""Entry point for the M0 workbench (new four-area GUI).

The legacy 2.0.0 entry `forensics_app.py` remains untouched while the new
workbench is being built and validated.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from app.workbench.window import run  # noqa: E402


if __name__ == "__main__":
    page = ""
    if "--page" in sys.argv:
        i = sys.argv.index("--page")
        page = sys.argv[i + 1] if i + 1 < len(sys.argv) else ""
    raise SystemExit(run(page))
