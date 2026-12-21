"""Filter für bereits freigegebene Einträge einer Materialansicht."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from .config import school_year


class ViewRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str = ""
    topic: str = ""
    subtopic: str = ""
    year: str = ""
    category: Literal["", "sheets", "support", "slides", "exercises"] = ""
    order: Literal["newest", "oldest"] = "newest"
    manual: bool = False
    learning: bool = False
    include: frozenset[str] = frozenset()
    exclude: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def consistent(self):
        if self.include & self.exclude:
            raise ValueError("Ein Eintrag kann nur eine Ausnahme haben.")
        return self


def entries(lesson):
    for section in lesson["sections"]:
        yield from section["entries"]


def metadata(lesson):
    """Ergänzt fehlende Fachangaben nur bei eindeutiger Zuordnung in dieser Stunde."""
    try:
        year = str(school_year(datetime.fromisoformat(lesson.get("date", ""))))
    except ValueError:
        year = ""
    defaults = {}
    for field in ("subject", "topic", "subtopic"):
        values = {e[field] for e in entries(lesson) if e.get(field)}
        # Bei mehreren Fächern oder Themen keine untergeordneten Werte übertragen.
        if len(values) > 1:
            break
        if values:
            defaults[field] = values.pop()
    for entry in entries(lesson):
        fields = {"year": year, "category": entry.get("display", "sheets")}
        for field in ("subject", "topic", "subtopic"):
            fields[field] = entry.get(field) or defaults.get(field, "")
        yield entry, fields


def choices(outline):
    options = {key: set() for key in ("subject", "topic", "subtopic", "year", "category")}
    keys = set()
    for lesson in outline:
        for entry, fields in metadata(lesson):
            keys.add(entry["key"])
            for field, value in fields.items():
                if value:
                    options[field].add(value)
    return options, keys


def apply_rules(outline, rules, *, actions=None, extras=None):
    """Ausnahmen gelten pro Einsatz. Zusatzdaten erst nach der Auswahl anhängen."""
    result = []
    for lesson in outline:
        selected = set()
        for entry, fields in metadata(lesson):
            key = entry["key"]
            matches = all(not getattr(rules, k) or getattr(rules, k) == v for k, v in fields.items())
            if key in rules.include or (not rules.manual and matches and key not in rules.exclude):
                selected.add(key)
        sheets = {e["title"] for e in entries(lesson) if e["key"] in selected
                  and e.get("display", "sheets") in ("sheets", "support")}
        sections = []
        for section in lesson["sections"]:
            visible = []
            for entry in section["entries"]:
                if entry["key"] not in selected:
                    continue
                copy = dict(entry)
                key = copy.pop("key")
                if actions is not None and key in actions:
                    copy["action"] = actions[key]
                if extras is not None and key in extras:
                    copy.update(extras[key])
                if copy.get("sheet") not in sheets:
                    copy.pop("sheet", None)
                visible.append(copy)
            if visible:
                sections.append({**section, "entries": visible})
        if sections:
            result.append({**lesson, "sections": sections})
    return sorted(result, key=lambda lesson: lesson.get("date", ""), reverse=rules.order == "newest")
