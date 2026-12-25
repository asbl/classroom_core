# ADR 0001: Classroom als einzige Instanz für Inhalte, Lerndaten und Auswertung

Status: angenommen (20.12.2026), offene Punkte unten
Betrifft: classroom_core, classroom_frontend, online-material, h5p-courses, om-statistik

## Kontext

Heute pflegen drei Anwendungen eigene Bestände:

- `material.it-teaching.de` nimmt Klassenpakete über `/api/publish` an, hält Codes,
  Events, UserStorage und xAPI und hat eine eigene Lehrer-Auswertung.
- `classroom.it-teaching.de` / `classroom.opencoding.de` liest dieselben Manifeste direkt
  aus dem Webroot und hält Aufträge, Pseudonyme, Fortschritt und Player-Versuche.
- `courses.opencoding.de` (Kursraum, h5p-courses) hat eine eigene Datenbank mit Kursen,
  Lerngruppen, Codes, Fortschritt, Abgaben, Kommentaren und eigener Lehrer-Auswertung.

Dadurch existieren Metadatenableitung, Lehrkraft-Logins, Code- und Sitzungsverwaltung,
xAPI-Endpunkte, Player-Brücken, Versionierung und Cleanup mehrfach.

## Entscheidung

1. **Classroom ist die einzige schreibende Instanz** für Inhalte und Metadaten.
   Erzeuger (Materialwerkstatt, künftig Kurswerkstatt) veröffentlichen Releases nach
   Classroom. Rendering bleibt beim Erzeuger; Classroom prüft und speichert, führt aber
   keinen QMD-, MDX- oder Paketcode aus.
2. **`material.it-teaching.de` und `courses.opencoding.de` sind Ansichten** auf Classroom:
   eine Domain wird an eine veröffentlichte View gebunden und von Classroom ausgeliefert.
   Sie haben keinen eigenen Inhaltsbestand, keine eigene Datenbank und keinen eigenen
   Publish- oder Importweg.
3. **Classroom ist autoritativ für Lerndaten und die gesamte Lehrer-Auswertung**,
   einschließlich der bestehenden Material- und Kursraum-Auswertung. Diese wird zuerst
   fachlich unverändert übernommen (Golden Master), erst danach umgebaut.
4. **Kanonisches Format ist `classroom.catalog/1`** (`classroom_core.catalog`).
   Klassenmanifest Schema 1 bleibt Import- und Kompatibilitätsformat; die Abbildung ist
   verlustfrei und wird durch Tests erzwungen.
5. **Konsumenten lesen über einen `CatalogReader`**, nicht über Manifestdateien.
6. **Kein dauerhafter Dual-Write.** Während jeder Umstellung gibt es genau einen Writer.

### Nachtrag: gerenderte eigene Arbeitsblattkopien

Die Regel „Classroom führt keinen QMD-, MDX- oder Paketcode aus“ gilt weiterhin für den
Classroom-Prozess. Für private Lehrkraft-Kopien kann ein **separater interner
`material-renderer`-Dienst** die Vorschau, Druckfassung und PDF erzeugen. Er verwendet
dasselbe eigenständige Engine-Paket wie die Materialwerkstatt, aber kein von Classroom
nachgebautes Rendering. Der Dienst erhält nur ein validiertes Renderpaket und den Text der
eigenen Kopie, authentifiziert den Aufruf und isoliert jeden Build in einem frischen Worker
mit Wegwerf-Arbeitsbereich und kleiner Umgebung.

Das veröffentlichte Standardrendering bleibt beim Erzeuger. Der Zusatzdienst verändert
weder Release noch Materialwerkstatt und wird nicht für Schüler oder öffentliche Seiten
verwendet. `renderpaket` ist eine optionale Rolle für lehrkraftinterne Dateien; es ist nicht in
den öffentlichen Datei-Freigaben enthalten. Private `_local`-Vorlagen, Filter und rohe
verschachtelte Quellen werden nicht ungeprüft übernommen. Öffentliche Fallbacks werden
als Warnung angezeigt; nicht sicher paketierbare Abhängigkeiten verhindern das
Online-Renderpaket, statt Inhalt still zu verändern.

Damit ist die Aussage „Die Veröffentlichung bleibt bei Material“ in
`online-material/docs/instanzen.md` abgelöst.

## Stabile Material-IDs (Altbestand)

| Inhalt | ID |
|---|---|
| Lernapp | `lernapp:<datei>` (gleich wie `player/catalog.py`); Kopien sind Versionen |
| andere Online-Übung | `extern:h-<hash der URL ohne Query>` |
| Material (Arbeitsblatt, Lösung …) | `doc:<klasse>:h-<hash des normalisierten PDF-Pfads>` |
| Förderangebot | `foerder:<klasse>:<id>` |

