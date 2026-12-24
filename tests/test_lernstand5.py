import pytest

from classroom_core.lernstand5 import stufen


def test_grenzen_lernstand21():
    assert stufen([0, 2, 3, 3, 4]) == ("Lücken", "Lücken", "ok", "1a", "1")
    assert stufen([3, 4, 2, 4, 5]) == ("ok", "ok", "Lücken", "1b", "2a")
    assert stufen([4, 4, 4, 5, 7])[3:] == ("1b", "2a")
    assert stufen([4, 4, 4, 6, 8])[3:] == ("2", "2b")
    assert stufen([4, 4, 4, 10, 10])[3:] == ("2", "2b")
    assert stufen([4, 4, 4, 11, 11])[3:] == ("3", "3")
    for bad in ([0]*4, [0]*6, [0, -1, 0, 0, 0], [5, 0, 0, 0, 0], [0, 0, 0, 15, 0]):
        with pytest.raises(ValueError):
            stufen(bad)


@pytest.mark.parametrize("version", [17, 18, 19, 20, 21])
def test_migration_und_zuordnung(tmp_path, monkeypatch, version):
    from contextlib import closing
    from types import SimpleNamespace
    from classroom_core import db
    from classroom_core.classroom_basis import ClassroomError, create_auftrag

    path = tmp_path / "bestand.db"
    with monkeypatch.context() as mp:
        mp.setattr(db, "MIGRATIONS", db.MIGRATIONS[:version])
        with closing(db.connect(path)) as old:
            old.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                        VALUES(1,'admin','test','2026','admin')""")
            old.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'5a')")
            old.execute("INSERT INTO classroom_mitglieder(gruppe,kuerzel) VALUES(1,'Igel'),(1,'Eule')")
            old.execute("""INSERT INTO classroom_lernstand5
                (mitglied,datum,subtraktion,multiplikation,division,operationen,zahlen)
                VALUES(1,'2026-09-10',1,2,3,14,9),(2,'2026-09-12',3,2,3,14,9),
                      (1,'2026-10-10',2,3,3,14,9)""")
            old.execute("""INSERT INTO classroom_auftraege(lehrer_id,code_hash,titel,positionen,expires,created)
                        VALUES(1,'alt','[5a] Division üben','[]','2099-01-01','2026')""")
    with closing(db.connect(path)) as conn:
        def anlegen(zuordnung, vorgang="a"*32, bereiche=None):
            return create_auftrag(conn, SimpleNamespace(code_pepper="test"), lehrer_id=1,
                titel="[5a] Division üben", modus="code", gruppe_id=1, expires="2099-01-01",
                positionen=[{"titel": "Teilen"}], ausgabe=dict(ziel=[1, 2], portal=True,
                    faellig="", aufgabe="", lernstand5=zuordnung, vorgang=vorgang,
                    bereiche=[2] if bereiche is None else bereiche))[0]["id"]

        assert not conn.execute("SELECT * FROM classroom_lernstand5_auftraege").fetchall()
        korrekt = {1: 3, 2: 2}
        conn.execute("UPDATE classroom_mitglieder SET code_hash='a', ticket='a' WHERE id=1")
        with pytest.raises(ClassroomError, match="inaktiv"):
            anlegen(korrekt)
        conn.execute("UPDATE classroom_mitglieder SET code_hash='b', ticket='b' WHERE id=2")
        for falsch in ([], [5], [True], [2, 1]):
            with pytest.raises(ClassroomError, match="Förderplanung"):
                anlegen(korrekt, bereiche=falsch)
        for fehler in ({1: 3}, {1: 1, 2: 2}, {1: 3, 2: 3}, {1: 3, 2: 99}):
            with pytest.raises(ClassroomError) as exc:
                anlegen(fehler)
            assert exc.value.status == 409
            assert conn.execute("SELECT id FROM classroom_auftraege").fetchall() == [(1,)]
            assert not conn.execute("SELECT * FROM classroom_zielgruppe").fetchall()
        aid = anlegen(korrekt)
        with pytest.raises(ClassroomError, match="bereits vergeben"):
            anlegen(korrekt)
        assert conn.execute("SELECT auftrag,bereiche FROM classroom_lernstand5_vergabe").fetchall() == [(aid, "[2]")]
        assert conn.execute("SELECT COUNT(*) FROM classroom_auftraege").fetchone() == (2,)
        sql = "SELECT mitglied,erhebung FROM classroom_lernstand5_auftraege ORDER BY mitglied"
        assert conn.execute(sql).fetchall() == [(1, 3), (2, 2)]
        conn.execute("DELETE FROM classroom_lernstand5 WHERE id=3")
        assert conn.execute(sql).fetchall() == [(1, None), (2, 2)]
        conn.execute("DELETE FROM classroom_mitglieder WHERE id=2")
        assert conn.execute(sql).fetchall() == [(1, None)]
        conn.execute("DELETE FROM classroom_auftraege WHERE id=?", (aid,))
        assert not conn.execute(sql).fetchall()
        assert not conn.execute("SELECT * FROM classroom_lernstand5_vergabe").fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_gleichzeitige_vergabe(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Barrier
    from types import SimpleNamespace
    from classroom_core import db
    from classroom_core.classroom_basis import ClassroomError, create_auftrag

    path = tmp_path / "parallel.db"
    start = Barrier(2)

    def vergeben(conn):
        start.wait(timeout=5)
        try:
            create_auftrag(conn, SimpleNamespace(code_pepper="test"), lehrer_id=1,
                           titel="Üben", modus="code", gruppe_id=1, expires="2099-01-01",
                           positionen=[{"titel": "Teilen"}],
                           ausgabe=dict(ziel=[1], portal=True, faellig="", aufgabe="",
                                        lernstand5={1: 1}, vorgang="b"*32, bereiche=[2]))
        except ClassroomError as exc:
            return exc.status
        return 201

    with closing(db.connect(path)) as first, closing(db.connect(path)) as second:
        first.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                         VALUES(1,'admin','test','2026','admin')""")
        first.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'5a')")
        first.execute("""INSERT INTO classroom_mitglieder(gruppe,kuerzel,code_hash,ticket)
                         VALUES(1,'Igel','a','a')""")
        first.execute("""INSERT INTO classroom_lernstand5
            (mitglied,datum,subtraktion,multiplikation,division,operationen,zahlen)
            VALUES(1,'2026-09-10',1,2,3,14,9)""")
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(vergeben, (first, second))) == [201, 409]
        for table in ("auftraege", "zielgruppe", "lernstand5_vergabe", "lernstand5_auftraege"):
            assert first.execute(f"SELECT COUNT(*) FROM classroom_{table}").fetchone() == (1,)


