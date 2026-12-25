"""Inhaltstyp Kompetenztest: Format, Ausgabe ohne Lösungen, Auswertung, Katalog und Selbstdiagnose."""

import copy
import hashlib
import json
import sqlite3
from fractions import Fraction

import pytest

from classroom_core import cleanup, diagnose
from classroom_core.catalog.manifest_v1 import from_manifest_v1, normalize_paths_for_release, to_manifest_v1
from classroom_core.catalog.schema_v1 import app_versionen, pruefe_manifest_v1
from classroom_core.classroom_basis import position_url
from classroom_core.codes import create_code
from classroom_core.db import connect
from classroom_core.kompetenztest import (TestFehler, auswerten, bestanden, ausgabe, lade_test, menge, pruefe_test, zahlen,
                                          _richtig, Feld)
from classroom_core.kompetenztest_attempts import (ATTEMPT_TTL, freigabe_aus_query, start_versuch,
                                                   wert_versuch)
from classroom_core.plugin_adapters.player import resolve_material

TEST = {"schema": "classroom.test/1", "titel": "Teste dich", "kompetenzen": [
    {"id": "1", "titel": "Rechnen", "tipp": "Zerlege.", "aufgaben": [
        {"typ": "eingabe", "text": "Rechne {{a}} · 7", "erklaerung": "GEHEIM1",
         "grafik": {"art": "punktefeld", "zeilen": "{{a}}", "spalten": 7},
         "felder": [{"vor": "{{a}} · 7 =", "loesung": "{{p}}"}, {"vor": "Rest", "loesung": 0}],
         "varianten": [{"a": 3, "p": 21}, {"a": 4, "p": 28}, {"a": 5, "p": 35}]},
        {"typ": "auswahl", "text": "Welche?", "optionen": [
            {"text": "gut", "richtig": True}, {"text": "schlecht", "hinweis": "GEHEIM2"}, {"text": "falsch"}]}]},
    {"id": "2", "titel": "Ordnen", "aufgaben": [
        {"typ": "zuordnung", "text": "Ordne zu", "kategorien": ["x", "y"],
         "zeilen": [{"text": "a", "loesung": "x"}, {"text": "b", "loesung": "y"}, {"text": "c", "loesung": "y"}]},
        {"typ": "reihenfolge", "text": "Sortiere", "zeilen": ["eins", "zwei", "drei"], "stoerer": ["vier"]}]}]}


def _geaendert(pfad, wert):
    raw = copy.deepcopy(TEST)
    ziel = raw
    for teil in pfad[:-1]:
        ziel = ziel[teil]
    ziel[pfad[-1]] = wert
    return raw


def _loese(fassung):
    """Richtige Antworten nur aus dem, was Lernende sehen."""
    out = {}
    for k in fassung["kompetenzen"]:
        for a in k["aufgaben"]:
            if a["typ"] == "eingabe":
                out[a["id"]] = [str(int(a["felder"][0]["vor"].split()[0]) * 7), "0"]
            elif a["typ"] == "auswahl":
                out[a["id"]] = [a["optionen"].index("gut")]
            elif a["typ"] == "zuordnung":
                out[a["id"]] = [0 if z == "a" else 1 for z in a["zeilen"]]
            else:
                out[a["id"]] = [a["zeilen"].index(z) for z in ("eins", "zwei", "drei")]
    return out


def test_ausgabe_verraet_nichts_und_passt_zur_auswertung():
    test = pruefe_test(TEST)
    fassungen = set()
    for seed in range(40):
        fassung = ausgabe(test, None, seed)
        text = json.dumps(fassung, ensure_ascii=False)
        assert fassung == ausgabe(test, None, seed)
        assert not any(x in text for x in ("GEHEIM", "loesung", "richtig", "Zerlege", "{{"))
        fassungen.add(text)
        assert [a["zeilen"][:3] for a in fassung["kompetenzen"][1]["aufgaben"]][1] != ["eins", "zwei", "drei"]
        ergebnis = auswerten(test, None, seed, _loese(fassung))
        assert (ergebnis["richtig"], ergebnis["gesamt"]) == (7, 7)
        assert all(k["bestanden"] for k in ergebnis["kompetenzen"])
    assert len(fassungen) > 20
    # Eine einzelne Kompetenz ergibt mit demselben Seed dieselben Aufgaben wie im ganzen Test.
    assert ausgabe(test, ["2"], 5)["kompetenzen"] == ausgabe(test, None, 5)["kompetenzen"][1:]