Material wird über den PDF-Pfad identifiziert, weil `name` nur innerhalb einer Stunde
eindeutig ist. Der Pfad wird vorher auf den Pfad relativ zum Webroot normalisiert, damit
relative, absolute und URL-Schreibweisen derselben Datei dieselbe ID ergeben. Nicht
darstellbare Namen werden gehasht (`…:h-<sha256[:24]>`).

### Kursraum-IDs beim Import

Der Import `h5p-courses.preview/1` verwendet den Kurs-Slug als `CollectionId` und
`<kurs>:<kapitel>:<aktivität>` als `PlacementId`. Eine H5P-Aktivität wird als
`h5p:<kurs>:<aktivität>` geführt; ihre unveränderliche Version ist der vollständige
Paket-SHA256. Bei einem anderen Player bleibt die vorhandene `ref` unverändert die
Material-ID. Diese Referenz enthält keinen erfundenen Hash und folgt der aktuellen
Version. Ein Kurs-Slug ist damit Teil der Identität; eine spätere Umbenennung braucht
einen ausdrücklich gepflegten Alias, keine stille Neufassung. Die in Kursquellen vorkommenden
Schreibweisen `mathe:` und `lernapp:` werden nicht stillschweigend angeglichen. Auch das
Mapping zwischen der bisherigen Kurs-URL-ID `h5p:<kurs-slug>` und den einzelnen
Aktivitäts-IDs bleibt für Release-Leser und Laufzeit ausdrücklich zu entscheiden.

## Struktur

- **Inhalt und Version sind getrennt.** `ContentItem` trägt Identität und Fachangaben,
  `ContentVersion` den unveränderlichen Stand (Dateien, `revision`, `sha256`, Startdatei).
  Ein Einsatz pinnt eine Version oder folgt der aktuellen. Grundlage für Release und Rollback.
- **Einsätze haben eine eigene Kennung** `<stunde>:<bereich>:<schlüssel>` und führen die
  Schlüssel, unter denen gespeicherte Daten sie ansprechen (`om:<stunde>:<set>`, `<set>`,
  `<datum>|<name>`). Abgleich mit `manifest_index` und den Lösungsschlüsseln auf dem
  veröffentlichten Bestand: alle 656 Index- und alle Lösungsschlüssel aufgelöst.
- **Ein Abschnittskonzept** für Stunden (Bereiche `material`, `uebungen`, `foerder`) und
  Kurse (Kapitel mit Termin, optional, ausgeblendet). Erzeugerbezogene Kapitelangaben
  stehen in `Section.props`; nicht darstellbare Angaben werden bei der Schema-1-Projektion
  abgelehnt statt verworfen. H5P-Pakete haben eine eigene Dateirole `h5p`.
- **Tief unveränderlich**, damit ein zwischengespeicherter Katalog geteilt werden kann.
- **Altformat gekapselt:** Nur für die Rückübersetzung nötige Angaben stehen in
  `Catalog.legacy_v1`, dessen Aufbau ausschließlich `manifest_v1.py` kennt. Bei Apps
  beschreiben `app_titel`, `thumb` und `titel` die Variante (Modus/Stufe) und gehören zum
  Einsatz; weichen Inhaltsangaben desselben Inhalts ab, meldet `conflicts_v1()` das.
- **Release-Pfade und Hash-Semantik bleiben rückübersetzbar.** `normalize_paths_for_release()`
  kanonisiert Dateiverweise; `legacy_v1.source_paths` hält die Schema-1-Originale je Version fest.
  Regulär prüft `sha256` den Artefakt-Hash, ohne Startdatei bei gesetztem Hash nur genau eine
  hash-passende Datei. Markierte Legacy-Lernapps verwenden abweichend den tatsächlichen HTML-Hash-Präfix aus
  `v`/`revision`, weil ihr Schema-1-`sha256` ein Erzeuger-Hash sein kann. Diese Ausnahme gilt
  nicht für kanonische neue Releases.
- **Sichtbarkeit** ist Teil des Inhalts (`public`/`teacher`). Schema-1-Manifeste sind
  öffentlich ausgeliefert, ihr Inhalt ist daher `public`; zeitgesteuerte Lösungsfreigaben
  wendet die View zur Laufzeit an.

## Release-View-MVP

Als erster, von den offenen Laufzeitentscheidungen unabhängiger Schritt verwaltet Classroom eigentümerbezogene
Release-Views für Material und Kurse:

- `classroom_views` bindet eine View an ihre Lehrkraft, Art, Scope und eine ausgewählte `release_id`. Eindeutig ist
  `(lehrer_id, scope)`; verschiedene Lehrkräfte können denselben Scope daher unabhängig verwenden.
