"""Vertragstests für die Trennung von Marketplace und Fachadaptern."""

import pytest

from classroom_core import plugins
from classroom_core.plugin_adapters.dungeonmaster import validate_overview


def test_generische_uebersicht_laesst_plugin_felder_zu(monkeypatch):
    roh = {
        "protocol": "classroom.plugin/1",
        "cards": [{"gruppe": "C", "stand": "eigenes Format", "wert": 7}],
    }
    monkeypatch.setattr(plugins, "hole_json", lambda *args, **kwargs: roh)

    overview = plugins.rohe_uebersicht_laden("https://plugin.example.org/api", "token")

    assert overview.cards == roh["cards"]


def test_dungeonmaster_adapter_reduziert_und_prueft(monkeypatch):
    karte = {
        "gruppe": "B", "stand": "Station 3", "hp": 8, "hp_max": 20,
        "fertig": False, "tan": "nicht ausgeben", "name": "nicht ausgeben",
    }
    monkeypatch.setattr(plugins, "hole_json", lambda *args, **kwargs: {
        "protocol": "classroom.plugin/1", "cards": [karte],
    })

    overview = plugins.uebersicht_laden("https://plugin.example.org/api", "token")

    assert overview.cards[0].model_dump() == {
        "nummer": None, "gruppe": "B", "stand": "Station 3",
        "hp": 8, "hp_max": 20, "fertig": False,
    }
    karte["hp"] = 21
    with pytest.raises(plugins.PluginFehler, match="Widersprüchlicher Kartenstand"):
        plugins.uebersicht_laden("https://plugin.example.org/api", "token")


def test_adapter_lehnen_ungueltige_protokolle_ab():
    with pytest.raises(ValueError):
        validate_overview({"protocol": "classroom.plugin/2", "cards": []})


def test_player_registry_laedt_standards_und_eigene_adapter():
    from classroom_core.plugin_adapters import player as registry

    registry.reset_for_tests()
    try:
        assert set(registry.adapters()) == {"lernapp", "h5p", "test"}
        registry.register(registry.PlayerAdapter(
            "eigenformat",
            translate=lambda raw, attempt_id: [{"raw": raw, "attempt_id": attempt_id}],
            resolve=lambda webroot, href, version: {"href": href, "version": version},
        ))

        assert set(registry.adapters()) == {"lernapp", "h5p", "test", "eigenformat"}
        assert registry.translate_with("eigenformat", "nachricht", "try-1") == [
            {"raw": "nachricht", "attempt_id": "try-1"},
        ]
        assert registry.resolve_material("", "/kurs", "7") == {"href": "/kurs", "version": "7"}
        assert "lernapp" in registry.factories()
    finally:
        registry.reset_for_tests()


def test_player_altimporte_zeigen_auf_adapter():
    import classroom_core.player.legacy as legacy_alias
    import classroom_core.player.xapi as xapi_alias
    from classroom_core.plugin_adapters.player import legacy, xapi

    assert legacy_alias is legacy
    assert xapi_alias is xapi


def test_kursimport_registry_laedt_standard_und_eigene_adapter():
    from classroom_core.plugin_adapters import course_import as registry

    registry.reset_for_tests()
    try:
        assert set(registry.adapters()) == {("h5p-courses.preview/1", "h5p-courses")}
        expected = registry.CourseImport(
            catalog={"scope": "kurse"},
            artifacts=(registry.CourseArtifact("kurs/a.h5p", "a" * 64, 12),),
        )
        registry.register(registry.CourseImporter(
            "kurs/2", "anderer-erzeuger", lambda payload, scope: expected,
        ))

        imported = registry.import_course(
            {"schema": "kurs/2", "producer": "anderer-erzeuger"}, "kurse",
        )

        assert imported is expected
        with pytest.raises(ValueError, match="Kein Kursimport-Adapter"):
            registry.import_course({"schema": "unbekannt/1", "producer": "niemand"})
    finally:
        registry.reset_for_tests()


