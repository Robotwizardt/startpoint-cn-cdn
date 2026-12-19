#!/usr/bin/env python3
"""Entrypoint wrapper for running node-api without package-name hyphen issues."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if __name__ == "__main__":
    raise SystemExit(importlib.import_module("node-api.server").main())
