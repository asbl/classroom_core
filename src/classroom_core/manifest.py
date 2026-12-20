"""Weiterleitung: Schema-1-Wissen liegt in `classroom_core.catalog.schema_v1` (ADR 0001).

Bestehende Importe (`from classroom_core.manifest import stunden_id`, in online-material
`app.manifest`) bleiben gültig und erhalten dieselben Funktionsobjekte. Neuer Code
importiert aus `classroom_core.catalog.schema_v1`.
"""

from .catalog.schema_v1 import (  # noqa: F401
    app_manifest,
    app_stunde,
    einsatz_key,
    einsatz_teile,
    mit_app_stunde,
    stunden_aliasse,
    stunden_id,
    stunden_zuordnen,
)
