"""Inhaltstyp Kompetenztest (`classroom.test/1`): beschreiben, ausliefern und auswerten.

Ein Kompetenztest ist eine JSON-Datei `klasse-NN/tests/<name>.json` ohne ausführbaren Inhalt.
Er besteht aus Kompetenzen (z. B. den Nummern eines Selbstdiagnosebogens) mit je einer oder
mehreren Aufgaben. Das Format weiß nichts von Selbstdiagnosen, Codes oder Aufträgen und lässt
sich deshalb überall einsetzen, wo Classroom Übungen anbietet. Beschreibung: docs/kompetenztest.md

Die reinen Funktionen `ausgabe` und `auswerten` wählen beziehungsweise werten eine Fassung.
Die HTTP-Schicht verwendet dafür serverseitige Versuche aus `kompetenztest_attempts.py`: Der Browser
erhält keine Seed-Datei und kann einen Versuch nur einmal auswerten. Lösungen verlassen den Server
erst mit der Auswertung. Antworttexte werden nicht gespeichert.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from .antwortvergleich import _glatt, menge, richtig, zahlen

SCHEMA = "classroom.test/1"
PLAYER_TEST = "test"
MAX_BYTES = 512 * 1024
MAX_SEED = 2**31 - 1
MAX_ANTWORT = 200
BESTANDEN = Fraction(4, 5)     # Anteil der Punkte, ab dem auch mehrere Fehler erlaubt sind

Kennung = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")]
Kurz = Annotated[str, Field(min_length=1, max_length=300)]
Lang = Annotated[str, Field(min_length=1, max_length=1500)]
Zahl = Annotated[int, Field(ge=-100_000, le=100_000)]
Klein = Annotated[int, Field(ge=1, le=40)]


class TestFehler(ValueError):
    """Ungültige Testdatei oder ungültige Eingabe."""

    __test__ = False           # kein pytest-Testfall


class _Modell(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, coerce_numbers_to_str=True)


# ---------------------------------------------------------------- Grafiken (nur Daten, gezeichnet im Browser)

class Punktefeld(_Modell):
    art: Literal["punktefeld"]
    zeilen: Klein
    spalten: Klein
    teilung: Klein | None = None       # senkrechte Teilung nach so vielen Spalten


class Flaeche(_Modell):
    """Rechteck mit Teilflächen; `felder` zeigt Zahlen im Inneren (Malkreuz), leer = nur Seiten."""
    art: Literal["flaeche"]
    oben: tuple[Zahl, ...] = Field(min_length=1, max_length=4)
    links: tuple[Zahl, ...] = Field(min_length=1, max_length=4)
    felder: tuple[str, ...] = Field(default=(), max_length=16)


class Rechenstrich(_Modell):
    art: Literal["rechenstrich"]
    knoten: tuple[Zahl, ...] = Field(min_length=2, max_length=20)
    spruenge: tuple[Annotated[str, Field(max_length=12)], ...] = Field(default=(), max_length=19)


class Graph(_Modell):
    """y = a · (x − h)^n + k"""
    a: Annotated[float, Field(ge=-20, le=20)] = 1
    n: Annotated[int, Field(ge=-6, le=6)]
    h: Annotated[float, Field(ge=-20, le=20)] = 0
    k: Annotated[float, Field(ge=-20, le=20)] = 0
    name: Annotated[str, Field(max_length=3)] = ""


class Koordinaten(_Modell):
    art: Literal["koordinaten"]
    x: tuple[Annotated[int, Field(ge=-20, le=20)], Annotated[int, Field(ge=-20, le=20)]]
    y: tuple[Annotated[int, Field(ge=-20, le=20)], Annotated[int, Field(ge=-20, le=20)]]
    graphen: tuple[Graph, ...] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def _bereiche(self):
        if self.x[0] >= self.x[1] or self.y[0] >= self.y[1]:
            raise ValueError("Koordinatenbereich ist leer.")
        return self


class Tabelle(_Modell):
    art: Literal["tabelle"]
    kopf: tuple[Annotated[str, Field(max_length=80)], ...] = Field(min_length=1, max_length=8)
    zeilen: tuple[tuple[Annotated[str, Field(max_length=120)], ...], ...] = Field(max_length=20)


class Klassendiagramm(_Modell):
    art: Literal["klasse"]
    name: Kurz
    attribute: tuple[Kurz, ...] = Field(default=(), max_length=10)
    methoden: tuple[Kurz, ...] = Field(default=(), max_length=10)


Grafik = Annotated[Union[Punktefeld, Flaeche, Rechenstrich, Koordinaten, Tabelle, Klassendiagramm],
                   Field(discriminator="art")]


# ---------------------------------------------------------------- Aufgaben

class _Aufgabe(_Modell):
    text: Lang
    kompetenz: Kurz | None = None      # Ich-kann-Satz, wenn eine Nummer mehrere Kompetenzen prüft
    code: Annotated[str, Field(max_length=3000)] | None = None
    grafik: Grafik | None = None
    erklaerung: Lang | None = None


FehlerID = Annotated[str, Field(pattern=r"^F-[A-Z]{2,5}-\d{2}$")]


class Falsch(_Modell):
    """Typische falsche Eingabe mit dem Fehler, der zu ihr führt."""
    wert: Annotated[str, Field(min_length=1, max_length=MAX_ANTWORT)]
    fehler: Kurz                       # Name des Fehlers, z. B. „Übertrag vergessen“
    fehler_id: FehlerID | None = None  # Kanonische Fehlerart aus der Förderdatenbank
    hinweis: Lang | None = None


class Feld(_Modell):
    vor: Annotated[str, Field(max_length=300)] = ""
    nach: Annotated[str, Field(max_length=60)] = ""
    art: Literal["zahl", "menge", "text", "term", "code"] = "zahl"
    loesung: tuple[Annotated[str, Field(min_length=1, max_length=MAX_ANTWORT)], ...] = Field(min_length=1, max_length=12)
    falsch: tuple[Falsch, ...] = Field(default=(), max_length=12)

    @model_validator(mode="before")
    @classmethod
    def _einzelne_loesung(cls, value):
        if isinstance(value, Mapping) and isinstance(value.get("loesung"), (str, int)):
            return {**value, "loesung": [value["loesung"]]}
        return value

    @model_validator(mode="after")
    def _lesbar(self):
        if self.art == "zahl" and any(not zahlen(x) for x in self.loesung):
            raise ValueError(f"Lösung ist keine Zahl: {self.loesung}")
        if self.art == "menge" and any(menge(x) is None for x in self.loesung):
            raise ValueError(f"Lösung ist keine Zahlenmenge: {self.loesung}")
        for i, f in enumerate(self.falsch):
            if richtig(self.art, self.loesung, f.wert, self.nach):
                raise ValueError(f"Falsche Eingabe zählt als richtig: {f.wert}")
            if any(richtig(self.art, (g.wert,), f.wert, self.nach) for g in self.falsch[:i]):
                raise ValueError(f"Falsche Eingabe gehört zu zwei Fehlern: {f.wert}")
        return self


class Eingabe(_Aufgabe):
    typ: Literal["eingabe"]
    felder: tuple[Feld, ...] = Field(min_length=1, max_length=12)


class Option(_Modell):
    text: Lang
    richtig: bool = False
    hinweis: Lang | None = None        # Rückmeldung zu genau diesem Denkfehler
    fehler: Kurz | None = None         # Name des Fehlers für die Auswertung, z. B. „Übertrag vergessen“
    fehler_id: FehlerID | None = None  # Kanonische Fehlerart aus der Förderdatenbank

    @model_validator(mode="after")
    def _nur_falsche(self):
        if self.richtig and self.fehler:
            raise ValueError("Eine richtige Option hat keinen Fehler.")
        return self


class Auswahl(_Aufgabe):
    typ: Literal["auswahl"]
    optionen: tuple[Option, ...] = Field(min_length=2, max_length=10)
    mehrere: bool = False
    fest: bool = False                 # Reihenfolge nicht mischen

    @model_validator(mode="after")
    def _richtige(self):
        richtige = sum(o.richtig for o in self.optionen)
        if not richtige or (richtige != 1 and not self.mehrere):
            raise ValueError("Auswahl braucht genau eine richtige Option oder `mehrere: true`.")
        if len({o.text for o in self.optionen}) != len(self.optionen):
            raise ValueError("Doppelte Option.")
        return self


class ZuordnungZeile(_Modell):
    text: Lang
    loesung: Kurz


class Zuordnung(_Aufgabe):
    typ: Literal["zuordnung"]
    kategorien: tuple[Kurz, ...] = Field(min_length=2, max_length=8)
    zeilen: tuple[ZuordnungZeile, ...] = Field(min_length=1, max_length=12)
    fest: bool = False

    @model_validator(mode="after")
    def _kategorien(self):
        if len(set(self.kategorien)) != len(self.kategorien):
            raise ValueError("Doppelte Kategorie.")
        fehlt = {z.loesung for z in self.zeilen} - set(self.kategorien)
        if fehlt:
            raise ValueError(f"Lösung ist keine Kategorie: {sorted(fehlt)}")
        return self


class Reihenfolge(_Aufgabe):
    """Zeilen in die richtige Reihenfolge bringen; `stoerer` gehören nicht dazu."""
    typ: Literal["reihenfolge"]
    zeilen: tuple[Kurz, ...] = Field(min_length=2, max_length=12)
    stoerer: tuple[Kurz, ...] = Field(default=(), max_length=6)
    als_code: bool = False


Aufgabe = Annotated[Union[Eingabe, Auswahl, Zuordnung, Reihenfolge], Field(discriminator="typ")]
_AUFGABE = TypeAdapter(Aufgabe)


@dataclass(frozen=True)
class Kompetenz:
    id: str
    titel: str
    tipp: str | None
    aufgaben: tuple[tuple[str, tuple[Any, ...]], ...]     # (Kennung, Varianten)
    ueben: tuple[str, str, int] | None = None             # Lernapp nach einem Fehler: (App, Modus, Stufe)


@dataclass(frozen=True)
class Kompetenztest:
    titel: str
    kompetenzen: tuple[Kompetenz, ...]

    def ids(self) -> tuple[str, ...]:
        return tuple(k.id for k in self.kompetenzen)


# ---------------------------------------------------------------- Laden

_PLATZHALTER = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}\}")


def _einsetzen(value: Any, werte: Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        ganz = _PLATZHALTER.fullmatch(value)
        try:
            if ganz:                   # Zahl bleibt Zahl, z. B. in Grafiken
                return werte[ganz[1]]
            return _PLATZHALTER.sub(lambda m: str(werte[m[1]]), value)
        except KeyError as error:
            raise TestFehler(f"Variante ohne Wert für {error.args[0]!r}.") from None
    if isinstance(value, Mapping):
        return {key: _einsetzen(item, werte) for key, item in value.items()}
    if isinstance(value, list):
        return [_einsetzen(item, werte) for item in value]
    return value


def _objekt(raw: Any, felder: set[str], pflicht: set[str], ort: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping) or raw.keys() - felder or pflicht - raw.keys():
        raise TestFehler(f"{ort}: Felder fehlen oder sind unbekannt.")
    return raw


def _liste(value: Any, maximum: int, ort: str) -> list:
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise TestFehler(f"{ort}: Liste mit 1 bis {maximum} Einträgen erwartet.")
    return value


def _text(value: Any, maximum: int, ort: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise TestFehler(f"{ort}: Text mit höchstens {maximum} Zeichen erwartet.")
    return value.strip()


def _ueben(raw: Any, ort: str) -> tuple[str, str, int]:
    """Verweis auf eine Lernapp. Ob es sie gibt, prüft erst der Aufrufer mit seinem App-Katalog."""
    felder = {"app", "modus", "stufe"}
    werte = _objekt(raw, felder, felder, ort)
    app, modus, stufe = werte["app"], werte["modus"], werte["stufe"]
    if (not isinstance(app, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", app)
            or not isinstance(modus, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", modus)
            or type(stufe) is not int or not 0 <= stufe <= 99):
        raise TestFehler(f"{ort}: App, Modus oder Stufe ungültig.")
    return app, modus, stufe


def _varianten(raw: Any, ort: str) -> tuple[Any, ...]:
    if not isinstance(raw, Mapping):
        raise TestFehler(f"{ort}: Objekt erwartet.")
    vorlage = {k: v for k, v in raw.items() if k not in ("id", "varianten")}
    werte = [{}]
    if "varianten" in raw:
        werte = _liste(raw["varianten"], 30, f"{ort}, Varianten")
        if any(not isinstance(w, Mapping) for w in werte):
            raise TestFehler(f"{ort}: Jede Variante ist ein Objekt mit Werten.")
    out = []
    for satz in werte:
        try:
            out.append(_AUFGABE.validate_python(_einsetzen(vorlage, satz)))
        except ValidationError as error:
            erster = error.errors()[0]
            stelle = ".".join(str(x) for x in erster["loc"])
            raise TestFehler(f"{ort}, {stelle}: {erster['msg']}") from None
    return tuple(out)


def pruefe_test(raw: Any) -> Kompetenztest:
    """Testbeschreibung vollständig prüfen, auch jede Variante. TestFehler nennt die Stelle."""
    obj = _objekt(raw, {"schema", "titel", "kompetenzen"}, {"schema", "titel", "kompetenzen"}, "Test")
    if obj["schema"] != SCHEMA:
        raise TestFehler(f"Schema {SCHEMA} erwartet.")
    kompetenzen, kennungen = [], set()
    for eintrag in _liste(obj["kompetenzen"], 80, "Kompetenzen"):
        k = _objekt(eintrag, {"id", "titel", "tipp", "ueben", "aufgaben"}, {"id", "titel", "aufgaben"}, "Kompetenz")
        kid = str(k["id"])
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", kid) or kid in kennungen:
            raise TestFehler(f"Ungültige oder doppelte Kompetenz: {kid!r}.")
        kennungen.add(kid)
        aufgaben = tuple((str(i), _varianten(a, f"Kompetenz {kid}, Aufgabe {i}"))
                         for i, a in enumerate(_liste(k["aufgaben"], 12, f"Kompetenz {kid}"), 1))
        kompetenzen.append(Kompetenz(
            id=kid, titel=_text(k["titel"], 300, f"Kompetenz {kid}, Titel"), aufgaben=aufgaben,
            tipp=_text(k["tipp"], 500, f"Kompetenz {kid}, Tipp") if k.get("tipp") else None,
            ueben=_ueben(k["ueben"], f"Kompetenz {kid}, Übung") if "ueben" in k else None))
    return Kompetenztest(_text(obj["titel"], 200, "Titel"), tuple(kompetenzen))


@lru_cache(maxsize=32)
def lade_test(data: bytes) -> Kompetenztest:
    """Testdatei lesen; unveränderte Bytes werden nur einmal geprüft."""
    if len(data) > MAX_BYTES:
        raise TestFehler("Testdatei ist zu groß.")
    try:
        raw = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise TestFehler("Testdatei ist kein JSON.") from None
    return pruefe_test(raw)


def _richtig(feld: Feld, eingabe: str) -> bool:
    return richtig(feld.art, feld.loesung, eingabe, feld.nach)


# ---------------------------------------------------------------- Ausgabe und Auswertung

def _rueckmeldung(x: Option | Falsch) -> str:
    """„Fehlername. Hinweis“ oder das, was davon angegeben ist."""
    return " ".join(t for t in (f"{x.fehler}." if x.fehler else "", x.hinweis or "") if t)


def _erkannt(treffer: Iterable[Option | Falsch]) -> dict[str, list[str]]:
    treffer = list(treffer)
    return {"hinweise": list(dict.fromkeys(filter(None, map(_rueckmeldung, treffer)))),
            "fehler": [x.fehler for x in treffer if x.fehler],
            "fehler_ids": list(dict.fromkeys(x.fehler_id for x in treffer if x.fehler_id))}


def _auswahl(test: Kompetenztest, kennungen: Iterable[str] | None) -> list[Kompetenz]:
    if kennungen is None:
        return list(test.kompetenzen)
    gesucht = set(kennungen)
    if not gesucht or gesucht - set(test.ids()):
        raise TestFehler("Unbekannte Kompetenz.")
    return [k for k in test.kompetenzen if k.id in gesucht]


def _fassung(test, kennungen, seed):
    """Je Aufgabe: (Kompetenz, Schlüssel, Variante, gemischte Positionen). Nur vom Seed abhängig."""
    if type(seed) is not int or not 0 <= seed <= MAX_SEED:
        raise TestFehler("Ungültiger Seed.")
    for k in _auswahl(test, kennungen):
        for nummer, varianten in k.aufgaben:
            schluessel = f"{k.id}/{nummer}"
            zufall = random.Random(f"{seed}:{schluessel}")
            aufgabe = varianten[zufall.randrange(len(varianten))]
            anzahl = (len(aufgabe.optionen) if aufgabe.typ == "auswahl"
                      else len(aufgabe.zeilen) if aufgabe.typ == "zuordnung"
                      else len(aufgabe.zeilen) + len(aufgabe.stoerer) if aufgabe.typ == "reihenfolge" else 0)
            folge = list(range(anzahl))
            if not getattr(aufgabe, "fest", False):
                zufall.shuffle(folge)
                if aufgabe.typ == "reihenfolge" and folge == list(range(anzahl)):
                    folge.reverse()    # nie schon gelöst anzeigen
            yield k, schluessel, aufgabe, folge


def _nur_bruch(feld: Feld) -> bool:
    return feld.art == "term" and all(re.fullmatch(r"-?[0-9]+/[0-9]+", _glatt(x)) for x in feld.loesung)


def ausgabe(test: Kompetenztest, kennungen: Iterable[str] | None, seed: int) -> dict[str, Any]:
    """Fassung für Lernende, ohne Lösungen, Erklärungen und Hinweise."""
    out: dict[str, dict] = {}
    for k, schluessel, a, folge in _fassung(test, kennungen, seed):
        eintrag: dict[str, Any] = {"id": schluessel, "typ": a.typ, "text": a.text}
        for name in ("kompetenz", "code"):
            if getattr(a, name):
                eintrag[name] = getattr(a, name)
        if a.grafik:
            eintrag["grafik"] = a.grafik.model_dump(mode="json")
        if a.typ == "eingabe":
            # `bruch` ändert nur die Eingabehilfe: Hochzahlen helfen bei „Schreibe 0,75 als Bruch“ nicht.
            eintrag["felder"] = [{"vor": f.vor, "nach": f.nach, "art": f.art, **({"bruch": True} if _nur_bruch(f) else {})}
                                 for f in a.felder]
        elif a.typ == "auswahl":
            eintrag.update(optionen=[a.optionen[i].text for i in folge], mehrere=a.mehrere)
        elif a.typ == "zuordnung":
            eintrag.update(kategorien=list(a.kategorien), zeilen=[a.zeilen[i].text for i in folge])
        else:
            alle = (*a.zeilen, *a.stoerer)
            eintrag.update(zeilen=[alle[i] for i in folge], als_code=a.als_code, stoerer=bool(a.stoerer))
        out.setdefault(k.id, {"id": k.id, "titel": k.titel, "aufgaben": []})["aufgaben"].append(eintrag)
    return {"titel": test.titel, "seed": seed, "kompetenzen": list(out.values())}


def _indizes(antwort: Any, anzahl: int, plaetze: int, *, leer: bool = False) -> list[int | None] | None:
    """Positionen vollständig prüfen; ``None`` bedeutet eine ungültige Antwortstruktur."""
    if not isinstance(antwort, list) or len(antwort) > plaetze:
        return None
    out: list[int | None] = []
    for wert in antwort:
        if wert is None and leer:
            out.append(None)
        elif type(wert) is int and 0 <= wert < anzahl:
            out.append(wert)
        else:
            return None
    return out


def _werte_aufgabe(a, folge: list[int], antwort: Any) -> dict[str, Any]:
    if a.typ == "eingabe":
        eingaben = antwort if isinstance(antwort, list) else []
        strukturell_gueltig = isinstance(antwort, list) and len(antwort) <= len(a.felder)
        felder = [strukturell_gueltig and i < len(eingaben) and isinstance(eingaben[i], str)
                  and len(eingaben[i]) <= MAX_ANTWORT and _richtig(f, eingaben[i])
                  for i, f in enumerate(a.felder)]
        treffer = [next((x for x in f.falsch if richtig(f.art, (x.wert,), eingaben[i], f.nach)), None)
                   for i, f in enumerate(a.felder) if f.falsch and strukturell_gueltig and not felder[i]
                   and i < len(eingaben) and isinstance(eingaben[i], str) and len(eingaben[i]) <= MAX_ANTWORT]
        return {"felder": felder, "loesung": [f"{f.vor} {f.loesung[0]} {f.nach}".strip() for f in a.felder],
                **_erkannt(filter(None, treffer))}
    if a.typ == "auswahl":
        indizes = _indizes(antwort, len(folge), len(folge))
        strukturell_gueltig = (indizes is not None and len(indizes) == len(set(indizes))
                               and (a.mehrere or len(indizes) <= 1))
        gewaehlt = {folge[i] for i in indizes or [] if i is not None}
        korrekt = strukturell_gueltig and gewaehlt == {i for i, o in enumerate(a.optionen) if o.richtig}
        return {"felder": [korrekt], "loesung": [o.text for o in a.optionen if o.richtig],
                **_erkannt(a.optionen[i] for i in sorted(gewaehlt) if not a.optionen[i].richtig)}
    if a.typ == "zuordnung":
        gewaehlt = _indizes(antwort, len(a.kategorien), len(folge), leer=True)
        if gewaehlt is None:
            felder = [False] * len(folge)
        else:
            gewaehlt += [None] * (len(folge) - len(gewaehlt))
            felder = [x is not None and a.kategorien[x] == a.zeilen[i].loesung
                      for x, i in zip(gewaehlt, folge, strict=True)]
        return {"felder": felder, "loesung": [f"{a.zeilen[i].text} → {a.zeilen[i].loesung}" for i in folge]}
    alle = (*a.zeilen, *a.stoerer)
    indizes = _indizes(antwort, len(folge), len(folge))
    strukturell_gueltig = indizes is not None and len(indizes) == len(set(indizes))
    gelegt = [alle[folge[i]] for i in indizes or [] if i is not None]
    return {"felder": [strukturell_gueltig and gelegt == list(a.zeilen)],
            "loesung": list(a.zeilen), "als_code": a.als_code}


def bestanden(richtig: int, gesamt: int) -> bool:
    """Ein Fehler ist immer erlaubt, mehrere nur ab 80 % der Punkte. Ganz ohne Punkt gilt nichts als gezeigt."""
    return richtig > 0 and (gesamt - richtig <= 1 or Fraction(richtig, gesamt) >= BESTANDEN)


def auswerten(test: Kompetenztest, kennungen: Iterable[str] | None, seed: int, antworten: Any) -> dict[str, Any]:
    """Antworten `{"<kompetenz>/<nr>": [...]}` werten. Fehlende oder unlesbare Antworten zählen als falsch."""
    if not isinstance(antworten, dict) or len(antworten) > 1000:
        raise TestFehler("Antworten müssen ein Objekt sein.")
    out: dict[str, dict] = {}
    for k, schluessel, a, folge in _fassung(test, kennungen, seed):
        ergebnis = _werte_aufgabe(a, folge, antworten.get(schluessel))
        ergebnis = {"id": schluessel, "richtig": all(ergebnis["felder"]), **ergebnis}
        if a.erklaerung:
            ergebnis["erklaerung"] = a.erklaerung
        eintrag = out.setdefault(k.id, {"id": k.id, "titel": k.titel, "richtig": 0, "gesamt": 0, "aufgaben": []})
        eintrag["richtig"] += sum(ergebnis["felder"])
        eintrag["gesamt"] += len(ergebnis["felder"])
        eintrag["aufgaben"].append(ergebnis)
        if k.tipp:
            eintrag["tipp"] = k.tipp
        if k.ueben:
            eintrag["ueben"] = dict(zip(("app", "modus", "stufe"), k.ueben, strict=True))
    for eintrag in out.values():
        eintrag["bestanden"] = bestanden(eintrag["richtig"], eintrag["gesamt"])
        if eintrag["bestanden"]:
            eintrag.pop("ueben", None)
    kompetenzen = list(out.values())
    return {"kompetenzen": kompetenzen, "richtig": sum(k["richtig"] for k in kompetenzen),
            "gesamt": sum(k["gesamt"] for k in kompetenzen)}


def spielaufgaben(test: Kompetenztest, seed: int) -> list[dict[str, Any]]:
    """Gezogene Aufgaben samt Lösungen für einen Spieledienst, nur von Server zu Server weitergeben.

    `ansicht` ist die Fassung für Lernende, alles andere bleibt bis zur Auflösung geheim. Aufgaben, die sich
    nicht als ein gemeinsames Antwortbild zeigen lassen (Reihenfolge, mehrere richtige Optionen), entfallen."""
    ansichten = {a["id"]: a for k in ausgabe(test, None, seed)["kompetenzen"] for a in k["aufgaben"]}
    leer = {a["id"]: a for k in auswerten(test, None, seed, {})["kompetenzen"] for a in k["aufgaben"]}
    out = []
    for k, schluessel, a, folge in _fassung(test, None, seed):
        if a.typ == "eingabe":
            wertung = {"felder": [{"art": f.art, "nach": f.nach, "loesung": list(f.loesung)} for f in a.felder]}
        elif a.typ == "auswahl" and not a.mehrere:
            wertung = {"indizes": [next(p for p, i in enumerate(folge) if a.optionen[i].richtig)],
                       "hinweise": [_rueckmeldung(a.optionen[i]) for i in folge]}
        elif a.typ == "zuordnung":
            wertung = {"indizes": [a.kategorien.index(a.zeilen[i].loesung) for i in folge]}
        else:
            continue
        out.append({"id": k.id, "titel": k.titel, "ansicht": ansichten[schluessel], "wertung": wertung,
                    "loesung": leer[schluessel]["loesung"], "erklaerung": a.erklaerung or ""})
    return out


def neuer_seed() -> int:
    return random.SystemRandom().randrange(MAX_SEED + 1)


def anfrage(payload: Any) -> tuple[list[str] | None, str | None, Any]:
    """(Kompetenzen, serverseitige Versuchkennung, Antworten) aus dem Request-Body."""
    if not isinstance(payload, dict):
        raise TestFehler("JSON-Objekt erwartet.")
    if "seed" in payload:
        raise TestFehler("Der Seed wird nicht mehr vom Client akzeptiert.")
    kennungen = payload.get("kompetenzen")
    if kennungen is not None and (not isinstance(kennungen, list) or len(kennungen) > 80
                                  or not all(isinstance(k, str) for k in kennungen)):
        raise TestFehler("Ungültige Kompetenzen.")
    attempt = payload.get("attempt")
    if attempt is not None and not isinstance(attempt, str):
        raise TestFehler("Ungültiger Testversuch.")
    return kennungen, attempt, payload.get("antworten")


# ---------------------------------------------------------------- Fundort

def test_bytes(settings, klasse: str, name: str) -> bytes | None:
    """Testdatei aus dem aktiven Release der Klasse, sonst aus dem Webroot."""
    from .catalog.release import ReleaseError
    from .catalog.schema_v1 import test_datei
    href = test_datei(klasse, name)
    if href is None:
        return None
    try:
        if klasse in (getattr(settings, "catalog_release_classes", ()) or ()):
            from .view_releases import _selection, read_artifact
            _, directory, _, selected, _, _, envelope = _selection(
                settings.release_root, klasse, "material", None, False)
            artifact = envelope.artifacts.get(href)
            return read_artifact(directory, selected, href, artifact) if artifact else None
        path = Path(settings.webroot) / href
        return path.read_bytes() if path.stat().st_size <= MAX_BYTES else None
    except (OSError, ReleaseError):
        return None
