import json
import time
from contextlib import closing
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from classroom_core import db as datenbank
from classroom_core import feedback, klasse, rueckmeldungen as rm, stats
from classroom_core.cleanup import cleanup_expired

MANIFEST = {"schema": 1, "klasse": "klasse-05", "stunden": [{
    "id": "std-1", "datum": "2026-12-01", "titel": "Potenzen",
    "material": [{"name": "ab.qmd", "titel": "Blatt", "pdf": "ab.pdf"}],
    "uebungen": [{"set": "potenz", "titel": "Potenzen berechnen", "url": "/klasse-05/apps/c9.html", "v": "neu"}]}]}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(stats, "load_manifest", lambda reader, name: MANIFEST)
    with closing(datenbank.connect(tmp_path / "test.db")) as conn:
        conn.executescript("""
            INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle) VALUES
              (1,'admin','x','2026','admin'),(2,'kollegin','x','2026','lehrer');
            INSERT INTO codes(id,hash,label,klasse,lerngruppe,expires,created,kind)
              VALUES (1,'h','ABCD-****','klasse-05','5a','2099-12-31','2026','klasse');""")
        yield conn


def event(db, art, daten, *, set_id="potenz", version="neu"):
    db.execute("INSERT INTO events(event_id,code_id,ts,received,type,set_id,stunde,version,data)"
               " VALUES(hex(randomblob(8)),1,?,'2026',?,?,'std-1',?,?)",
               (int(time.time()), art, set_id, version, json.dumps(daten)))


def test_signale_nur_aktuelle_version_und_ansichtsrunden(db):
    for _ in range(9):
        event(db, "task", {"ok": 0, "err": ["SONST"], "q": "2³", "answer": ["6"]}, version="alt")
    # Die alte App meldet dieselbe Runde zusätzlich: darf nicht doppelt zählen.
    event(db, "round", {"correct": 0, "total": 9, "errors": {"SONST": 9}})
    assert rm.signale(db, None) == []
    event(db, "round", {"ansicht": 1, "correct": 10, "total": 12, "errors": {"EXPONENT": 2}})
    for antwort in ("6", "6", "Ich heiße Mia"):
        event(db, "task", {"ok": 0, "err": ["SONST"], "q": "2³", "answer": [antwort]})
    eintrag, = rm.signale(db, None)
    assert (eintrag["n"], eintrag["wrong"], eintrag["titel"]) == (15, 5, "Potenzen berechnen")
    assert eintrag["anlass"] == ["Viele Fehler"] and eintrag["unklar"] == 3 / 5
    assert eintrag["antworten"] == [("2³ → 6", 2)]
    assert dict(stats.fehler_hotspots(db)) == {"SONST": 12, "EXPONENT": 2}
    assert klasse.fehler_je_set(db, "klasse-05", "EXPONENT") == {"potenz": 2}
    assert klasse.hatte_fehler(db, 1, "EXPONENT")


def test_technikmeldung_reicht_als_anlass_und_neueste_stimme_zaehlt(db):
    def stimme(geraet, **daten):
        event(db, "feedback", {"material": "potenz", "geraet": geraet * 8, **daten})

    stimme("a", wert="nicht-hilfreich", grund="unklar")
    assert rm.signale(db, None) == []            # eine Stimme ohne Defekt ist noch kein Anlass
    stimme("a", wert="nicht-hilfreich", grund="technik", text="Knopf fehlt")
    eintrag, = rm.signale(db, None)
    assert eintrag["anlass"] == ["Technik prüfen"] and dict(eintrag["gruende"]) == {"technik": 1}
    assert eintrag["texte"] == ["Knopf fehlt"] and "Knopf" not in rm.zusammenfassung(eintrag)
    blatt, = feedback.auswertung(db, "klasse-05", MANIFEST)["materialien"]
    assert blatt["uebung"] and blatt["titel"] == "Potenzen berechnen" and blatt["nicht_hilfreich"] == 1
    rm.melden(db, quelle="daten", art="technik", titel="Potenzen", bezug=eintrag["bezug"])
    assert rm.signale(db, None)[0]["status"] == "neu"