def test_falsche_fehlende_und_unlesbare_antworten():
    test = pruefe_test(TEST)
    for antworten in ({}, {"1/1": None, "1/2": "x", "2/1": [None, True, 99], "2/2": [{}, -1]},
                      {"1/1": ["9" * 5000, 3], "1/2": [0, 1, 2], "2/1": 7, "2/2": [0] * 500}, {"fremd": [1]}):
        ergebnis = auswerten(test, None, 1, antworten)
        assert (ergebnis["richtig"], ergebnis["gesamt"]) == (0, 7)
    fassung = ausgabe(test, ["1"], 3)
    antworten = _loese(fassung)
    antworten["1/2"] = [fassung["kompetenzen"][0]["aufgaben"][1]["optionen"].index("schlecht")]
    k, = auswerten(test, ["1"], 3, antworten)["kompetenzen"]
    assert (k["richtig"], k["gesamt"], k["bestanden"], k["tipp"]) == (2, 3, True, "Zerlege.")
    assert k["aufgaben"][1]["hinweise"] == ["GEHEIM2"] and k["aufgaben"][1]["loesung"] == ["gut"]
    for kennungen, seed, antworten in ((["9"], 1, {}), ([], 1, {}), (None, -1, {}), (None, "1", {}),
                                       (None, True, {}), (None, 1, [])):
        with pytest.raises(TestFehler):
            auswerten(test, kennungen, seed, antworten)


@pytest.mark.parametrize("art,loesung,richtig,falsch", [
    ("zahl", "15096", ["15096", "15 096", "15.096", " 15096 ", "15096,0"], ["15,096", "1509", "", "x", "1e4"]),
    ("zahl", "0,008", ["0,008", "0.008", "8/1000", "1/125"], ["0,08", "8/0", "/"]),
    ("zahl", "-1/8", ["−1/8", "-0,125", "–1/8"], ["1/8", "--1/8"]),
    ("menge", "-2; 2", ["2; -2", "-2;2", "±2", "2 und −2"], ["2", "-2; 2; 0", "2;", ""]),
    ("term", "3^6", ["3^6", "3⁶", "3 ^ 6", "3**6", "3^(6)", "3^{6}"], ["36", "6^3", "729"]),
    ("term", "8/x^2", ["8/x²", "8 : x^2"], ["8x^2", "8x^-2"]),
    ("term", "2a^3", ["2a³", "2·a^3", "2*A^3"], ["a^6"]),
    ("text", "Krabat", ["krabat", " Krabat. "], ["Krabbe"]),
    ("code", 'k = K("a", 1)', ["k=K('a',1)", 'k = K( "a", 1 )'], ['k = k("a", 1)']),
])
def test_schreibweisen(art, loesung, richtig, falsch):
    feld = Feld(art=art, loesung=loesung)
    assert [x for x in richtig if not _richtig(feld, x)] == []
    assert [x for x in falsch if _richtig(feld, x)] == []


@pytest.mark.parametrize("richtig,gesamt,ergebnis", [
    (3, 3, True), (2, 3, True), (1, 3, False), (3, 4, True), (2, 4, False), (8, 10, True), (7, 10, False),
    (1, 2, True), (0, 1, False), (0, 2, False)])
def test_ein_fehler_ist_immer_erlaubt(richtig, gesamt, ergebnis):
    assert bestanden(richtig, gesamt) is ergebnis


