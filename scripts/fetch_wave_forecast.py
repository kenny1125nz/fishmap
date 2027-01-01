#!/usr/bin/env python3
"""Fetch and cache Open-Meteo wave/wind forecast for a configured coastal site."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT / "src"))

from fishmap.config import REPO_ROOT  # noqa: E402
from fishmap.providers.wave import save_forecast  # noqa: E402

DEFAULT_CONFIG = REPO_ROOT / "configs" / "sources" / "makara-forecast.yaml"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    path = save_forecast(
        config,
        REPO_ROOT / config.get("output_dir", "data/raw/forecast"),
        config.get("output_name", "makara-open-meteo"),
    )
    print(f"Saved wave/wind forecast: {path}")


if __name__ == "__main__":
    main()