@pytest.mark.parametrize("daten,gueltig", [
    ({"wert": "nicht-hilfreich", "grund": "unklar"}, True), ({"wert": "nicht-hilfreich"}, True),
    ({"wert": "hilfreich", "grund": "unklar"}, False), ({"wert": "nicht-hilfreich", "grund": "x"}, False),
    ({"wert": "nicht-hilfreich", "grund": ["unklar"]}, False)])
def test_grund_wird_geprueft(daten, gueltig):
    assert feedback.gueltiges_event({"material": "ab.qmd", **daten}) is gueltig


def test_kommentare_fremder_auftraege_bleiben_verborgen(db):
    position = json.dumps([{"klasse": "klasse-05", "stunde": "std-1", "set": "potenz", "titel": "Potenzen"}])
    db.execute("INSERT INTO classroom_auftraege(id,code_hash,titel,modus,positionen,expires,created,lehrer_id)"
               " VALUES(1,'h','T','code',?,'2099-12-31','2026',2)", (position,))
    db.execute("INSERT INTO classroom_pseudonyme VALUES(1,1,'Fuchs','code','2026')")
    from classroom_core.classroom_basis import get_fortschritt, put_fortschritt
    put_fortschritt(db, 1, 0, "erledigt", {}, feedback={"wert": "nicht-hilfreich", "grund": "technik", "text": "Hier"})
    assert get_fortschritt(db, 1)[0]["grund"] == "technik"
    assert rm.signale(db, None, lehrer=1)[0]["texte"] == []
    assert rm.signale(db, None, lehrer=2)[0]["texte"] == ["Hier"]


def test_status_aufwand_und_veroeffentlichung(db):
    ident = rm.melden(db, quelle="lehrkraft", art="wunsch", titel="Export", lehrer=2)
    rm.melden(db, quelle="idee", art="wunsch", titel="Eigenes", lehrer=1)
    assert [e["titel"] for e in rm.liste(db, 2)] == ["Export"] and len(rm.liste(db)) == 2
    for falsch in ({"status": "behoben"}, {"status": "weg"}, {"status": "neu", "aufwand": "XL"},
                   {"status": "geplant", "antwort": "ja", "oeffentlich": True}):
        with pytest.raises(ValueError):
            rm.bearbeiten(db, ident, **falsch)
    rm.bearbeiten(db, ident, status="behoben", bereich="classroom", aufwand="M", antwort="Fertig", oeffentlich=True)
    assert rm.verbesserungen(db, "klasse-05") == ["Fertig"]
    assert rm.aufwand(db) == [{"quelle": "lehrkraft", "bereich": "classroom", "S": 0, "M": 1, "L": 0}]
    rm.bearbeiten(db, ident, status="geplant")
    assert not rm.verbesserungen(db) and rm.liste(db, 2)[0]["erledigt"] == ""
    with pytest.raises(LookupError):
        rm.bearbeiten(db, 999, status="neu")


def test_elternlink_frist_widerruf_und_tagesgrenze(db, monkeypatch):
    bis = date.today() + timedelta(days=30)
    token = rm.link_anlegen(db, 2, "6a", bis.isoformat())
    link = rm.link_pruefen(db, token)
    assert link["name"] == "6a" and not rm.link_pruefen(db, "falsch")
    monkeypatch.setattr(rm, "MAX_ELTERN_JE_TAG", 1)
    assert not rm.eltern_voll(db, link["id"])
    rm.melden(db, quelle="eltern", art="unklar", titel="6a", text="Bitte Beispiele", lehrer=2,
              elternlink=link["id"], gruppe="6a")
    assert rm.eltern_voll(db, link["id"])
    rm.link_widerrufen(db, 1, link["id"])        # fremde Lehrkraft
    assert rm.link_pruefen(db, token)
    rm.link_widerrufen(db, 2, link["id"])
    assert not rm.link_pruefen(db, token) and rm.liste(db)[0]["text"] == "Bitte Beispiele"
    abgelaufen = rm.link_anlegen(db, 2, "6b", bis.isoformat())
    db.execute("UPDATE classroom_elternlinks SET bis='2020-01-01'")
    assert not rm.link_pruefen(db, abgelaufen)
    with pytest.raises(ValueError):
        rm.link_anlegen(db, 2, "6a", "2020-01-01")


