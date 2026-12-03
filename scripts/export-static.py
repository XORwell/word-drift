#!/usr/bin/env python3
"""Write the explorer's data snapshot into site/, or check that it is current.

The static deployment (GitHub Pages) serves ``site/graph-core.json``,
``site/graph-detail.json`` and ``site/graph-distribution.json`` as plain files.  They are build products of the
Turtle sources, and nothing rebuilds them on deploy, so they have to be
regenerated and committed whenever ``ontology/``, ``examples/``, ``data/``,
``graph_builder.py`` or the distribution builder in ``app.py`` change.

Usage:
    python scripts/export-static.py           # rewrite the snapshot
    python scripts/export-static.py --check   # exit 1 if the snapshot is stale
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare only; exit 1 if a file in site/ differs from a fresh build",
    )
    args = parser.parse_args()

    import app  # loads the sources and builds the documents

    stale = []
    for name, fresh in app.explorer_documents().items():
        target = ROOT / "site" / name
        current = target.read_bytes() if target.exists() else None
        if current == fresh:
            print(f"up to date: site/{name}")
            continue
        stale.append(name)
        if args.check:
            print(f"STALE: site/{name} differs from a fresh build", file=sys.stderr)
        else:
            target.write_bytes(fresh)
            print(f"wrote site/{name} ({len(fresh)} bytes)")

    if args.check and stale:
        print("run `make export` and commit the result", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
