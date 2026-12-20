"""Material-Katalog: löst veröffentlichte URLs im Webroot in Material-Objekte auf.

Webroot-Layout und Material-IDs kommen aus catalog/schema_v1.py.

- /klasse-…/apps/<datei>.html  -> Player `lernapp` (bestehende HTML-Lernapps)
- /klasse-…/kurse/<slug>/      -> Player `h5p` (H5P-Kurse, Phase 4)

sha256 über die veröffentlichten Bytes bzw. den Verzeichnis-Hash des Kurses —
derselbe Stand ergibt immer dieselbe Version. Die Version kommt aus dem
Katalog-Eintrag der Position (`v`, Default "1").
"""

import hashlib
import json
from pathlib import Path

from ..catalog.schema_v1 import h5p_id, kurs_pfad, lernapp_id, lernapp_pfad
from .contract import Material
from .legacy import legacy_material
from .xapi import h5p_material


def _verzeichnis_sha256(verzeichnis: Path) -> str | None:
    """Stabiler Inhalts-Hash eines veröffentlichten Kursverzeichnisses."""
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


def material_fuer_href(webroot: str, href: str, version: str = "1") -> Material | None:
    """Material zu einer veröffentlichten URL; None, wenn kein Katalog-Material dahinterliegt."""
    href = href or ""
    app = lernapp_pfad(href)
    if app:
        name, pfad = app
        try:
            data = (Path(webroot) / pfad.lstrip("/")).read_bytes()
        except OSError:
            return None
        return legacy_material(lernapp_id(name), version, hashlib.sha256(data).hexdigest(), name.replace("_", " "))
    kurs = kurs_pfad(href)
    if kurs:
        klasse, slug = kurs
        digest = _verzeichnis_sha256(Path(webroot) / klasse / "kurse" / slug)
        if digest is None:
            return None
        return h5p_material(h5p_id(slug), version, digest, slug.replace("-", " "))
    return None