def test_einheit_im_feld_darf_mitgeschrieben_werden():
    assert _richtig(Feld(nach="m²", loesung="12"), "12 m²")
    assert zahlen("1.331") and menge("a; b") is None
    assert menge("1.234") is None and menge("-1.234") is None
    assert menge("-1,234") == frozenset({Fraction(-1234, 1000)})


@pytest.mark.parametrize("pfad,wert", [
    (("schema",), "classroom.test/2"), (("titel",), ""), (("extra",), 1), (("kompetenzen",), []),
    (("kompetenzen", 1, "id"), "1"), (("kompetenzen", 0, "id"), "a/b"),
    (("kompetenzen", 0, "aufgaben", 0, "typ"), "skript"),
    (("kompetenzen", 0, "aufgaben", 0, "html"), "<b>"),
    (("kompetenzen", 0, "aufgaben", 0, "varianten"), [{"a": 3}]),
    (("kompetenzen", 0, "aufgaben", 0, "varianten"), [{"a": 3, "p": "viele"}]),
    (("kompetenzen", 0, "aufgaben", 0, "varianten"), [{"a": 99, "p": 1}]),
    (("kompetenzen", 0, "aufgaben", 1, "optionen", 0, "richtig"), False),
    (("kompetenzen", 0, "aufgaben", 1, "optionen", 1, "richtig"), True),
    (("kompetenzen", 1, "aufgaben", 0, "zeilen", 0, "loesung"), "z"),
])
def test_ungueltige_testdatei(pfad, wert):
    with pytest.raises(TestFehler):
        pruefe_test(_geaendert(pfad, wert))
    for data in (b"kein json", b"\xff", b"[]"):
        with pytest.raises(TestFehler):
            lade_test(data)


# ---------------------------------------------------------------- Katalog, Aufträge, Selbstdiagnose

DATEI = json.dumps(TEST).encode()
HASH = hashlib.sha256(DATEI).hexdigest()


def _manifest():
    return {"schema": 1, "klasse": "klasse-05", "stunden": [{
        "id": "eins", "datum": "2026-12-01", "titel": "Stunde", "material": [
            {"name": "sd.qmd", "titel": "Bogen", "pdf": "material/sd.pdf", "diagnose": [
                {"nr": "1", "text": "Rechnen", "beispiel": "3 · 7", "kompetenzen": ["Ich kann rechnen."], "test": "t"},
                {"nr": "2", "text": "Ordnen", "test": "t"}]}],
        "uebungen": [{"set": "t", "titel": "Teste dich", "url": "/klasse-05/tests/sd.json", "sha256": HASH}]}]}


DATEIEN = {"klasse-05/material/sd.pdf", "klasse-05/tests/sd.json"}


def test_eigener_inhaltstyp_im_katalog():
    manifest = pruefe_manifest_v1(_manifest(), "klasse-05", DATEIEN)
    app_versionen(manifest, {}, "klasse-05")
    assert manifest["stunden"][0]["uebungen"][0]["v"] == HASH[:16]
    catalog = normalize_paths_for_release(from_manifest_v1(manifest, "klasse-05"))
    item = catalog.item("test:klasse-05:sd")
    assert (item.player, item.category, item.current.entry, item.current.sha256) == (
        "test", "exercise", "klasse-05/tests/sd.json", HASH)
    assert to_manifest_v1(catalog) == manifest


@pytest.mark.parametrize("feld,wert", [("test", "fehlt"), ("test", []), ("test", {}), ("beispiel", ""),
                                       ("beispiel", 3), ("kompetenzen", "x"), ("kompetenzen", [""])])
def test_bogen_mit_ungueltigen_angaben(feld, wert):
    manifest = _manifest()
    manifest["stunden"][0]["material"][0]["diagnose"][0][feld] = wert
    with pytest.raises(ValueError):
        pruefe_manifest_v1(manifest, "klasse-05", DATEIEN)