def test_freitexte_werden_geleert(db):
    alt = rm.melden(db, quelle="eltern", art="sonst", titel="Alt", text="weg")
    fertig = rm.melden(db, quelle="eltern", art="sonst", titel="Fertig", text="weg")
    rm.melden(db, quelle="eltern", art="sonst", titel="Neu", text="bleibt")
    db.execute("UPDATE classroom_rueckmeldungen SET erstellt='2025-01-01' WHERE id=?", (alt,))
    db.execute("UPDATE classroom_rueckmeldungen SET erledigt=? WHERE id=?",
               ((date.today() - timedelta(days=181)).isoformat(), fertig))
    cleanup_expired(db)
    assert {e["titel"]: e["text"] for e in rm.liste(db)} == {"Alt": "", "Fertig": "", "Neu": "bleibt"}


def test_ergaenzung_ohne_neue_schemanummer(tmp_path, monkeypatch):
    path = tmp_path / "alt.db"
    with monkeypatch.context() as mp:
        mp.setattr(datenbank, "_ergaenzen", lambda db: None)
        with closing(datenbank.connect(path)) as alt:
            alt.executescript("""
                INSERT INTO classroom_lehrer(id,username,passwort_hash,created) VALUES(1,'a','x','2026');
                INSERT INTO classroom_auftraege(id,code_hash,titel,modus,positionen,expires,created,lehrer_id)
                  VALUES(1,'h','T','code','[]','2099','2026',1);
                INSERT INTO classroom_pseudonyme VALUES(1,1,'Fuchs','code','2026');
                INSERT INTO classroom_feedback VALUES(1,0,'hilfreich','Gut');""")
            version = alt.execute("PRAGMA user_version").fetchone()
    for _ in range(2):
        with closing(datenbank.connect(path)) as neu:
            assert neu.execute("PRAGMA user_version").fetchone() == version
            assert neu.execute("SELECT wert,kommentar,grund FROM classroom_feedback").fetchall() == [
                ("hilfreich", "Gut", "")]


def test_zuweisen_link_ist_geschlossen(db, monkeypatch):
    from classroom_core import teacher_reports as berichte
    event(db, "feedback", {"material": "ab.qmd", "wert": "nicht-hilfreich", "grund": "zu-schwer"}, set_id=None)
    monkeypatch.setattr(berichte, "_require", lambda *a: None)
    monkeypatch.setattr(berichte, "_klasse_wahl", lambda *a: "klasse-05")
    monkeypatch.setattr(berichte, "_klassen", lambda *a: ["klasse-05"])
    monkeypatch.setattr(berichte, "_filter", lambda *a: "")
    monkeypatch.setattr(berichte, "_catalog", lambda *a: SimpleNamespace(manifest_v1=lambda k: MANIFEST))
    html = berichte.feedback_page(None, SimpleNamespace(state=SimpleNamespace(db=db))).body.decode()
    assert "typ=FB_std-1%7Cab.qmd'>zuweisen</a>" in html and "zu schwer: 1" in html


def test_beispiele_nur_bei_eindeutiger_zuordnung():
    assert rm._falsche(["6", "8"], ["SONST"], geloest=True) == ["6"]
    assert rm._falsche(["6"], ["SONST"], geloest=False) == ["6"]
    # richtige Zwischenschritte dazwischen: keine Zuordnung möglich
    assert rm._falsche(["8", "7", "3"], ["SONST"], geloest=True) == []


def test_fehlername():
    assert rm.fehlername("ZU_FRUEH_AUFGEHOERT") == "Zu früh aufgehört"
    assert rm.fehlername("NEUE_QUELLE") == "Neue quelle"
    assert rm.fehlername("SONST") == "Nicht zugeordnet"
