# classroom_core

Python-Bibliothek für eigenständig betriebene Lernanwendungen. Kein zentraler
Dienst. Jede Anwendung hält ihre eigenen Codes, Konten, Lernstände und Schlüssel.
Python ab 3.12. Lizenz: Apache-2.0.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest
```

## Einbinden

```python
from fastapi import FastAPI
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.runtime import learning_lifespan

app = FastAPI(lifespan=learning_lifespan)
app.state.settings = Settings.from_env()
register_learning_routes(app)
```

`register_learning_routes` ergänzt die Codeverwaltung (`/api/admin/codes`),
Lehrkraftansicht (`/lehrkraft/`), Events, xAPI und UserStorage. Nur in einer
Anwendung mit vertrauenswürdigem Proxy, HTTPS und eigenen Secrets aktivieren.
Hinter einem Proxy, der `X-Real-IP` garantiert überschreibt, zusätzlich
`OM_TRUST_PROXY=1` setzen — nur dann wird der Header für Rate-Limits vertraut
(sonst zählt die direkte Peer-Adresse, damit der Header nicht täuschen kann).
Die Lehrkraft-Routen sind per Origin-Check (CSRF) und Security-Headern gehärtet;
LTI-Starts sind über single-use Nonces gegen Replay geschützt.
Alternativ die Module `codes`, `stats`, `classroom_basis` und `diagnose` direkt
nutzen. `lti.register_lti` ist optional. Ein Prozess pro SQLite-Datenbank.

`OM_PRODUCT` auf `material`, `classroom` oder `courses` setzen, dazu `OM_BASE_URL`,
`OM_WEBROOT`, `OM_DATA_DIR` und eigene `CODE_PEPPER_FILE`, `PUBLISH_KEY_FILE`,
`TEACHER_PASSWORD_HASH_FILE` (bcrypt). Für eine **neue** Instanz einmalig
`python -m classroom_core.instances init NEUES_ZIEL` ausführen; danach `OM_DATA_DIR`
auf `NEUES_ZIEL/<produkt>` setzen. Bestehende Datenbanken nicht initialisieren.
`legacy` und `split` sind ausschließlich für die Migration eines kompatiblen
Altbestands gedacht. Vor Änderungen Backup und Wiederherstellung testen.
`python -m classroom_core.backup ZIEL` sichert nur die konfigurierte Instanz.

Beim ersten Öffnen mit `db.connect` werden neue und bisher unversionierte
Datenbanken automatisch auf den aktuellen Schema-Stand gebracht. Alle ausstehenden Migrationen
laufen in einer Transaktion mit Fremdschlüsselprüfung. Bei Fehlern wird die
Transaktion zurückgerollt. Neuere, unbekannte Versionen werden abgelehnt.
Vor einem Update eine Sicherung erstellen und die Wiederherstellung prüfen.
`PRAGMA user_version` nicht manuell ändern. Neue Schritte in `db.MIGRATIONS`
anhängen, ohne eigene Commits oder `executescript` zu verwenden.

GitHub Actions testet bei Push und Pull Request das installierte Paket mit
Python 3.12 bis 3.14. Die Tests verwenden temporäre Instanzen für alle drei Produkte.

Persönliche Codes speichern Lernstände serverseitig. Gemeinsame Klassencodes
geben keinen Zugriff auf individuellen UserStorage. Die Anwendung verwaltet
lokale Stände selbst. Ablaufbereinigung läuft beim Start und alle sechs Stunden.
Keine realen Daten, Zugangscodes oder Konfigurationsdateien in Issues oder Tests.

## Kompetenztests

Neuer Inhaltstyp `classroom.test/1` für automatisch ausgewertete Diagnoseaufgaben in Material und Aufträgen:
[Format und Einbindung](docs/kompetenztest.md).

## Inhaltskatalog `classroom.catalog/1`

Classroom ist die einzige schreibende Instanz für Inhalte; Material und Kurse werden
Ansichten darauf ([ADR 0001](docs/adr/0001-classroom-als-inhaltsautoritaet.md)).
[catalog/](src/classroom_core/catalog/) beschreibt Inhalte formatunabhängig. Alles Wissen über das
Klassenmanifest Schema 1 (Prüfung beim Veröffentlichen, Stundenkennungen, Einsatzschlüssel,
Webroot-Layout, `due`-Semantik) steht nur in [catalog/schema_v1.py](src/classroom_core/catalog/schema_v1.py);
`classroom_core.manifest` leitet für bestehende Importe dorthin weiter.

- `ContentItem`: stabile Material-ID (`lernapp:<datei>`, `doc:<klasse>:h-<Hash des normalisierten
  PDF-Pfads>`, `foerder:<klasse>:<id>`, `extern:h-…`), Fachangaben, Rolle, Sichtbarkeit, Aliasse
- `ContentVersion`: unveränderlicher Stand mit Dateien nach Rolle (`pdf`, `thumb`, `html`, `h5p`),
  `revision` (Schema 1: `v`), `sha256` und Player-Startdatei; ein abweichender Stand ergibt eine neue Version
- `Placement`: Einsatz mit eigener Kennung `<stunde>:<bereich>:<schlüssel>`, gepinnter Version
  und den früheren Schlüsseln gespeicherter Daten (`om:<stunde>:<set>`, `<set>`, `<datum>|<name>`)
- `Collection` (Stunde oder Kurs) mit `Section`-Abschnitten: Bereiche einer Stunde
  (`material`, `uebungen`, `foerder`) oder Kurskapitel
- `Catalog` je Bereich: `find_collections` (Kennung, frühere Kennung, Datum, `<datum>|<einheit>`),
  `find_placements` (Einsatzkennung oder früherer Schlüssel), `item` (auch über Aliasse)

Alle Objekte sind tief unveränderlich (Tupel, schreibgeschützte Mappings), ein zwischengespeicherter
Katalog kann geteilt werden. Klassenmanifeste Schema 1 werden verlustfrei abgebildet:
`to_manifest_v1(from_manifest_v1(m, "klasse-05")) == m`. Nur dafür nötige Angaben (abgeleitete
Stundenkennungen, abweichende Metadaten desselben Inhalts) stehen gekapselt in
`Catalog.legacy_v1`; `conflicts_v1()` meldet die Abweichungen. Lesen über
`webroot_reader(webroot).catalog("klasse-05")`; neue Konsumenten verwenden die
`CatalogReader`-Schnittstelle statt `manifest.json`. Auch `stats.load_manifest` liest seit 0.3.0
über den Katalog: Es liefert die Schema-1-Projektion als eigene Kopie und vergleicht sie bei
jedem neuen Dateistand mit der Datei. Ist ein Manifest nicht als Katalog darstellbar oder weicht
die Projektion ab, liefert es den Dateiinhalt wie bisher und meldet das im Log.

**Kursraum-Import:** `from_course_preview()` in
[catalog/course_preview.py](src/classroom_core/catalog/course_preview.py) liest das versionierte,
pfadbereinigte Format `h5p-courses.preview/1` aus `h5p_courses.catalog_export.export_course_preview()`.
Der MDX-Parser bleibt dabei ausschließlich im Erzeuger. Eine Kurs-Collection erhält Kapitel als
`Section`s; H5P-Aktivitäten werden als `h5p:<kurs>:<aktivität>` mit gepinnter Paket-SHA256 und
einer `h5p`-Datei abgebildet. Externe Player behalten ihre `ref` als Material-ID und bleiben ohne
erfundenen Hash als auflösbare Referenz bestehen. Absolute Serverpfade, fehlende Pakete/Kapitel,
doppelte IDs und unbekannte Felder werden abgelehnt. Der Import migriert keine Lerngruppen,
Lernstände oder die Kursraum-Laufzeit.

**Releases:** [catalog/release.py](src/classroom_core/catalog/release.py) nimmt ein ZIP mit
genau einer Metadatei (`release.json` als `classroom.release/1` oder `course-preview.json` als
`h5p-courses.preview/1`) und Artefakten unter `files/` entgegen. Vor der Aktivierung prüft es
relative Pfade, ZIP-Einträge, Artefaktmenge, Bytegrößen und SHA-256. Die Release-ID ist der
SHA-256 der kanonischen Metadaten. Unter `OM_DATA_DIR/releases/<scope>/` liegen unveränderliche
Release-Verzeichnisse und eine atomar gewechselte `state.json`; ein Scope-Lock, idempotenter
Republish und Rollback nur über diesen Status sind enthalten. `ReleaseCatalogReader` erfüllt
dieselbe Leser-Schnittstelle wie der Webroot-Leser und prüft bei jedem neuen Status auch die
Artefakt-Hashes. Kurse haben keine Schema-1-Projektion (`manifest_v1()` liefert `None`).

Für Schema-1-Releases normalisiert der Erzeuger mit `normalize_paths_for_release()` alle
Dateiverweise. `legacy_v1.source_paths` bewahrt je Version die ursprünglichen Pfade und die
Hash-Semantik, sodass `to_manifest_v1()` weiterhin bytegleich projiziert und die Normalisierung
idempotent ist. Regulär gilt `sha256`: Bei einer Startdatei muss ihr Artefakt-Hash dem
`ContentVersion.sha256` entsprechen; ohne Startdatei muss bei gesetztem Hash genau eine Datei
hash-passend sein.
Ausschließlich für entsprechend markierte Legacy-Lernapps gilt `revision-prefix`: Schema 1 enthält
dort in `v` den Präfix des tatsächlichen HTML-SHA-256, während `sha256` ein abweichender
Erzeuger-Hash sein kann. Kanonische neue Releases ohne diese Markierung bleiben bei `sha256`.

Nur bei `OM_PRODUCT=classroom` registriert [release.py](src/classroom_core/release.py)
`PUT|POST /api/releases/{scope}` mit Bearer `PUBLISH_KEY` und Pflicht-Header
`X-Release-Previous` (`-` oder bisherige Release-ID) sowie
`POST /api/releases/{scope}/rollback` mit optionalem `{"release_id": "…"}`. Der Upload ist auf
256 MiB begrenzt; ZIP-, Metadaten- und Artefaktlimits werden zusätzlich beim Entpacken geprüft.
Die Endpunkte deployen nichts und führen keinen Paketcode aus.

**Eigentümerbezogene Release-Views:** Migration 8 legt `classroom_views` an. [view_store.py](src/classroom_core/view_store.py)
validiert Name, Art und Scope sowie den Eigentümer und speichert je View eine `release_id`; eindeutig ist
`(lehrer_id, scope)`, sodass verschiedene Lehrkräfte denselben Scope unabhängig verwenden können. Das Auswählen
einer Version und ein Rollback ändern nur diese View, nicht den globalen `ReleaseStore`-Stand. Das Löschen entfernt
nur den View-Datensatz. [catalog/outline.py](src/classroom_core/catalog/outline.py) erzeugt für die Vorschau eine
Allowlist aus Titeln, Struktur und Fachangaben. Nicht öffentliche Inhalte, Lösungen, verborgene Abschnitte und leere
Elemente werden gefiltert; IDs, Pfade, URLs, Hashes, Legacy-Daten, Gruppenangaben und sonstige Properties werden nicht
projiziert. Die Projektion enthält keine Artefakte oder Paketdaten.

Migration 9 übernimmt bestehende Views als Entwürfe. Administratoren vergeben in Classroom
je Lehrkraft, Art und Scope die aufeinander aufbauenden Rechte Lesen, Verwalten und Veröffentlichen.
Bei Veröffentlichung entsteht ein eigener UUID-Link. Zurückziehen sperrt diesen Link,
der Entzug des Veröffentlichungsrechts macht ihn ungültig. Numerische Altlinks bleiben ungültig.
[view_releases.py](src/classroom_core/view_releases.py) prüft den Hash der Metadaten,
speichert gefilterte Gliederungen im Prozess zwischen und berücksichtigt beim Rollback
nur Versionen desselben Katalogtyps. Import, Backup und Restore prüfen alle Dateien.

Migration 10 erhält die bestehenden IDs und öffentlichen Links. Sie verhindert, dass SQLite
gelöschte IDs erneut vergibt. Jede Änderung einer Ansicht erhöht ihre Revision. Formulare mit
veralteter Revision erhalten HTTP 409. Bei mehrfach verwendeten Dokumenten berücksichtigt
der Zeitstrahl Titel, Art und Rolle des jeweiligen Einsatzes. Verborgene Inhalte und als
Lösung eingestufte Dokumente bleiben von der öffentlichen Darstellung ausgeschlossen.

Migration 12 trennt die öffentliche UUID von der Sichtbarkeit. Zurückziehen löscht die UUID
nicht mehr; erneutes Veröffentlichen stellt denselben Link und damit eine konfigurierte
Domainbindung wieder her. Erst Löschen und Neuanlegen erzeugt eine neue UUID.

**Backup und Restore:** [release_backup.py](src/classroom_core/release_backup.py) sichert alle
Scopes mit vollständiger History in ein ZIP mit SHA-256 und Bytegröße je Datei. Beim Backup wird
jeder Scope gesperrt und samt Artefakten validiert; das Ergebnis ist je Scope konsistent, nicht
ein globaler Zeitpunkt über alle Scopes. Der Restore prüft ZIP-Pfade, Hashes und den gesamten
Release-Bestand und akzeptiert ausschließlich ein neues Zielverzeichnis:

```sh
python -m classroom_core.backup /geschuetzt/backup                 # SQLite, separat
python -m classroom_core.release_backup backup /geschuetzt/backup
python -m classroom_core.release_backup restore \
  /geschuetzt/backup/releases-ZEITSTEMPEL.zip /neues/data/releases \
  --database /neues/data/classroom.sqlite3