def test_rundenstand_nach_bereich_und_schultag():
    from classroom_core.lernstand5 import rundenstand, Rundensumme

    erste, tage = rundenstand([2, 2, 4, None], [
        (0, "2025-01-03T22:00:00+00:00", 2, 1, 0),
        (0, "2025-01-02T23:00:00+00:00", 8, 7, 5),
        (1, "2025-01-03T23:00:00+00:00", 4, 0, 0),
        (2, "2025-01-03T20:00:00+00:00", 3, 2, None),
        (3, "2025-01-03T20:00:00+00:00", 8, 7, 6),
        (1, "2025-01-02T20:00:00+00:00", 0, 0, 0),
    ])
    assert erste == [(2, "2025-01-03"), (2, "2025-01-04"), (4, "2025-01-03"), (None, None)]
    assert tage == [(2, "2025-01-03", Rundensumme(2, 10, 8, 5)),
                    (2, "2025-01-04", Rundensumme(1, 4, 0, 0)),
                    (4, "2025-01-03", Rundensumme(1, 3, 2, None))]
    assert tage[2][2].plus(Rundensumme(1, 4, 2, 2)) == Rundensumme(2, 7, 4, None)


def test_schuljahresgrenzen():
    from classroom_core.lernstand5 import schuljahresbeginn, verlauf_bis
    assert schuljahresbeginn("2026-07-31") == "2025-08-01"
    assert schuljahresbeginn("2026-08-01") == "2026-08-01"
    assert schuljahresbeginn("2027-03-01") == "2026-08-01"
    assert verlauf_bis("2026-12-01") == "2028-08-30"
    assert verlauf_bis("2027-07-31") == "2028-08-30"
    assert verlauf_bis("2027-08-01") == "2029-08-30"


def test_aufbewahrung_bis_30_tage_nach_folgendem_schuljahr():
    from classroom_core.cleanup import loeschdatum, loeschgrenze
    for datum in ("2026-08-01", "2027-07-31"):
        assert loeschdatum(datum) == "2028-08-30"
    assert loeschgrenze("2028-08-30") <= "2026-08-01"
    assert loeschgrenze("2028-08-31") > "2027-07-31"


def test_cleanup_loescht_erhebungen_frueherer_schuljahre(tmp_path):
    from contextlib import closing
    from classroom_core import db
    from classroom_core.cleanup import cleanup_expired

    with closing(db.connect(tmp_path / "jahr.db")) as conn:
        conn.execute("""INSERT INTO classroom_lehrer(id,username,passwort_hash,created,rolle)
                        VALUES(1,'admin','test','2026','admin')""")
        conn.execute("INSERT INTO classroom_gruppen(lehrer_id,name) VALUES(1,'5a')")
        conn.execute("INSERT INTO classroom_mitglieder(gruppe,kuerzel) VALUES(1,'Igel')")
        conn.execute("""INSERT INTO classroom_lernstand5
            (mitglied,datum,subtraktion,multiplikation,division,operationen,zahlen)
            VALUES(1,'2026-09-10',1,2,3,14,9),(1,'2027-07-31',2,3,3,14,9)""")
        conn.execute("""INSERT INTO classroom_lernstand5_verlauf(erhebung,vergabe,ende,bis,erledigt,uebungen)
            SELECT id,datum,datum,'2099-01-01',0,'[]' FROM classroom_lernstand5""")
        conn.commit()

        cleanup_expired(conn, "2028-08-30")
        assert conn.execute("SELECT count(*) FROM classroom_lernstand5").fetchone() == (2,)
        cleanup_expired(conn, "2028-08-31")
        assert not conn.execute("SELECT * FROM classroom_lernstand5").fetchall()
        assert not conn.execute("SELECT * FROM classroom_lernstand5_verlauf").fetchall()
        # Gruppe und Kürzel bleiben für das neue Schuljahr bestehen.
        assert conn.execute("SELECT kuerzel FROM classroom_mitglieder").fetchall() == [("Igel",)]
