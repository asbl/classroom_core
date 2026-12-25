"""Offline-Probe der Materialübernahme in eine neue Classroom-Datenbank."""

import argparse
import base64
import hmac
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import InvalidToken

from . import codes, instances
from .config import Settings
from .db import connect


def _snapshot(path, target):
    target.touch(mode=0o600, exist_ok=False)
    with closing(instances.readonly(path)) as source, closing(sqlite3.connect(target)) as db:
        source.backup(db)
        instances.verify(db)


def _rekey(db, source, target, confirmed):
    verified = unsealed = revoked_only = 0
    for ident, digest, encrypted, revoked in db.execute(
            "SELECT id, hash, lti_code_enc, revoked FROM codes").fetchall():
        if encrypted is None:
            # Gesperrte Alt-Codes bleiben nur als gesperrte Zeile bis zum Ablauf erhalten.
            if revoked == 1:
                revoked_only += 1
                continue
            unsealed += 1
            continue
        try:
            plain = codes.open_code(encrypted, source.seal_key)
        except InvalidToken:
            raise RuntimeError("Material-Code mit Quellschlüssel nicht lesbar") from None
        if not codes.is_valid_format(plain) or not hmac.compare_digest(
                digest, codes.hash_code(plain, source.code_pepper)):
            raise RuntimeError("Material-Code nicht verifizierbar")
        sealed = codes.seal_code(plain, target.seal_key)
        if codes.open_code(sealed, target.seal_key) != plain:
            raise RuntimeError("Zielschlüssel nicht verifizierbar")
        db.execute("UPDATE codes SET hash=?, lti_code_enc=? WHERE id=?",
                   (codes.hash_code(plain, target.code_pepper), sealed, ident))
        verified += 1
    if unsealed and (source.code_pepper != target.code_pepper or not (confirmed or verified)):
        raise RuntimeError(f"{unsealed} Codes ohne überprüfbare Übernahme. Keine Zieldatei erstellt.")
    return verified, unsealed, revoked_only


def stage(source: Settings, target: Settings, destination: Path):
    if source.product not in ("legacy", "material") or target.product != "classroom":
        raise ValueError("Materialquelle und Classroom-Ziel erforderlich")
    if not source.code_pepper or not target.code_pepper:
        raise ValueError("Beide Code-Schlüssel erforderlich")
    if any(destination.resolve().is_relative_to(s.data_dir.resolve()) for s in (source, target)):
        raise ValueError("Das Ziel muss außerhalb der beiden Datenverzeichnisse liegen")
    instances.check_instance(source)
    instances.check_instance(target)
    destination.mkdir(parents=True, mode=0o700, exist_ok=False)
    with TemporaryDirectory(dir=destination) as tmp:
        material, classroom = Path(tmp) / "material.sqlite3", Path(tmp) / "classroom.sqlite3"
        _snapshot(source.database, material)
        _snapshot(target.database, classroom)
        with closing(instances.readonly(material)) as db:
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            known = {*instances.MATERIAL, *instances.CLASSROOM, *instances.FLUECHTIG, "teacher_settings", "sqlite_sequence"}
            if source.product == "material":
                known.add("instance_info")
            if "codes" not in tables or tables - known:
                raise RuntimeError("Fehlender oder unbekannter Materialbestand")
        with closing(connect(material)) as db, db:
            instances.verify(db)
            verified, unsealed, revoked_only = _rekey(db, source, target, source.product == "material")
        with closing(connect(classroom)) as db, db:
            if db.execute("SELECT material_key FROM instance_info").fetchone()[0] is not None:
                raise RuntimeError("Bereits übernommene Classroom-Instanz")
            if any(db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() for table in instances.MATERIAL):
                raise RuntimeError("Classroom enthält bereits Materialdaten")
            instances._plugin_tokens(db, target.seal_key, target.seal_key)
            instances.copy_rows(db, "material", material, include_settings=False)
            db.execute("UPDATE instance_info SET material_key=?", (instances.key_check(target),))
            instances.verify(db)
            counts = {table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                      for table in instances.MATERIAL}
        # Geschlossene, eigenständige SQLite-Datei veröffentlichen, niemals bestehende Dateien ersetzen.
        with closing(instances.readonly(classroom)) as db:
            instances.verify(db)
        if Path(str(classroom) + "-wal").exists() and Path(str(classroom) + "-wal").stat().st_size:
            raise RuntimeError("Datenbank enthält noch nicht übernommene WAL-Seiten")
        os.link(classroom, destination / classroom.name)
    return {"tables": counts, "verified": verified, "unchanged_hash_only": unsealed,
            "revoked_hash_only": revoked_only}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Datenordner der Materialkopie")
    parser.add_argument("destination", type=Path, help="Neuer, noch nicht existierender Ordner")
    parser.add_argument("--source-product", choices=("legacy", "material"), required=True)
    parser.add_argument("--source-pepper-file", type=Path, required=True)
    parser.add_argument("--source-state-key-file", type=Path)
    args = parser.parse_args()
    target = Settings.from_env()
    source = replace(target, product=args.source_product, data_dir=args.source,
                     code_pepper=args.source_pepper_file.read_text().strip(),
                     lti_state_key=base64.b64decode(args.source_state_key_file.read_bytes().strip(), validate=True)
                     if args.source_state_key_file else b"")
    print(json.dumps(stage(source, target, args.destination), sort_keys=True))


if __name__ == "__main__":
    main()
