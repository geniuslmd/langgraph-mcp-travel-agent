"""Where the data files live: data/ at the repository root.

The package is meant to be installed from a checkout (``pip install -e .``),
so the data stays next to the code instead of being copied into a wheel.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
