"""Formatadapter für die Auflösung veröffentlichter Material-URLs."""

import hashlib
import json
from pathlib import Path

from ...catalog.schema_v1 import h5p_id, kurs_pfad, lernapp_id, lernapp_pfad
from ...player.contract import Material
from .legacy import legacy_material
from .xapi import h5p_material


def _verzeichnis_sha256(verzeichnis: Path) -> str | None:
    try:
        eintraege = sorted(
            (str(p.relative_to(verzeichnis)), hashlib.sha256(p.read_bytes()).hexdigest())
            for p in verzeichnis.rglob("*") if p.is_file()
        )
    except OSError:
        return None
    if not eintraege:
        return None
    return hashlib.sha256(json.dumps(eintraege, ensure_ascii=False).encode("utf-8")).hexdigest()


def legacy_material_fuer_href(webroot: str, href: str, version: str = "1") -> Material | None:
    """Löst ausschließlich klassische HTML-Lernapps auf."""
    app = lernapp_pfad(href or "")
    if not app:
        return None
    name, pfad = app
    try:
        data = (Path(webroot) / pfad.lstrip("/")).read_bytes()
    except OSError:
        return None
    return legacy_material(lernapp_id(name), version, hashlib.sha256(data).hexdigest(),
                           name.replace("_", " "))


def h5p_material_fuer_href(webroot: str, href: str, version: str = "1") -> Material | None:
    """Löst ausschließlich H5P-Kursverzeichnisse auf."""
    kurs = kurs_pfad(href or "")
    if not kurs:
        return None
    klasse, slug = kurs
    digest = _verzeichnis_sha256(Path(webroot) / klasse / "kurse" / slug)
    if digest is None:
        return None
    return h5p_material(h5p_id(slug), version, digest, slug.replace("-", " "))


def material_fuer_href(webroot: str, href: str, version: str = "1") -> Material | None:
    """Kompatibilitätsfunktion für Aufrufer des früheren gemeinsamen Katalogs."""
    return (legacy_material_fuer_href(webroot, href, version)
            or h5p_material_fuer_href(webroot, href, version))
