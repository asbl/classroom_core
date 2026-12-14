"""Konsistente SQLite-Sicherung ueber die Online-Backup-API (laeuft neben dem Betrieb).

Aufruf: python -m classroom_core.backup ZIELVERZEICHNIS
Erzeugt ZIELVERZEICHNIS/<Datenbankname>-<UTC-Zeitstempel>.sqlite3.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
import sys
import time
from pathlib import Path

from .config import Settings
from .instances import check_instance, readonly, verify


def main() -> int:
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/backup")
    dest.mkdir(parents=True, exist_ok=True)
    settings = Settings.from_env()
    check_instance(settings)
    source = settings.database
    target = dest / time.strftime(f"{source.stem}-%Y%m%dT%H%M%SZ.sqlite3", time.gmtime())
    with closing(readonly(source)) as src:
        target.touch(mode=0o600, exist_ok=False)
        try:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                verify(dst)
        except Exception:
            target.unlink()
            raise
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
