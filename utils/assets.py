"""Central lookup for Stygian-Relay's in-bot artwork under ``assets/``."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
RELAY_DIR = ASSETS_DIR / "relay"


def relay_asset(filename: str) -> Optional[Path]:
    path = RELAY_DIR / filename
    return path if path.is_file() else None
