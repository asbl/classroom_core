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


def test_migration_und_zuordnung(tmp_path, monkeypatch):
    from contextlib import closing
    from types import SimpleNamespace
    from classroom_core import db
    from classroom_core.classroom_basis import ClassroomError, create_auftrag

    path = tmp_path / "bestand.db"
    with monkeypatch.context() as mp:
        mp.setattr(db, "MIGRATIONS", db.MIGRATIONS[:16])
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
        def anlegen(zuordnung):
            return create_auftrag(conn, SimpleNamespace(code_pepper="test"), lehrer_id=1,
                titel="[5a] Division üben", modus="code", gruppe_id=1, expires="2099-01-01",
                positionen=[{"titel": "Teilen"}], ausgabe=dict(ziel=[1, 2], portal=True,
                    faellig="", aufgabe="", lernstand5=zuordnung))[0]["id"]

        assert not conn.execute("SELECT * FROM classroom_lernstand5_auftraege").fetchall()
        for fehler in ({1: 3}, {1: 1, 2: 2}, {1: 3, 2: 3}, {1: 3, 2: 99}):
            with pytest.raises(ClassroomError) as exc:
                anlegen(fehler)
            assert exc.value.status == 409
            assert conn.execute("SELECT id FROM classroom_auftraege").fetchall() == [(1,)]
            assert not conn.execute("SELECT * FROM classroom_zielgruppe").fetchall()
        aid = anlegen({1: 3, 2: 2})
        sql = "SELECT mitglied,erhebung FROM classroom_lernstand5_auftraege ORDER BY mitglied"
        assert conn.execute(sql).fetchall() == [(1, 3), (2, 2)]
        conn.execute("DELETE FROM classroom_lernstand5 WHERE id=3")
        assert conn.execute(sql).fetchall() == [(1, None), (2, 2)]
        conn.execute("DELETE FROM classroom_mitglieder WHERE id=2")
        assert conn.execute(sql).fetchall() == [(1, None)]
        conn.execute("DELETE FROM classroom_auftraege WHERE id=?", (aid,))
        assert not conn.execute(sql).fetchall()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