def test_position_zeigt_auf_die_seite_statt_auf_die_loesungen(tmp_path):
    from types import SimpleNamespace
    position = {"klasse": "klasse-05", "url": "/klasse-05/tests/sd.json?kompetenzen=1&set=t&stunde=eins"}
    assert position_url(position) == "/classroom/test/klasse-05/sd?kompetenzen=1"
    (tmp_path / "klasse-05/tests").mkdir(parents=True)
    (tmp_path / "klasse-05/tests/sd.json").write_bytes(DATEI)
    settings = SimpleNamespace(webroot=str(tmp_path), catalog_release_classes=())
    material = resolve_material(settings.webroot, "/classroom/test/klasse-05/sd", settings=settings)
    assert (material.player, material.ref.material_id, material.ref.sha256) == ("test", "test:klasse-05:sd", HASH)
    for href in ("/classroom/test/klasse-05/fehlt", "/classroom/test/klasse-05/../x", "/klasse-05/tests/sd.json"):
        assert resolve_material(settings.webroot, href, settings=settings) is None


def test_testergebnis_geht_vor_uebungen(tmp_path):
    db = connect(tmp_path / "x.sqlite3")
    for i in range(2):
        create_code(db, klasse="klasse-05", lerngruppe="", pepper="p", expires="2099-12-31", kind="einzeln" if i == 0 else "klasse")
    bogen = diagnose.boegen(_manifest())[0]

    def event(code, ts, punkte, set_id="t", **extra):
        db.execute("INSERT INTO events(event_id,code_id,ts,received,type,set_id,stunde,version,data)"
                   " VALUES (?,?,?,'','test',?,'eins','',?)",
                   (f"e{code}{ts}{extra}", code, ts, set_id, json.dumps({"kompetenzen": punkte, **extra})))

    event(1, 10, {"1": [3, 3], "2": [0, 4]})
    event(1, 20, {"1": [1, 3]})
    event(1, 30, {"1": [3, 3]}, set_id="anderer")
    event(2, 10, {"1": [3, 3]}, geraet="geraet00a")
    event(2, 11, {"1": [2, 3]}, geraet="geraet00b")
    db.execute("INSERT INTO user_storage(code_id,key,value,updated) VALUES (1,'diagnose',?,'')",
               (json.dumps({diagnose.bogen_key("klasse-05", bogen): {"1": "ok", "2": "ueben"}}),))
    db.commit()
    assert diagnose.pruefungen(db, bogen, 1) == {(1, ""): {
        "1": {"n": 3, "ok0": 1, "ts": 20, "bestanden": False},
        "2": {"n": 4, "ok0": 0, "ts": 10, "bestanden": False}}}
    assert set(diagnose.pruefungen(db, bogen, code_ids=[1])) == {(1, "")}
    assert diagnose.ergebnisse_je_nr(db, _manifest(), bogen, []) == {}
    eins, zwei = diagnose.auswertung(db, "klasse-05", _manifest(), bogen)["zeilen"]
    assert (eins["geprueft"], eins["bestanden"], len(eins["ueberschaetzt"])) == (3, 2, 1)
    assert (zwei["geprueft"], zwei["bestanden"], zwei["ueberschaetzt"]) == (1, 0, [])
    assert isinstance(db, sqlite3.Connection)


def test_ungueltige_antwortstrukturen_werden_nie_richtig_gewertet():
    test = pruefe_test(TEST)
    fassung = ausgabe(test, ["1"], 3)
    richtig = _loese(fassung)["1/2"][0]
    for antwort in ([richtig, 999], [richtig, -1], [richtig, 1.5], [richtig, richtig]):
        antworten = _loese(fassung)
        antworten["1/2"] = antwort
        kompetenz, = auswerten(test, ["1"], 3, antworten)["kompetenzen"]
        assert kompetenz["aufgaben"][1]["richtig"] is False

    fassung = ausgabe(test, ["2"], 3)
    richtig = _loese(fassung)["2/2"]
    basis = _loese(fassung)
    kompetenz, = auswerten(test, ["2"], 3, basis)["kompetenzen"]
    assert kompetenz["aufgaben"][1]["richtig"] is True
    for antwort in ([*richtig, 999], [999, *richtig[:-1]], [richtig[0], *richtig[1:-1], richtig[0]]):
        antworten = _loese(fassung)
        antworten["2/2"] = antwort
        kompetenz, = auswerten(test, ["2"], 3, antworten)["kompetenzen"]
        assert kompetenz["aufgaben"][1]["richtig"] is False


