"""Consistent copy of the database while the server is running.

    python -m pandora_server.tools.backup /data/backup.sqlite

Uses SQLite's online backup, so the copy is complete and consistent even though the live
database is in WAL mode and being written to. The source defaults to
``$PANDORA_DATA_DIR/pandora.sqlite``.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path


def backup(source: Path, dest: Path) -> int:
    """Copy ``source`` to ``dest``; returns the size of the copy in bytes."""
    if not source.is_file():
        raise FileNotFoundError(source)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".partial")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    os.replace(tmp, dest)
    return dest.stat().st_size


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dest", type=Path)
    ap.add_argument(
        "--source", type=Path, default=Path(os.environ.get("PANDORA_DATA_DIR") or "/data") / "pandora.sqlite"
    )
    args = ap.parse_args()
    print(f"{args.dest}: {backup(args.source, args.dest)} bytes")


if __name__ == "__main__":
    main()
