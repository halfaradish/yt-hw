"""Rebuild the bundled font outline index from an open-source Noto Sans SC VF.

Usage:
    uv run python scripts/build_outline_index.py --font path/to/NotoSansSC[wght].ttf
"""

from __future__ import annotations

import argparse
from pathlib import Path

from yt_hw.adapters.font.index import build_index_from_file, write_index_gzip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True, help="Noto Sans SC VF TTF")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("src/yt_hw/adapters/font/data/outline_index.json.gz"),
    )
    args = parser.parse_args()
    index = build_index_from_file(args.font)
    write_index_gzip(index, args.output)
    print(f"wrote {len(index)} outline signatures to {args.output}")


if __name__ == "__main__":
    main()