def test_kursimport_weist_ungueltige_schema_und_producer_typen_kontrolliert_ab():
    from classroom_core.plugin_adapters import course_import as registry

    registry.reset_for_tests()
    try:
        for payload in (
            {"schema": [], "producer": "h5p-courses"},
            {"schema": "h5p-courses.preview/1", "producer": {}},
            {"schema": "", "producer": "h5p-courses"},
        ):
            with pytest.raises(ValueError, match="Schema und Erzeuger"):
                registry.import_course(payload)
    finally:
        registry.reset_for_tests()


def test_kursimport_registry_initialisierung_ist_nebenlaeufigkeitssicher(monkeypatch):
    import threading

    from classroom_core.plugin_adapters import course_import as registry

    started = threading.Event()
    release = threading.Event()
    second_done = threading.Event()

    class FakeModule:
        COURSE_PREVIEW_PRODUCER = "h5p-courses"
        import_preview = staticmethod(lambda payload, scope: None)

        @property
        def COURSE_PREVIEW_SCHEMA(self):
            started.set()
            release.wait(2)
            return "h5p-courses.preview/1"

    registry.reset_for_tests()
    monkeypatch.setattr(registry, "h5p_courses", FakeModule(), raising=False)
    results, errors = [], []

    def load():
        try:
            results.append(registry.adapters())
        except BaseException as error:
            errors.append(error)

    def load_second():
        load()
        second_done.set()

    first = threading.Thread(target=load)
    second = threading.Thread(target=load_second)
    first.start()
    assert started.wait(1)
    second.start()
    try:
        assert not second_done.wait(0.2), "Zweiter Zugriff sah die noch leere Registry"
    finally:
        release.set()
        first.join(2)
        second.join(2)
        registry.reset_for_tests()

    assert not first.is_alive() and not second.is_alive()
    assert not errors
    assert len(results) == 2
    assert all(set(result) == {("h5p-courses.preview/1", "h5p-courses")} for result in results)


def test_lti_registry_laedt_moodle_und_eigene_adapter():
    from classroom_core.plugin_adapters import lti as registry

    registry.reset_for_tests()
    try:
        assert set(registry.adapters()) == {"moodle"}
        calls = []
        registry.register(registry.LtiAdapter(
            "eigen", lambda app, classroom: calls.append((app, classroom)),
        ))
        app, classroom = object(), object()

        registry.register_lti(app, classroom, name="eigen")

        assert calls == [(app, classroom)]
        with pytest.raises(KeyError, match="Kein LTI-Adapter"):
            registry.adapter("fehlt")
    finally:
        registry.reset_for_tests()


def test_statistikvertrag_validiert_aggregate_und_header():
    from classroom_core.plugin_adapters import statistics as registry

    payload = {
        "instance": {"product": "classroom"},
        "exported": "2026-12-21T12:00:00+00:00",
        "klassen": ["klasse-05"],
        "nutzung": {"codes": 3, "aktive_7d": 1, "logins": 2, "aufgaben": 4, "ok0": 3},
        "pro_set": [{"set_id": "s1", "codes": 3, "n": 4, "ms": 40,
                     "ok0": 3, "okHint": 1, "wrong": 0, "erledigt": 2}],
    }
    registry.reset_for_tests()
    try:
        assert set(registry.adapters()) == {"classroom"}
        assert registry.validate_statistics(payload) is payload
        response = registry.statistics_response(payload)
        assert response.headers[registry.STATISTICS_HEADER] == "classroom.statistics/1"

        for ungueltig in (
            {**payload, "codes": [{"id": 1}]},
            {**payload, "pro_set": [{"pseudonym": "geheim"}]},
            {**payload, "zusatz": True},
        ):
            with pytest.raises(ValueError):
                registry.validate_statistics(ungueltig)

        registry.register(registry.StatisticsAdapter("eigen", "statistik/2", lambda raw: raw))
        assert registry.statistics_headers(name="eigen") == {
            registry.STATISTICS_HEADER: "statistik/2",
        }
    finally:
        registry.reset_for_tests()