def test_serverseitige_versuche_sind_gebunden_und_nur_einmal_auswertbar(tmp_path):
    data = json.dumps(TEST).encode()
    test = lade_test(data)
    db = connect(tmp_path / "versuche.sqlite3")
    owner = "code:7:aktion"
    erlaubt = freigabe_aus_query(test, "kompetenzen=1")
    try:
        fassung = start_versuch(db, test, data, ["1"], owner, erlaubt, now=100)
        assert "seed" not in fassung and fassung["attempt"]
        assert db.execute("SELECT COUNT(*) FROM kompetenztest_attempts").fetchone()[0] == 1
        with pytest.raises(TestFehler, match="nicht freigegeben"):
            start_versuch(db, test, data, ["2"], owner, erlaubt, now=100)
        ergebnis, attempt = wert_versuch(db, test, data, ["1"], fassung["attempt"], _loese(fassung),
                                         owner, erlaubt, now=101)
        assert (ergebnis["richtig"], ergebnis["gesamt"]) == (3, 3)
        with pytest.raises(TestFehler, match="bereits ausgewertet"):
            wert_versuch(db, test, data, ["1"], attempt, _loese(fassung), owner, erlaubt, now=102)
        with pytest.raises(TestFehler, match="ungültig"):
            wert_versuch(db, test, data, ["1"], fassung["attempt"], {}, "code:8:aktion", now=102)

        abgelaufen = start_versuch(db, test, data, ["1"], owner, erlaubt, now=100)
        with pytest.raises(TestFehler, match="abgelaufen"):
            wert_versuch(db, test, data, ["1"], abgelaufen["attempt"], {}, owner,
                         erlaubt, now=100 + ATTEMPT_TTL + 1)
        cleanup.purge_code_data(db, 7)
        assert db.execute("SELECT COUNT(*) FROM kompetenztest_attempts").fetchone()[0] == 0
    finally:
        db.close()


def test_uebungslink_nur_nach_nicht_bestandener_kompetenz():
    ueben = {"app": "c11_potenzrechnung", "modus": "negativ", "stufe": 1}
    raw = _geaendert(("kompetenzen", 0, "ueben"), ueben)
    test = pruefe_test(raw)
    fassung = ausgabe(test, None, 5)
    assert "ueben" not in json.dumps(fassung)
    richtig = auswerten(test, None, 5, _loese(fassung))["kompetenzen"]
    falsch = auswerten(test, None, 5, {})["kompetenzen"]
    assert all("ueben" not in k for k in richtig)
    assert falsch[0]["ueben"] == ueben and "ueben" not in falsch[1]
    for wert in (None, {}, {**ueben, "x": 1}, {**ueben, "app": "../a"}, {**ueben, "modus": "a&b"}, {**ueben, "stufe": "1"},
                 {**ueben, "stufe": True}):
        with pytest.raises(TestFehler):
            pruefe_test(_geaendert(("kompetenzen", 0, "ueben"), wert))


def test_bruchfeld_bekommt_passende_eingabehilfe():
    def felder(*loesungen):
        raw = _geaendert(("kompetenzen", 0, "aufgaben"), [
            {"typ": "eingabe", "text": "x", "felder": [{"art": "term", "loesung": x} for x in loesungen]}])
        return ausgabe(pruefe_test(raw), ["1"], 1)["kompetenzen"][0]["aufgaben"][0]["felder"]
    assert [f.get("bruch", False) for f in felder("3/4", "3^{6}", ["1/2", "x/2"])] == [True, False, False]