```

Mit `--database` prüft der Restore vor der Bereitstellung zusätzlich alle View-Verweise der
SQLite-Kopie einschließlich historischer Versionen. Ohne diese Option wird nur das Archiv geprüft.
Das Restore-Ziel `…/releases` darf noch nicht existieren. Datenbank und Releases müssen für eine
echte Instanz gemeinsam aus demselben Wartungsfenster wiederhergestellt werden. Die Archive
ersetzen nicht die separat geschützte Sicherung der Secrets. Sie können nicht öffentliche Inhalte
enthalten und bleiben deshalb schutzbedürftig. Synthetische Klassen- und Kurs-Piloten auf einer
provisionierten Testinstanz sind in `tests/test_release_backup.py` automatisiert. Read-only-Piloten
mit echten Bestandsdaten haben eine vollständige Klasse sowie ein Kurskapitel inklusive HTTP,
Reader, Artefaktbytes und Backup/Restore bestätigt. Ein vollständiger Kurs überschreitet derzeit
das 256-MiB-Uploadlimit; sein Golden Master und die timer-/server-seitige Integration bleiben offen.

## Paketstruktur `classroom_core.player`

- [player/contract.py](src/classroom_core/player/contract.py) — reiner Vertrag (Material, Launch, Event, accept_event, start_player)
- [player/legacy.py](src/classroom_core/player/legacy.py) — Adapter für bestehende Lernapps (Player `lernapp`)
- [player/xapi.py](src/classroom_core/player/xapi.py) — H5P/xAPI-Adapter (Player `h5p`)
- [player/catalog.py](src/classroom_core/player/catalog.py) — Material-Auflösung aus Webroot-URLs
- [player/host.py](src/classroom_core/player/host.py) — Endpunkte und Speicherung am Classroom-Host

## Player-Vertrag v1

Das optionale Modul [player.py](src/classroom_core/player.py) beschreibt Material,
Aktivität, Start und Ereignisse. Es registriert keine Routen. Bestehende
Lernapp-Events und xAPI bleiben unverändert. Ein ausführbares Beispiel mit
Test-Player steht in [test_player.py](tests/test_player.py).

### Veröffentlichung und Start

- Ein Material hat eine stabile ID. Jede Veröffentlichung erhält eine feste
  Version und den SHA-256-Hash der veröffentlichten Paketbytes. Der Herausgeber
  muss den Hash berechnen, beim Laden prüfen und alte Versionen verfügbar halten.
  Eine einmal vergebene Kombination aus ID und Version darf er nicht überschreiben.
- Eine Aktivität bindet genau diese drei Werte. Mehrere Aktivitäten dürfen
  dieselbe Version verwenden. Der Host löst die Referenz aus seinem Katalog auf.
  Ein Start mit abweichender Version oder anderem Hash schlägt fehl.
- Der Host autorisiert den Versuch und vergibt eine eindeutige attempt_id.
  start_player wählt über den Namen im Material eine lokal registrierte
  Fabrik aus und erzeugt pro Start einen Adapter. Der Aufrufer beendet ihn mit
  stop(). Das Python-Protokoll ist für vertrauenswürdige Adapter gedacht.
  Ein Browseradapter muss Absenderfenster und Origin prüfen und beim Beenden
  die Verbindung schließen. Material darf keine Module dynamisch nachladen lassen.

### Nachrichten

Material, Launch und Event tragen jeweils die Protokollkennung classroom.player/1.
Diese ist unabhängig von der Inhaltsversion. Inkompatible Änderungen benötigen
eine neue Kennung. JSON-Schemas lassen sich direkt aus dem Vertrag erzeugen.

```python
from classroom_core.player import Event, Launch, Material

