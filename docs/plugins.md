# Plugin-Marketplace (Protokoll `classroom.plugin/1`)

Der Classroom kann mit **Plugins** verbunden werden: eigenständig betriebenen Diensten
auf **beliebigen Servern** — zum Beispiel eine Dungeonmaster-Instanz. Da Classroom als
Open-Source-Software überall laufen kann, gibt es keine Loopback-Annahme: Die
Kommunikation läuft über HTTPS von Server zu Server.

- Core (Protokoll, Client, URL-Prüfung, Speicher): `classroom_core/plugins.py`
- Oberfläche: `classroom_frontend/classroom_plugins.py`, Routen unter `/classroom/plugins`
- DB: Tabelle `classroom_plugins` (Migration 6 in `classroom_core/db.py`)

## Zwei Arten von Plugins

- **Entfernte Dienste** sprechen `classroom.plugin/1` und werden im Marketplace installiert.
  Darum geht es in diesem Dokument.
- **Plugins im selben Prozess** ergänzen Seiten, Menüpunkte und Dienste des Frontends:
  Kursplanung, Lernstand, Live-Spiele und das externe Paket `kurse`. Schnittstelle und
  Schalter `OM_PLUGINS` beschreibt die README von `classroom_frontend`.

Live-Spiele nutzen beides: Das Frontend-Plugin `live-spiele` liefert Beitritt und Raumstart,
der Spiele-Dienst `lernspiele` ist ein entfernter Dienst. Tabellen, Rechte und Löschfristen
liegen auch für Frontend-Plugins im Core, damit sie bei abgeschaltetem Plugin weiter gelten.
Ausnahme ist `kurse`: Es legt seine Tabellen selbst an, sie hängen per Fremdschlüssel an
Lerngruppe und Mitglied.

## Lokale Adapter und Entry Points

Das Remote-Protokoll bleibt unverändert. Generische Integrationen liegen hinter
versionierten lokalen Verträgen in `classroom_core/plugin_adapters/` und
`classroom_frontend/plugin_adapters/`:

- `player/`: Legacy-Lernapps und H5P/xAPI hinter der Player-Registry.
- `course_import/`: Kursformate hinter `CourseImporter`; der H5P-Export bleibt in
  `h5p_courses/plugin_adapters/classroom_catalog.py` standalone.
- `lti/`: Moodle-Routen im Core sowie NRPS, Deep Linking und LTI-Beitritt im Frontend.
- `statistics/`: lesender Export `classroom.statistics/1` mit Vertragsheader und
  Datenschutzvalidierung; Trendaggregation bleibt im separaten `om-statistik`.
- Remote-Fachadapter lädt `classroom_core/plugins.py` über die Entry-Point-Gruppe
  `classroom.plugin_adapters`. Der Dungeonmaster-Adapter liegt im Paket
  `dungeonmaster-classroom` im Repository `dungeonmaster`.
- Legacy-Broker und Marketplace-Launch der Live-Spiele liegen im Paket
  `classroom-live-spiele`; der zugehörige Dienst liegt in `spiele-fernsteuerung`.

Die übrigen Kompatibilitätswrapper und `register_lti` bleiben als Aliase erhalten.
Identität, Rechte, Katalog/Releases, Eventvalidierung, Dedup und Speicherung bleiben im Core.

## Protokoll `classroom.plugin/1`

### Manifest (öffentlich, ohne Token)

`GET https://plugin.example.org/.well-known/classroom-plugin.json`

```json
{
  "protocol": "classroom.plugin/1",
  "id": "dungeonmaster",
  "name": "Dungeonmaster-Klausur",
  "version": "1.0.0",
  "description": "Freitext, max. 500 Zeichen",
  "api_base": "https://plugin.example.org/plugin/api/v1",
  "join_url": "https://plugin.example.org/",
  "capabilities": ["status", "overview"],
  "repository": "https://github.com/beispiel/dungeonmaster"
}
```

`id` ist `[a-z0-9-]` (max. 64), `capabilities` eine Teilmenge von `status`, `overview`,
`launch`. **Manifest, `api_base` und `join_url` müssen dieselbe Herkunft haben**
(Scheme + Host + Port) — ein Manifest kann so nicht auf fremde Ziele zeigen.

`repository` ist optional und dient nur der Anzeige (HTTPS, ohne Zugangsdaten). Unbekannte
Manifestfelder lehnt der Classroom ab: Ein Plugin darf das Feld erst liefern, wenn alle
Classroom-Server, die es verbinden, diese Version erreicht haben. **Manifest neu einlesen**
übernimmt Änderungen ohne neues Token.

Fachfelder in Status und Übersicht prüft und zeigt nur der über `classroom.plugin_adapters`
geladene Adapter zur passenden `id` (derzeit `dungeonmaster`). Andere Plugins dürfen beliebige
Zusatzfelder liefern; eine Kartenübersicht bietet der Classroom nur an, wenn es für die `id`
einen Adapter gibt.

### API (mit `Authorization: Bearer <token>`)

- `GET <api_base>/status` — Live-Zählung für den Marketplace. Pflichtfelder:
  `protocol`, `ok: true`, `name`, `version`; dazu plugin-eigene Zusatzfelder
  (der Core validiert mit `extra="allow"`, die Marketplace-Seite zeigt skalare
  Zusatzfelder an). Das Dungeonmaster-Referenzplugin liefert z. B. `cards`:

  ```json
  {
    "protocol": "classroom.plugin/1", "ok": true,
    "name": "Dungeonmaster-Klausur", "version": "1.0.0",
    "cards": {"total": 32, "started": 13, "finished": 5}
  }
  ```