def test_ergebnisse_je_kompetenz_zaehlen_den_ersten_versuch_ab_drei_personen(tmp_path):
    from classroom_core.classroom_basis import create_auftrag, delete_auftrag, upsert_pseudonym
    from classroom_core.kompetenztest_ergebnisse import je_kompetenz, merken
    from classroom_core.config import Settings
    settings = Settings(data_dir=tmp_path, webroot=tmp_path, base_url="https://classroom.example.org", code_pepper="pepper",
                        teacher_password_hash="hash", publish_key="publish", lti_state_key=b"", lti_tool_key_pem="",
                        lti_tool_kid="test", lti_salt_current="salt")
    db = connect(tmp_path / "x.sqlite3")
    db.execute("INSERT INTO classroom_lehrer(id,username,passwort_hash,aktiv,created) VALUES (1,'a','x',1,'2026')")
    auftrag, _ = create_auftrag(db, settings, lehrer_id=1, titel="T", modus="code",
                                positionen=[{"klasse": "klasse-05", "set": "t", "titel": "T",
                                             "url": "/klasse-05/tests/t.json"}], expires="2099-12-31")

    def ergebnis(a, b):
        return {"kompetenzen": [{"id": "leicht", "richtig": a, "gesamt": 2}, {"id": "schwer", "richtig": b, "gesamt": 1}]}
    pids = [upsert_pseudonym(db, auftrag["id"], name, "code") for name in ("A", "B", "C")]
    for pid in pids[:2]:
        merken(db, pid, 0, ergebnis(2, 0))
    assert je_kompetenz(db, auftrag["id"]) == {}
    merken(db, pids[2], 0, ergebnis(1, 1))
    merken(db, pids[0], 0, ergebnis(0, 1))        # zweiter Versuch ändert nichts
    schwer, leicht = je_kompetenz(db, auftrag["id"])[0]
    assert (schwer["kompetenz"], schwer["personen"], round(schwer["quote"], 2)) == ("schwer", 3, .33)
    assert (leicht["kompetenz"], round(leicht["quote"], 2)) == ("leicht", .83)
    delete_auftrag(db, auftrag["id"])
    assert db.execute("SELECT COUNT(*) FROM kompetenztest_ergebnisse").fetchone() == (0,)


def test_gemeinsame_antwortfaelle():
    """Dieselben Fälle prüft der Spieledienst mit seiner Kopie von antwortvergleich.py."""
    from pathlib import Path
    from classroom_core.antwortvergleich import richtig
    for fall in json.loads((Path(__file__).parent / "antwortfaelle.json").read_text(encoding="utf-8")):
        for erwartet in ("richtig", "falsch"):
            for eingabe in fall[erwartet]:
                assert richtig(fall["art"], fall["loesung"], eingabe, fall.get("einheit", "")) == (erwartet == "richtig"), (fall, eingabe)


def test_spielaufgaben_trennen_ansicht_und_loesung():
    from classroom_core.kompetenztest import spielaufgaben
    test = pruefe_test(TEST)
    for seed in range(20):
        aufgaben = spielaufgaben(test, seed)
        assert [a["ansicht"]["typ"] for a in aufgaben] == ["eingabe", "auswahl", "zuordnung"]    # ohne Reihenfolge
        rechnen, wahl, zuordnung = aufgaben
        assert "GEHEIM" not in json.dumps([a["ansicht"] for a in aufgaben])
        assert "loesung" not in json.dumps([a["ansicht"] for a in aufgaben])
        assert rechnen["erklaerung"] == "GEHEIM1" and rechnen["wertung"]["felder"][1]["loesung"] == ["0"]
        assert wahl["ansicht"]["optionen"][wahl["wertung"]["indizes"][0]] == "gut" and "GEHEIM2" in wahl["wertung"]["hinweise"]
        assert [("x", "y")[i] for i in zuordnung["wertung"]["indizes"]] == ["x" if z == "a" else "y"
                                                                         for z in zuordnung["ansicht"]["zeilen"]]
        json.dumps(aufgaben)