schemas = {model.__name__: model.model_json_schema() for model in (Material, Launch, Event)}
```

Der Adapter sendet UTF-8-JSON über emit. Beispiel für einen Abschluss ohne
Aussage über den Lernerfolg.

```json
{"protocol":"classroom.player/1","attempt_id":"try-1","event_id":"e1","data":{"type":"completed"}}
```

| Ereignis | Fähigkeit | Nutzdaten in data zusätzlich zu type |
|---|---|---|
| started | immer | keine |
| progressed | progress | fraction zwischen 0 und 1 |
| answered | answers | item_id ohne Rohantwort |
| scored | scoring | earned zwischen 0 und maximum, maximum positiv |
| suspended, resumed | resume | keine |
| completed | completion | optional passed, unbekannt bei null |
| submitted | submission | keine |

feedback kündigt die Anzeige von Rückmeldungen an. Zustände, Abgaben und
Feedbacktexte benötigen eigene geschützte Speicherwege. Ein Punktestand
bewirkt keinen automatischen Abschluss.

Der Host erhält über receive nur strukturell geprüfte Ereignisse zum gestarteten
Versuch mit unterstützter Fähigkeit. Er muss beim Speichern Wiederholungen anhand
von (attempt_id, event_id) erkennen, die Gültigkeit der Sitzung und die Reihenfolge
prüfen und bewertungsrelevante Ergebnisse fachlich verifizieren. Bei erneuter
Zustellung bleibt die event_id gleich. Der Vertrag selbst speichert keine Daten.

## Adapter für bestehende Lernapps (Phase 2)

Das Modul [player/legacy.py](src/classroom_core/player/legacy.py) schließt die bestehenden
Mathe- und Informatik-Lernapps an den Vertrag an, ohne die Apps zu ändern. Der
Player-Name lautet `lernapp`; [test_adapters.py](tests/test_adapters.py) ist die
Referenzimplementierung samt Tests.

| Legacy-Nachricht | Ursprung | Vertrags-Events |
|---|---|---|
| postMessage `ggs-lernapp-result` {app, mode, level, correct, total, withHelp, errors, durationMs} | Mathe-Apps (core/embed.js) am Rundenende | `scored` (earned=correct, maximum=total), `completed` (passed=None) |
| report.js task {v, id, ts, type:"task", data:{task, answer, …}} | Informatik-Apps (core/erweiterungen/report.js) | `answered` mit item_id=task; Rohantworten und Protokollsätze werden verworfen |
| report.js round {v, id, ts, type:"round", data:{correct, total, withHelp, durationMs, …}} | Informatik-Apps am Rundenende | `scored`, `completed` (passed=None) |

Festlegungen des Adapters:

- Legacy-Materialien deklarieren die Fähigkeiten `answers`, `scoring`, `completion`
  (`LEGACY_CAPABILITIES`). Sie kennen keine Bestehensgrenze, daher ist `passed`
  immer `None`; `progress`, `resume`, `submission` und `feedback` bleiben außen vor.
- Die event_id eines report.js-Events wird übernommen (Dedup bei erneuter
  Zustellung); Nachrichten ohne konforme ID (z. B. `ggs-lernapp-result`) erhalten
  eine ID aus dem SHA-256 des Inhalts — erneutes Senden derselben Nachricht bleibt
  idempotent.
- `LegacyLernappPlayer` ist der Referenz-Player: `start` emittet `started`,
  `receive_legacy` übersetzt eine Roh-Nachricht der App, `stop` beendet. Im Browser
  ruft der Host-Adapter `receive_legacy` aus seinem postMessage-Listener auf.
- Unbekannte oder kaputte Legacy-Nachrichten lösen ValueError aus und werden vom
  Host geloggt, ohne den Versuch zu beschädigen.

## Host-Anbindung (Phase 3)

[player_host.py](src/classroom_core/player/host.py) führt den Vertrag serverseitig aus
(Migration 4: Tabellen `player_attempts`, `player_events`). Endpunkte (nur am
Classroom-Host, Auth per Bearer-cr-Ticket):

| Endpunkt | Body | Ergebnis |
|---|---|---|
| `POST /api/player/attempts` | `{pos, href}` | `Launch` mit neuer `attempt_id`; Material wird über den Katalog aus dem Webroot aufgelöst (material_id `lernapp:<datei>`, sha256 der veröffentlichten Bytes) |
| `POST /api/player/events` | `{attempt_id, events: [...]}` | fertige Vertrags-Events; Prüfung via `accept_event`, Dedup über `(attempt_id, event_id)` → `{accepted, duplicate, rejected}` |
| `POST /api/player/legacy` | `{attempt_id, messages: [...]}` | Roh-Nachrichten der Apps, server-seitig via `player.legacy` übersetzt, dann wie `events` |

Ein Versuch gehört dem Pseudonym des Tickets; fremde `attempt_id` → 404. Rohantworten
werden nirgends gespeichert. Browser-Adapter: `player-host.js` im classroom_frontend
(prüft Origin und Absenderfenster, schickt Legacy-Nachrichten an `/api/player/legacy`).
Tests: [test_player_host.py](tests/test_player_host.py).

## H5P als nativer Player (Phase 4)

H5P-Kurse sind Materialien mit Player `h5p` und den Fähigkeiten `progress`, `answers`,
`scoring`, `resume`, `completion`, `submission` (`H5P_CAPABILITIES`,
[h5p_material](src/classroom_core/player/xapi.py)). Der Katalog löst Kurs-URLs
`/klasse-…/kurse/<slug>/` auf (sha256 über den Verzeichnisinhalt), Apps weiterhin
`/klasse-…/apps/<datei>.html` als Player `lernapp`.

xAPI-Statements der H5P-Laufzeit werden serverseitig übersetzt
(`translate_xapi` in [player/xapi.py](src/classroom_core/player/xapi.py)):

| xAPI-Verb | Vertrags-Event |
|---|---|
| answered | `answered` (item_id aus der Objekt-ID) |
| scored | `scored` (raw/max; raw fehlt → scaled×max) |
| completed (mit Score) | `scored` + `completed` (passed aus success/scaled) |
| passed / failed | `completed` mit passed true/false |
| progressed | `progressed` (scaled oder extensions) |
| suspended / resumed / submitted | gleichnamig |
| attempted / interacted | ignoriert; Unbekanntes wird abgelehnt |

Neuer Endpunkt `POST /api/player/xapi` {attempt_id, statements: [...]} — nur für Versuche
mit Player `h5p`. event_id ist die Statement-ID (Dedup). Browser-seitig erkennt
`player-host.js` xAPI-Nachrichten (verb+object) und schickt sie dorthin.
Lehrkraft-Ansicht: `GET /classroom/api/player/{auftrag_id}` im classroom_frontend
(neuester Stand je Pseudonym/Position/Ereignistyp). Tests: test_adapters.py,
test_player_host.py, frontend tests/test_player_api.py.
