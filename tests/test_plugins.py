"""Tests für den Plugin-Marketplace-Kern (classroom.plugin/1): Modelle, URL-Policy,
HTTP-Client (mit injiziertem Transport, kein Netz) und DB-Speicher."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from pydantic import ValidationError

from classroom_core import db, instances
from classroom_core.config import Settings
from classroom_core import plugins
from classroom_core.plugins import (
    Launch,
    Manifest,
    PluginFehler,
    Status,
    eintrag,
    entfernen,
    gleiche_herkunft,
    hole_json,
    installieren,
    laden,
    launch_anfordern,
    manifest_laden,
    pruefe_url,
    status_laden,
    token_fuer,
    uebersicht_laden,
)


def _resolver(ip):
    def aufloesen(host, port, type=0):
        return [(2, 1, 6, "", (ip, port))]
    return aufloesen


OEFFENTLICH = _resolver("93.184.216.34")
PRIVAT = _resolver("10.0.0.5")


def _manifest(**abweichungen):
    daten = {
        "protocol": "classroom.plugin/1",
        "id": "dungeonmaster",
        "name": "Dungeonmaster-Klausur",
        "version": "1.0.0",
        "description": "Klausur als Plugin",
        "api_base": "https://plugin.example.org/plugin/api/v1",
        "join_url": "https://plugin.example.org/",
        "capabilities": ["status", "overview"],
    }
    daten.update(abweichungen)
    return daten


def test_manifest_modell_strikt():
    m = Manifest.model_validate(_manifest())
    assert m.id == "dungeonmaster" and m.capabilities == frozenset({"status", "overview"})
    m_launch = Manifest.model_validate(_manifest(capabilities=["status", "launch"]))
    assert "launch" in m_launch.capabilities
    with pytest.raises(ValidationError):
        Manifest.model_validate(_manifest(protocol="classroom.plugin/2"))
    with pytest.raises(ValidationError):
        Manifest.model_validate(_manifest(extra_feld="x"))
    with pytest.raises(ValidationError):
        Manifest.model_validate(_manifest(id="Ungültig!"))
    with pytest.raises(ValidationError):
        Manifest.model_validate(_manifest(capabilities=["fliegen"]))


def test_url_policy():
    assert pruefe_url("https://plugin.example.org/x/", resolver=OEFFENTLICH) == \
        "https://plugin.example.org/x"
    with pytest.raises(ValueError, match="Private"):
        pruefe_url("https://intern.example.org/", resolver=PRIVAT)
    with pytest.raises(ValueError, match="HTTP"):
        pruefe_url("http://plugin.example.org/", resolver=OEFFENTLICH)
    with pytest.raises(ValueError, match="Zugangsdaten"):
        pruefe_url("https://user:geheim@plugin.example.org/", resolver=OEFFENTLICH)
    with pytest.raises(ValueError):
        pruefe_url("https://plugin.example.org/", resolver=_resolver("169.254.169.254"))
    # allow_private hebt die Sperre nur für Loopback auf, nie für andere private Bereiche.
    with pytest.raises(ValueError, match="Private"):
        pruefe_url("https://intern.example.org/", allow_private=True, resolver=PRIVAT)
    with pytest.raises(ValueError, match="Loopback"):
        pruefe_url("https://localhost:8443/", resolver=_resolver("127.0.0.1"))
    assert pruefe_url("https://localhost:8443/x", allow_private=True,
                     resolver=_resolver("127.0.0.1")) == "https://localhost:8443/x"
    # Die Auflösung läuft immer — auch mit allow_private muss der Host auflösbar sein.
    def _kaputt(*args, **kwargs):
        raise OSError("kein DNS")
    with pytest.raises(ValueError, match="löst nicht auf"):
        pruefe_url("https://plugin.example.org/", allow_private=True, resolver=_kaputt)
    # Hostnamen sind ASCII-only (kein Unicode-/Punycode-Trick).
    with pytest.raises(ValueError, match="Hostname"):
        pruefe_url("https://plügin.example.org/", resolver=OEFFENTLICH)
    # Entwicklung: HTTP auf Loopback nur mit allow_private.
    assert pruefe_url("http://127.0.0.1:8000/x", allow_private=True) == "http://127.0.0.1:8000/x"
    assert pruefe_url("http://localhost:8000", allow_private=True) == "http://localhost:8000"
    with pytest.raises(ValueError, match="HTTP"):
        pruefe_url("http://192.168.1.5/", allow_private=True)


def test_gleiche_herkunft():
    assert gleiche_herkunft("https://a.example.org/x", "https://a.example.org/y", "https://a.example.org/")
    assert not gleiche_herkunft("https://a.example.org/x", "https://b.example.org/y")
    assert not gleiche_herkunft("https://a.example.org/x", "http://a.example.org/y")
    assert not gleiche_herkunft("https://a.example.org/x", "https://a.example.org:8443/y")


def _transport(antworten):
    """Fake-Transport: bildet (method, url) auf (status, body) ab, merkt Aufrufe."""
    aufrufe = []

    def transport(method, url, headers, body, timeout, max_bytes):
        aufrufe.append({"method": method, "url": url, "headers": headers, "body": body})
        status, daten = antworten[(method, url)]
        roh = daten if isinstance(daten, bytes) else json.dumps(daten).encode()
        return status, roh

    transport.aufrufe = aufrufe
    return transport


GET = "GET"
POST = "POST"


def test_hole_json_und_fehlerfaelle():
    url = "https://plugin.example.org/plugin/api/v1/status"
    gut = _transport({(GET, url): (200, {"protocol": "classroom.plugin/1", "ok": True})})
    daten = hole_json(url, token="geheim", transport=gut, resolver=OEFFENTLICH)
    assert daten["ok"] is True
    assert gut.aufrufe[0]["headers"]["Authorization"] == "Bearer geheim"
    assert gut.aufrufe[0]["method"] == "GET"

    with pytest.raises(PluginFehler, match="HTTP 403"):
        hole_json(url, resolver=OEFFENTLICH, transport=_transport({(GET, url): (403, {})}))
    with pytest.raises(PluginFehler, match="kein JSON"):
        hole_json(url, resolver=OEFFENTLICH, transport=_transport({(GET, url): (200, b"<html>")}))
    with pytest.raises(PluginFehler, match="JSON-Objekt"):
        hole_json(url, resolver=OEFFENTLICH, transport=_transport({(GET, url): (200, b"[1, 2]")}))
    with pytest.raises(PluginFehler, match="zu groß"):
        hole_json(url, max_bytes=10, resolver=OEFFENTLICH,
                  transport=_transport({(GET, url): (200, b"x" * 100)}))
    with pytest.raises(ValueError, match="GET und POST"):
        hole_json(url, method="DELETE", resolver=OEFFENTLICH, transport=gut)


def test_manifest_und_status_laden():
    m_url = "https://plugin.example.org/.well-known/classroom-plugin.json"
    m = manifest_laden(m_url, resolver=OEFFENTLICH,
                       transport=_transport({(GET, m_url): (200, _manifest())}))
    assert m.name == "Dungeonmaster-Klausur"
    with pytest.raises(PluginFehler, match="Protokoll"):
        manifest_laden(m_url, resolver=OEFFENTLICH,
                       transport=_transport({(GET, m_url): (200, _manifest(version=""))}))

    s_url = "https://plugin.example.org/plugin/api/v1/status"
    status_roh = {"protocol": "classroom.plugin/1", "ok": True, "name": "DM", "version": "1.0.0",
                  "cards": {"total": 32, "started": 13, "finished": 5}}
    s = status_laden("https://plugin.example.org/plugin/api/v1", "tok", plugin_id="dungeonmaster",
                     resolver=OEFFENTLICH,
                     transport=_transport({(GET, s_url): (200, status_roh)}))
    assert s.cards.started == 13 and s.cards.finished == 5
    # Status ohne cards, dafür mit plugin-eigenen Zusatzfeldern (extra="allow").
    s2 = status_laden("https://plugin.example.org/plugin/api/v1", "tok", resolver=OEFFENTLICH,
                      transport=_transport({(GET, s_url): (200, {
                          "protocol": "classroom.plugin/1", "ok": True, "name": "Spiele",
                          "version": "4.0", "raeume": {"reserviert": 3}})}))
    assert s2.model_extra == {"raeume": {"reserviert": 3}}
    with pytest.raises(PluginFehler):
        status_laden("https://plugin.example.org/plugin/api/v1", "tok", resolver=OEFFENTLICH,
                     transport=_transport({(GET, s_url): (200, {"ok": True})}))  # protocol fehlt


def test_kartenuebersicht_filtert_und_validiert():
    karte = dict(gruppe="B", stand="Endkampf · 2/4", fertig=False, hp=8, hp_max=20,
                 code="ABC", tan="privat", name="privat", antwort="privat", schaden=4)

    def transport(method, url, headers, body, timeout, max_bytes):
        assert method == "GET" and url == "https://example.org/api/overview"
        assert headers["Authorization"] == "Bearer test"
        return 200, json.dumps({"protocol": "classroom.plugin/1", "cards": [karte]}).encode()

    def laden():
        return uebersicht_laden("https://example.org/api/", "test", transport=transport,
                                resolver=OEFFENTLICH)

    assert laden().cards[0].model_dump() == dict(
        nummer=None, gruppe="B", stand="Endkampf · 2/4", fertig=False, hp=8, hp_max=20)
    karte["nummer"] = 1
    assert laden().cards[0].nummer == 1
    for feld, wert in (("stand", "Geheimtext"), ("gruppe", "C"), ("hp", 21),
                       ("hp", "8"), ("fertig", True), ("nummer", 2)):
        alt = karte[feld]
        karte[feld] = wert
        with pytest.raises(PluginFehler):
            laden()
        karte[feld] = alt


def test_launch_anfordern():
    api = "https://plugin.example.org/plugin/api/v1"
    l_url = api + "/launch"
    antwort = {"protocol": "classroom.plugin/1",
               "launch_url": "https://plugin.example.org/plugin/launch?ticket=abc", "expires_in": 300}
    t = _transport({(POST, l_url): (200, antwort)})
    launch = launch_anfordern(api, "tok", "lehrkraft1", transport=t, resolver=OEFFENTLICH)
    assert launch.launch_url.endswith("ticket=abc") and launch.expires_in == 300
    aufruf = t.aufrufe[0]
    assert aufruf["method"] == "POST"
    assert json.loads(aufruf["body"]) == {"user": "lehrkraft1"}
    assert aufruf["headers"]["Authorization"] == "Bearer tok"
    assert aufruf["headers"]["Content-Type"] == "application/json"

    # Mit plugin-definierten Optionen.
    t2 = _transport({(POST, l_url): (200, antwort)})
    launch_anfordern(api, "tok", "lehrkraft1", optionen={"raum": "klasse"},
                     transport=t2, resolver=OEFFENTLICH)
    assert json.loads(t2.aufrufe[0]["body"])["optionen"] == {"raum": "klasse"}

    # Launch-Link auf fremden Host wird abgelehnt (kein Offsite-Redirect).
    with pytest.raises(PluginFehler, match="fremde Herkunft"):
        launch_anfordern(api, "tok", "lehrkraft1", resolver=OEFFENTLICH,
                         transport=_transport({(POST, l_url): (200, {
                             "protocol": "classroom.plugin/1",
                             "launch_url": "https://evil.example.org/", "expires_in": 300})}))
    with pytest.raises(ValueError, match="Benutzername"):
        launch_anfordern(api, "tok", "<script>", transport=t, resolver=OEFFENTLICH)
    with pytest.raises(PluginFehler, match="Protokoll"):
        launch_anfordern(api, "tok", "lehrkraft1", resolver=OEFFENTLICH,
                         transport=_transport({(POST, l_url): (200, {"launch_url": "x"})}))


@pytest.fixture
def umgebung(tmp_path, monkeypatch):
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    return Settings.from_env()


@pytest.mark.parametrize("wechsel", [False, True])
def test_split_plugin_token(umgebung, tmp_path, wechsel):
    alt = replace(umgebung, product="legacy", lti_state_key=b"alt")
    neu = replace(umgebung, lti_state_key=b"neu" if wechsel else b"alt")
    with closing(db.connect(alt.database)) as con:
        installieren(con, alt, Manifest.model_validate(_manifest()),
                     "https://plugin.example.org/manifest", "test-token", None)
        vorher = con.execute("SELECT token_enc FROM classroom_plugins").fetchone()[0]
    ziel = tmp_path / "export"
    instances.provision(alt, ziel, split=True, classroom_key=neu.seal_key if wechsel else None)
    for produkt in instances.PRODUCTS:
        with closing(instances.readonly(ziel / produkt / f"{produkt}.sqlite3")) as con:
            if produkt == "classroom":
                assert token_fuer(con, neu, "dungeonmaster") == "test-token"
                nachher = con.execute("SELECT token_enc FROM classroom_plugins").fetchone()[0]
                assert (nachher != vorher) == wechsel
                assert "test-token" not in nachher
            else:
                assert not laden(con)
    with closing(instances.readonly(alt.database)) as con:
        assert token_fuer(con, alt, "dungeonmaster") == "test-token"
    falsch = tmp_path / "falsch"
    with pytest.raises(RuntimeError, match="Plugin"):
        instances.provision(replace(alt, lti_state_key=b"falsch"), falsch, split=True)
    assert not list(falsch.iterdir())


def test_db_migration_und_speicher(umgebung, tmp_path):
    with closing(db.connect(tmp_path / "test.sqlite3")) as database:
        assert database.execute("PRAGMA user_version").fetchone() == (len(db.MIGRATIONS),)
        database.execute("SELECT plugin_id, capabilities FROM classroom_plugins")  # Tabelle existiert

        manifest = Manifest.model_validate(_manifest(capabilities=["status", "launch"]))
        installieren(database, umgebung, manifest,
                     "https://plugin.example.org/.well-known/classroom-plugin.json",
                     "super-geheimes-token", None)
        eintraege = laden(database)
        assert len(eintraege) == 1 and eintraege[0]["id"] == "dungeonmaster"
        assert eintraege[0]["api_base"] == "https://plugin.example.org/plugin/api/v1"
        assert eintraege[0]["capabilities"] == frozenset({"status", "launch"})
        assert eintrag(database, "dungeonmaster")["name"] == "Dungeonmaster-Klausur"
        assert eintrag(database, "gibts-nicht") is None

        # Token liegt nur verschlüsselt in der DB und ist wieder lesbar.
        roh = database.execute("SELECT token_enc FROM classroom_plugins").fetchone()[0]
        assert "super-geheimes-token" not in roh
        assert token_fuer(database, umgebung, "dungeonmaster") == "super-geheimes-token"

        # Erneutes Installieren aktualisiert statt zu duplizieren.
        installieren(database, umgebung, manifest, manifest.api_base, "neues-token", None)
        assert len(laden(database)) == 1
        assert token_fuer(database, umgebung, "dungeonmaster") == "neues-token"

        assert entfernen(database, "dungeonmaster") is True
        assert entfernen(database, "dungeonmaster") is False
        assert laden(database) == []
        with pytest.raises(PluginFehler):
            token_fuer(database, umgebung, "dungeonmaster")


def test_installieren_ohne_token_verweigert(umgebung, tmp_path):
    with closing(db.connect(tmp_path / "test.sqlite3")) as database:
        with pytest.raises(ValueError, match="Token"):
            installieren(database, umgebung, Manifest.model_validate(_manifest()),
                         "https://plugin.example.org/m", "", None)


def test_lehrer_loeschen_setzt_plugin_lehrer_id_auf_null(umgebung, tmp_path):
    """Migration 7: ON DELETE SET NULL — Lehrer-Löschung scheitert nicht mehr am Plugin-FK."""
    with closing(db.connect(tmp_path / "test.sqlite3")) as database:
        with database:
            database.execute("INSERT INTO classroom_lehrer(username, passwort_hash, rolle, created)"
                             " VALUES ('lehrkraft', 'hash', 'lehrer', '2026-01-01')")
            lehrer_id = database.execute("SELECT id FROM classroom_lehrer"
                                         " WHERE username='lehrkraft'").fetchone()[0]
        installieren(database, umgebung, Manifest.model_validate(_manifest()),
                     "https://plugin.example.org/m", "tok", lehrer_id)
        with database:
            database.execute("DELETE FROM classroom_lehrer WHERE id=?", (lehrer_id,))
        row = database.execute("SELECT lehrer_id FROM classroom_plugins"
                               " WHERE plugin_id='dungeonmaster'").fetchone()
        assert row is not None and row[0] is None  # Plugin bleibt, Referenz wird NULL


def test_plugin_directory_url_validierung(umgebung, monkeypatch):
    """OM_PLUGIN_DIRECTORY_URL wird schon in from_env auf Scheme/Host geprüft."""
    monkeypatch.setenv("OM_PLUGIN_DIRECTORY_URL", "https://directory.example.org/plugins.json")
    assert Settings.from_env().plugin_directory_url == "https://directory.example.org/plugins.json"
    for ungueltig in ("ftp://directory.example.org/x", "https://user:pw@directory.example.org/",
                      "http://directory.example.org/plugins.json", "https://"):
        monkeypatch.setenv("OM_PLUGIN_DIRECTORY_URL", ungueltig)
        with pytest.raises(RuntimeError, match="OM_PLUGIN_DIRECTORY_URL"):
            Settings.from_env()
    monkeypatch.setenv("OM_PLUGIN_DIRECTORY_URL", "http://localhost:8099/plugins.json")
    assert Settings.from_env().plugin_directory_url == "http://localhost:8099/plugins.json"


def test_manifest_repository_nur_https():
    basis = json.loads(json.dumps(_manifest()))
    assert plugins.Manifest.model_validate(basis).repository == ""
    basis["repository"] = "https://github.com/beispiel/plugin"
    assert plugins.Manifest.model_validate(basis).repository == basis["repository"]
    for falsch in ("http://example.org/x", "javascript:alert(1)", "https://a:b@example.org/x",
                   "https://example.org/a b"):
        with pytest.raises(ValueError):
            plugins.Manifest.model_validate({**basis, "repository": falsch})
