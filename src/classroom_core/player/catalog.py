"""Material-Katalog: löst veröffentlichte URLs im Webroot in Material-Objekte auf.

- /klasse-…/apps/<datei>.html  -> Player `lernapp` (bestehende HTML-Lernapps)
- /klasse-…/kurse/<slug>/      -> Player `h5p` (H5P-Kurse, Phase 4)

sha256 über die veröffentlichten Bytes bzw. den Verzeichnis-Hash des Kurses —
derselbe Stand ergibt immer dieselbe Version. Die Version kommt aus dem
Katalog-Eintrag der Position (`v`, Default "1").
"""

import hashlib
import json
import re
from pathlib import Path

from .contract import Material
from .legacy import legacy_material
from .xapi import h5p_material

_HREF_RE = re.compile(r"^/(klasse-(?:katalog|\d{2}))/apps/([a-z0-9_]+)\.html$")
_KURS_RE = re.compile(r"^/(klasse-(?:katalog|\d{2}))/kurse/([a-z0-9][a-z0-9_-]{0,63})/?$")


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
    match = _HREF_RE.fullmatch(href)
    if match:
        datei = Path(webroot) / match.group(1) / "apps" / f"{match.group(2)}.html"
        try:
            data = datei.read_bytes()
        except OSError:
            return None
        return legacy_material(
            f"lernapp:{match.group(2)}", version, hashlib.sha256(data).hexdigest(),
            match.group(2).replace("_", " "),
        )
    match = _KURS_RE.fullmatch(href)
    if match:
        verzeichnis = Path(webroot) / match.group(1) / "kurse" / match.group(2)
        digest = _verzeichnis_sha256(verzeichnis)
        if digest is None:
            return None
        return h5p_material(f"h5p:{match.group(2)}", version, digest, match.group(2).replace("-", " "))
    return None