def _mit_fehlern(**feld):
    return {"schema": "classroom.test/1", "titel": "T", "kompetenzen": [{"id": "1", "titel": "K", "aufgaben": [
        {"typ": "eingabe", "text": "Rechne", "felder": [{"vor": "6004 − 2738 =", "loesung": 3266, **feld},
                                                        {"vor": "500 − 163 =", "loesung": 337, **feld}]},
        {"typ": "auswahl", "text": "Wähle", "optionen": [
            {"text": "ja", "richtig": True}, {"text": "nein", "fehler": "Verwechselt", "hinweis": "Lies genau."},
            {"text": "nie", "fehler": "Geraten"}]}]}]}


def test_typische_falsche_eingaben_nennen_den_fehler():
    test = pruefe_test(_mit_fehlern(falsch=[{"wert": 4734, "fehler": "Ziffern vertauscht", "hinweis": "Entbündle."},
                                            {"wert": 463, "fehler": "Ziffern vertauscht", "hinweis": "Entbündle."}]))
    assert "Ziffern" not in json.dumps(ausgabe(test, None, 1), ensure_ascii=False)
    folge = next(a["optionen"] for a in ausgabe(test, None, 1)["kompetenzen"][0]["aufgaben"] if a["typ"] == "auswahl")
    def aufgaben(*antworten):
        return auswerten(test, None, 1, {"1/1": list(antworten[:2]), "1/2": [folge.index(antworten[2])]})["kompetenzen"][0]["aufgaben"]
    a, b = aufgaben("4 734", "463", "nein")
    assert a["fehler"] == ["Ziffern vertauscht"] * 2 and a["hinweise"] == ["Ziffern vertauscht. Entbündle."]
    assert b["fehler"] == ["Verwechselt"] and b["hinweise"] == ["Verwechselt. Lies genau."]
    a, b = aufgaben("3266", "1", "nie")
    assert a["fehler"] == a["hinweise"] == [] and b["hinweise"] == ["Geraten."]


@pytest.mark.parametrize("falsch", [
    [{"wert": "3 266", "fehler": "x"}],                                  # zählt als richtig
    [{"wert": 12, "fehler": "x"}, {"wert": "12,0", "fehler": "y"}],      # nicht eindeutig
    [{"wert": 12}],
])
def test_falsche_eingaben_sind_eindeutig(falsch):
    with pytest.raises(TestFehler):
        pruefe_test(_mit_fehlern(falsch=falsch))


def test_kanonische_fehler_id_in_eingabe_und_auswahl():
    daten = _mit_fehlern(falsch=[{"wert": 4734, "fehler": "Ziffern vertauscht",
                                  "fehler_id": "F-ADD-03", "hinweis": "Entbündle."}])
    daten["kompetenzen"][0]["aufgaben"][1]["optionen"][1]["fehler_id"] = "F-ADD-01"
    test = pruefe_test(daten)
    folge = next(a["optionen"] for a in ausgabe(test, None, 1)["kompetenzen"][0]["aufgaben"] if a["typ"] == "auswahl")
    ergebnis = auswerten(test, None, 1, {"1/1": ["4 734", "337"], "1/2": [folge.index("nein")]})["kompetenzen"][0]["aufgaben"]
    assert ergebnis[0]["fehler_ids"] == ["F-ADD-03"]
    assert ergebnis[1]["fehler_ids"] == ["F-ADD-01"]


@pytest.mark.parametrize("fehler_id", ["add-01", "F-ADD-1", "F-ADD-01; DROP TABLE", "x"])
def test_ungueltige_fehler_id_wird_abgewiesen(fehler_id):
    with pytest.raises(TestFehler):
        pruefe_test(_mit_fehlern(falsch=[{"wert": 4734, "fehler": "Ziffern vertauscht", "fehler_id": fehler_id}]))
