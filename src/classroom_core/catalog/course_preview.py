"""Kompatibilitätszugriff auf den H5P-Kursimport-Adapter.

Neue Aufrufer verwenden :mod:`classroom_core.plugin_adapters.course_import`.
Dieser Modulname bleibt für bestehende Katalog- und Release-Integrationen erhalten.
"""

from __future__ import annotations

from typing import Any

COURSE_PREVIEW_SCHEMA = "h5p-courses.preview/1"
COURSE_PREVIEW_PRODUCER = "h5p-courses"


def from_course_preview(payload: Any, *, scope: str = "kurse"):
    """Delegiert an den versionierten Adapter, ohne dessen API zu verändern."""
    from ..plugin_adapters.course_import.h5p_courses import (
        from_course_preview as import_h5p_course,
    )

    return import_h5p_course(payload, scope=scope)


__all__ = ["COURSE_PREVIEW_PRODUCER", "COURSE_PREVIEW_SCHEMA", "from_course_preview"]
