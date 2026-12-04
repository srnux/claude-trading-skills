"""Pytest configuration for swing-candidate-metrics tests (offline fakes only)."""

import sys
from pathlib import Path

scripts_dir = Path(__file__).resolve().parents[1]
tests_dir = Path(__file__).resolve().parent
for path in (scripts_dir, tests_dir):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