- `GET <api_base>/overview` liefert bei der Capability `overview` die Karten in
  Druckreihenfolge. Die Antwort enthält `protocol` und die Liste `cards`.
  Pro Karte verwendet Classroom nur `nummer` (ab 1), `gruppe` (A oder B), `stand` (noch nicht
  gestartet, Station 1 bis 5, Endkampf mit Rundenzähler oder fertig), `hp`,
  `hp_max` und `fertig`. Ohne Nummer zählt die Position in der Liste.
  Zusätzliche Felder werden verworfen. Startcodes, TANs, Namen und
  Antworten dürfen nicht übertragen werden.

- `POST <api_base>/launch` — **Launch-Capability** (z. B. Live-Spiele). Body:
  `{"user": "<classroom-benutzername>", "optionen": {…}}` (`optionen` optional,
  plugin-definiert). Antwort:

  ```json
  {
    "protocol": "classroom.plugin/1",
    "launch_url": "https://plugin.example.org/plugin/launch?ticket=…",
    "expires_in": 300
  }
  ```

  Der `launch_url` muss **dieselbe Herkunft wie `api_base`** haben (der Core prüft das
  und lehnt Offsite-Redirects ab). Der Classroom leitet die eingeloggte Lehrkraft per
  303 dorthin um; jede Lehrkraft darf starten, anonymous wird mit 401 abgelehnt.
  Das Plugin sollte den Link **kurzlebig und einmal einlösbar** machen (Ticket-Store
  serverseitig): So erreicht das Plugin-eigene Admin-Credential (beim Spiele-Dienst
  `FERN_ADMIN`) den Classroom nicht — anders als beim alten Broker, der den rohen
  Admin-Token durchreichte. Referenz: `spiele-fernsteuerung/plugin.py`
  (`TicketStore`, Owner-ID identisch zur bisherigen Broker-Ableitung, damit bestehende
  Raumreservierungen bei einer Migration erhalten bleiben).

Das Token liegt auf Plugin-Seite in einer Umgebungsvariable (beim Dungeonmaster:
`PLUGIN_API_TOKEN`); ohne konfiguriertes Token ist die API deaktiviert (404).

## Betrieb des Marketplace

- **Installation (nur Admins):** `/classroom/plugins` → Manifest-URL + API-Token
  eintragen. Der Server lädt das Manifest, prüft Protokoll, Herkunft und URL-Policy und
  speichert die Instanz. Das Token wird **Fernet-verschlüsselt** mit dem Seal-Key
  (`LTI_STATE_KEY` bzw. `CODE_PEPPER`) in der DB abgelegt und nie in HTML ausgegeben.
- **Lehrkräfte:** sehen installierte Plugins mit **Live-Status** (serverseitiger Abruf
  mit dem gespeicherten Token) und den Öffnen-Link zum Beitritt der Schüler:innen.
  Bei Plugins mit `overview` öffnet **Kartenübersicht** die Seite
  `/classroom/plugins/{id}/overview`. Die Nummerierung beginnt bei 1 und folgt
  der Druckreihenfolge. Jeder Aufruf über **Aktualisieren** lädt den aktuellen
  Stand neu. Classroom speichert die Kartenstände weder in der Datenbank noch
  im Browsercache.
  Installation und Entfernung bleiben Admins vorbehalten (403 für andere Rollen).
- **Verzeichnis (optional):** `OM_PLUGIN_DIRECTORY_URL` zeigt auf eine JSON-Datei der
  Form `{"plugins": [{"name": ..., "description": ..., "manifest_url": ...}]}`; ihre
  Einträge erscheinen als installierbare Karten auf der Marketplace-Seite.
- **Entwicklung/Tests:** `OM_PLUGIN_ALLOW_PRIVATE=1` erlaubt HTTP auf Loopback und
  private Adressen (und schaltet die DNS-Prüfung ab). Niemals produktiv setzen.

## Sicherheitsregeln (Server-zu-Server über öffentliche Netze)

- Nur **HTTPS**; HTTP nur mit `OM_PLUGIN_ALLOW_PRIVATE=1` und Loopback-Host.
- **SSRF-Schutz:** Hostnamen müssen öffentlich auflösen; private, Loopback-,
  Link-Local- (inkl. 169.254.169.254), reservierte und Multicast-Adressen werden
  abgelehnt. URLs mit Zugangsdaten oder Fragmenten sind ungültig.
- **Keine Redirects**, Timeout (5 s) und Größenlimit (64 KiB) pro Abruf.
- Gleiche-Herkunft-Pflicht für Manifest, `api_base` und `join_url`.
- Schreibende Routen unter `/classroom` laufen durch die vorhandene
  CSRF-Middleware; die Marketplace-Seite wird mit `Cache-Control: no-store`
  ausgeliefert.

## Referenz-Implementierungen

- **Dungeonmaster** (Klausur-Plugin): `plugin.py` im Dungeonmaster-Projekt
  (Manifest, Status, Overview, Token-Prüfung), Routen in `app.py`; Selbsttest
  `test_plugin.py`.
- **Live-Spiele** (Launch-Plugin): `plugin.py` in
  `spiele-fernsteuerung/mathematik/klasse-05/spiele-fernsteuerung/` (Manifest, Status mit
  plugin-eigenen Feldern, Launch mit Single-Use-Tickets, Bereitschaftsseite),
  Routen in `server.py` (`FERN_PLUGIN_TOKEN`, `FERN_PLUGIN_BASE_URL`,
  `FERN_PLUGIN_NAME`); Selbsttest `test_plugin.py` dort.

Beide sind mit eigenen Testdateien sowie im Classroom über
`tests/test_plugins.py` (Core) und `tests/test_plugins_page.py` (Frontend,
inkl. Launch-Route) abgesichert; ein lokaler End-to-End-Lauf (echter Classroom
gegen echte Plugin-Instanz) wurde für beide Plugins durchgeführt.
