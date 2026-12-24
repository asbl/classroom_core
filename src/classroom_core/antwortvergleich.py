"""Antworten vergleichen: Zahlen, Zahlenmengen, Terme, Text und Code.

Nur Standardbibliothek und ohne Bezug zum übrigen Paket: Der Spieledienst `spiele-fernsteuerung` enthält eine
unveränderte Kopie dieser Datei, damit Auftrag und Klassenspiel gleich werten. Gemeinsame Beispiele stehen in
`tests/antwortfaelle.json`. Nach einer Änderung beide Dateien dort ersetzen.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from fractions import Fraction

_HOCH = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻ⁿ", "0123456789-n")
_GANZ = r"[0-9]{1,30}"


def _glatt(value: str) -> str:
    value = re.sub(r"[\s   ]+", "", value)
    return re.sub(r"[−–‐‑]", "-", value)


def _eine_zahl(value: str) -> set[Fraction]:
    vorzeichen = -1 if value.startswith("-") else 1
    value = value.lstrip("+-") if value[:1] in ("+", "-") and value[1:2] not in ("+", "-") else value
    if re.fullmatch(_GANZ, value):
        return {vorzeichen * Fraction(int(value))}
    out = set()
    if re.fullmatch(r"[1-9][0-9]{0,2}(?:\.[0-9]{3})+(?:,[0-9]{1,30})?", value):      # 15.096
        out.add(vorzeichen * Fraction(value.replace(".", "").replace(",", ".")))
    if re.fullmatch(_GANZ + r"[.,][0-9]{1,30}", value):
        out.add(vorzeichen * Fraction(value.replace(",", ".")))
    return out


def zahlen(value: str) -> set[Fraction]:
    """Mögliche Zahlenwerte einer Eingabe: 15 096, 15.096, -0,5, 3/4. Leer, wenn keine Zahl."""
    value = _glatt(value).removesuffix("%")
    teile = value.split("/")
    if len(teile) == 1:
        return _eine_zahl(value)
    if len(teile) != 2:
        return set()
    return {z / n for z in _eine_zahl(teile[0]) for n in _eine_zahl(teile[1]) if n}


def menge(value: str) -> frozenset[Fraction] | None:
    """Eindeutige Zahlenmenge; mehrdeutige Tausender-/Dezimalpunkte werden abgelehnt."""
    out = set()
    for teil in re.split(r";|\bund\b", value):
        teil = _glatt(teil)
        plusminus = teil.startswith("±")
        werte = zahlen(teil.removeprefix("±"))
        if len(werte) != 1:
            return None
        wert = next(iter(werte))
        out |= {wert, -wert} if plusminus else {wert}
    return frozenset(out)


def _term(value: str) -> str:
    """Schreibweisen eines Terms angleichen: 3⁶ = 3^6 = 3^(6), · = *, 8·x = 8x, 1,6 = 1.6."""
    value = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻ⁿ]+", lambda m: "^" + m[0].translate(_HOCH), _glatt(value)).lower()
    value = value.replace("**", "^").translate(str.maketrans("·⋅×:,{}", "***/.()"))
    value = re.sub(r"\^\((-?[0-9a-z]+)\)", r"^\1", value)
    return re.sub(r"(?<=[0-9])\*(?=[a-z(])", "", value)


def richtig(art: str, loesungen: Iterable[str], eingabe: str, einheit: str = "") -> bool:
    """Passt die Eingabe zu einer der Lösungen? `einheit` darf bei Zahlen mitgeschrieben sein."""
    if not eingabe.strip():
        return False
    if art == "zahl":
        text, einheit = _glatt(eingabe), _glatt(einheit)
        werte = zahlen(text.removesuffix(einheit) if einheit else text)
        return any(werte & zahlen(x) for x in loesungen)
    if art == "menge":
        wert = menge(eingabe)
        return wert is not None and any(wert == menge(x) for x in loesungen)
    if art == "term":
        return _term(eingabe) in {_term(x) for x in loesungen}
    if art == "code":
        def gleich(x):
            return re.sub(r"\s+", "", x).replace("'", '"')
        return gleich(eingabe) in {gleich(x) for x in loesungen}

    def wort(x):
        return " ".join(x.split()).casefold().rstrip(".")
    return wort(eingabe) in {wort(x) for x in loesungen}