def test_statistikvertrag_prueft_verschachtelte_typen_und_erlaubte_felder():
    from classroom_core.plugin_adapters.statistics.classroom import validate_export

    payload = {
        "instance": {"product": "classroom"},
        "exported": "2026-12-21T12:00:00+00:00",
        "klassen": ["klasse-05"],
        "nutzung": {"codes": 3, "aktive_7d": 1, "logins": 2, "aufgaben": 4, "ok0": 3},
        "pro_set": [{"set_id": "s1", "n": 4, "ms": 40,
                     "ok0": 3, "okHint": 1, "wrong": 0, "erledigt": 2}],
    }
    for candidate in (
        {**payload, "nutzung": {**payload["nutzung"], "logins": "2"}},
        {**payload, "feedback": [{"hilfreich": 1}]},
        {**payload, "pro_set": [{**payload["pro_set"][0], "freitext": "nicht erlaubt"}]},
    ):
        with pytest.raises(ValueError):
            validate_export(candidate)


def test_standardadapter_ueberschreiben_eigene_registrierungen_nicht():
    from classroom_core.plugin_adapters import course_import, lti, statistics

    course_import.reset_for_tests()
    lti.reset_for_tests()
    statistics.reset_for_tests()
    try:
        own_course = course_import.CourseImporter(
            "h5p-courses.preview/1", "h5p-courses",
            lambda payload, scope: course_import.CourseImport(catalog="eigen"),
        )
        own_lti = lti.LtiAdapter("moodle", lambda app, classroom: None)
        own_statistics = statistics.StatisticsAdapter("classroom", "eigen/1", lambda raw: raw)
        course_import.register(own_course)
        lti.register(own_lti)
        statistics.register(own_statistics)

        assert course_import.adapters()[("h5p-courses.preview/1", "h5p-courses")] is own_course
        assert lti.adapters()["moodle"] is own_lti
        assert statistics.adapters()["classroom"] is own_statistics
    finally:
        course_import.reset_for_tests()
        lti.reset_for_tests()
        statistics.reset_for_tests()


def test_dungeonmaster_statusvalidierung_bleibt_kompatibel(monkeypatch):
    roh = {
        "protocol": "classroom.plugin/1", "ok": True, "name": "DM", "version": "1",
        "cards": {"total": -1, "started": 0, "finished": 0},
    }
    monkeypatch.setattr(plugins, "hole_json", lambda *args, **kwargs: roh)
    with pytest.raises(plugins.PluginFehler):
        plugins.status_laden("https://plugin.example.org/api", "token", plugin_id="dungeonmaster")

    roh["cards"]["total"] = 32
    roh["cards"]["started"] = 13
    status = plugins.status_laden("https://plugin.example.org/api", "token", plugin_id="dungeonmaster")
    assert isinstance(status.cards, plugins.KartenZaehlung)
    assert status.cards.started == 13


def test_lti_wrapper_erhaelt_bisherige_modulattribute():
    import classroom_core.lti as wrapper
    from classroom_core.codes import code_for_lti

    assert wrapper.code_for_lti is code_for_lti


@pytest.mark.parametrize("cards", [{"offen": 3}, 7, ["a"]])
def test_fremde_plugins_werden_nicht_als_dungeonmaster_geprueft(monkeypatch, cards):
    roh = {"protocol": "classroom.plugin/1", "ok": True, "name": "Anderes", "version": "1", "cards": cards}
    monkeypatch.setattr(plugins, "hole_json", lambda *args, **kwargs: roh)
    status = plugins.status_laden("https://plugin.example.org/api", "token", plugin_id="anderes")
    assert status.model_extra["cards"] == cards