- Versionswahl und Rollback ändern nur die View, niemals den globalen `ReleaseStore`-Stand. Das Löschen entfernt nur
  den View-Datensatz. Die Anmeldung legt den Eigentümer fest; fremde Views liefern 404. Die Historie zeigt nur typgleiche Releases.
- Admins erteilen pro Lehrkraft, Art und Scope Leserechte, Verwaltungsrechte oder Veröffentlichungsrechte.
  Neue und migrierte Views sind Entwürfe. Erst die Veröffentlichung erzeugt eine öffentliche UUID.
  Zurückziehen und der Entzug des Veröffentlichungsrechts machen den Link dauerhaft ungültig.
  Die Rechte für Auswertungen und Lernstände bleiben eine separate Entscheidung.
- Die öffentliche Vorschau unter Classroom projiziert ausschließlich eine Allowlist aus Titeln, Struktur und
  Fachangaben. Sie filtert nicht öffentliche Inhalte, Lösungen, verborgene Abschnitte und leere Elemente und gibt
  keine IDs, Pfade, URLs, Hashes, Legacy-Daten, Gruppenangaben, Datei-Downloads oder Paketinhalte aus.
- Nicht enthalten sind Kurseditor, Lerngruppen, Lernstände, automatische Domainumstellung und Rückbau der Altpfade.

**Nachtrag zu Migration 12:** Die öffentliche UUID bleibt beim Zurückziehen nun erhalten.
Erneutes Veröffentlichen stellt denselben Link und eine konfigurierte Domainbindung wieder her;
die oben beschriebene dauerhafte Invalidierung durch Zurückziehen wird damit ersetzt.

## Offene Entscheidungen

Diese Punkte sind noch nicht entschieden. Bis dahin wird nichts umgesetzt, was von ihnen abhängt. Das
Release-View-MVP oben ist bewusst unabhängig davon und trifft keine dieser Entscheidungen vorweg.

- **Lernidentität:** Soll das Kursraum-Modell (Lerngruppe → Teilnehmende → Einladungs-/
  Wiederzugangscode) die gemeinsame Grundlage für Material-Codes, Classroom-Aufträge und
  Kurse werden? (Empfehlung: ja)
- **Kursraum-Altgruppen:** migrieren oder im Kursraum auslaufen lassen?
- **Kurswerkstatt:** eigener Erzeugerdienst (Empfehlung) oder Teil des Lehrerbereichs?
- **Berechtigungsmatrix** für die bisher klassenübergreifende Material- und Kursraum-
  Auswertung gegenüber den eigentümerbezogenen Classroom-Aufträgen.
- **Externe Views mit geschützten Inhalten:** zunächst nur öffentliche Views.

## Umsetzungsschritte

1. Katalogkern und Schema-1-Abbildung, Webroot-Leser (erledigt mit diesem ADR).
2. Ein Zugriffsweg für alle Konsumenten in Core und Frontend; Golden-Master-Tests
   für die bestehenden Auswertungen. Erledigt mit Core/Frontend 0.3.0: `stats.load_manifest`
   liefert die Schema-1-Projektion des Katalogs, Klassenlisten kommen aus
   `webroot_reader().scopes()`, der doppelte Manifestleser im Frontend entfällt. Golden Master
   auf den veröffentlichten Manifesten klasse-05/-10/-12 bytegleich. Offen: App-Katalog
   `klasse-katalog/katalog.json` und `player/catalog.py` lesen noch Dateien direkt.
   Strukturumbau nach Audit (20.12.2026): Inhalt/Version getrennt, Einsatzkennungen mit
   Altschlüsseln, ein Abschnittskonzept, tiefe Unveränderlichkeit, Altformat gekapselt,
   Pfadnormalisierung, Sichtbarkeit, Prüfung überschneidender Angaben. Golden Master
   weiterhin bytegleich.
   Schema-1-Wissen zusammengeführt (20.12.2026): `catalog/schema_v1.py` enthält Prüfung
   (`pruefe_manifest_v1`, bisher `publish._manifest` in online-material), Stundenkennungen
   und Einsatzschlüssel (bisher `manifest.py`, jetzt Weiterleitung), Webroot-Layout und
   Material-IDs (bisher doppelt in `player/catalog.py` und `manifest_v1.py`), `due`-Semantik
   (bisher `stats.py`) und App-Versionen. Ein Test wacht darüber, dass `manifest.json` nur der
   Katalogleser öffnet und Layout-Muster nur in `schema_v1.py` stehen. Noch offen: Die
   Konsumenten arbeiten weiter mit Schema-1-Dicts statt mit dem Modell; die Paketprüfung
   `publish.qualitaet` (PDF-Seiten, App-Marker) bleibt vorerst in online-material und soll als
   Erzeugerprüfung vor den Release-Endpunkt ziehen.
