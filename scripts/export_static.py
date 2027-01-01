#!/usr/bin/env python3
"""Build the static demo site into dist/."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fishmap.publish import export_static_site  # noqa: E402


def main() -> None:
    out = export_static_site(ROOT / "dist")
    print(f"Wrote static site to {out}")


if __name__ == "__main__":
    main()