3. Kursraum-Import in den Katalog (Collection-Typ `course`). Umgesetzt als
   `h5p_courses.catalog_export.export_course_preview()` und
   `classroom_core.catalog.from_course_preview()`: Der vorhandene `preview_course()`-Plan
   wird als `h5p-courses.preview/1` ohne absolute Pfade exportiert und strikt auf das
   Katalogmodell abgebildet. Tests decken H5P- und externe Aktivitäten, Kapitelflags,
   Paket-Hashes, Mehrfachverwendung externer Referenzen, JSON-Roundtrip und Fehlerfälle ab.
   Offen bleiben die Übernahme der Kursraum-Laufzeit und ihrer Lerndaten sowie die fachliche
   Zuordnung alter Kurs-IDs.
4. Release-Endpunkt in Classroom, Pilotklasse und Pilotkurs. Release-Speicher, Reader und
   authentifizierte HTTP-Endpunkte sind umgesetzt: `catalog/release.py` prüft ZIP-Pfade,
   Artefaktmenge, Bytegrößen und SHA-256 vor der atomaren Aktivierung; Release-Verzeichnisse
   bleiben unveränderlich, Republish ist idempotent und Rollback wechselt nur `state.json`.
   `ReleaseCatalogReader` erfüllt die Reader-Schnittstelle. Die HTTP-Routen gelten nur für
   `OM_PRODUCT=classroom`, verlangen Bearer `PUBLISH_KEY` und `X-Release-Previous` und deployen
   nichts. Tests decken kanonisches `release.json` und `course-preview.json`, Hash-/Größenfehler,
   Zip-Slip, Symlinks, idempotenten Publish, zweiten Release, Rollback, Reader-Cache, Auth,
   Preconditions und Limits ab. Ein temporärer Kreuz-Repository-Pilot von echtem
   `export_course_preview()` über HTTP bis zum Reader bestätigt Katalogwerte und Paketbytes.
   `release_backup.py` ergänzt ein je Scope konsistentes Backup der vollständigen History und
   einen geprüften Restore ausschließlich in ein neues Release-Wurzelverzeichnis; SQLite bleibt
   ein separater Sicherungsweg. Neun Tests decken Roundtrip, History, Manipulationsfälle und
   einen provisionierten Testinstanz-Piloten mit HTTP-Publish vor und nach dem Restore ab.
   Synthetische Klassen- und Kursdaten behalten dabei Manifeste beziehungsweise Katalogwerte
   und Artefaktbytes. Read-only-Piloten mit dem echten Produktivbestand bestätigen `klasse-12`
   vollständig (Schema-1-Roundtrip, 32 Artefakte, HTTP, Reader, Backup/Restore) und das echte
   Kapitel `016-abstrakte-klassen` mit sechs H5P-Paketen ebenso. Ein vollständiger Kurs bleibt
   wegen des 256-MiB-Uploadlimits offen; ebenso die timer-/server-seitige Backup-Einbindung und
   der Golden Master der vollständigen echten Kursansicht. Am Server wurden keine Daten verändert.
   Der Pilot lässt sich über `OM_CATALOG_RELEASE_CLASSES` für einzelne Klassen aktivieren.
   `classroom_reader` bindet je Anfrage und ausgewählter Klasse den geprüften öffentlichen
   Klassenimport. Bei fehlendem Stand entfallen die betreffenden Karten. Abhängige
   Lernfunktionen antworten mit HTTP 503. Verwendet wird der aktive Release des Scopes,
   unabhängig vom Versionsstand einzelner Materialansichten. App-Statistik,
   Lernstandszuordnung, Diagnose, Förderung, Feedback und Lösungsregeln verwenden
   dieselbe Auswahl. Der Player liest die ausgelieferten App-Dateien weiterhin im Webroot.
   Private Materialvorschauen dürfen einzelne geprüfte JPEG-Vorschaubilder sichtbarer
   Materialien mit Leserecht abrufen. Öffentliche Gliederungen bleiben dateifrei.
5. Lernlaufzeit, Identität und Datenmigration (nach den offenen Entscheidungen).
6. View-Bindung der Domains, Rückbau der Altpfade. Weiter offen; das Release-View-MVP ersetzt keine Domainumstellung.

## Konsequenzen

- `manifest.json` liest nur `catalog/reader.py`; Schema-1-Format und Webroot-Layout stehen nur in
  `catalog/schema_v1.py` (durch `tests/test_schema_v1.py` geprüft).
- Jede Änderung an der Schema-1-Abbildung muss den Verlustfrei-Test bestehen.
- Alte IDs, Stundenkennungen, Codes und Inhaltsversionen bleiben auflösbar, solange
  Aufträge, Events oder Statistiken darauf verweisen.
