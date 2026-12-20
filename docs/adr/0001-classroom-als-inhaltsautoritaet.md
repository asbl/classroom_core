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

Damit ist die Aussage „Die Veröffentlichung bleibt bei Material“ in
`online-material/docs/instanzen.md` abgelöst.

## Stabile Material-IDs (Altbestand)

| Inhalt | ID |
|---|---|
| Lernapp der Klasse | `lernapp:<datei>` (gleich wie `player/catalog.py`) |
| andere Online-Übung | `extern:h-<hash der URL ohne Query>` |
| Material (Arbeitsblatt, Lösung …) | `doc:<klasse>:h-<hash des PDF-Pfads>` |
| Förderangebot | `foerder:<klasse>:<id>` |

Material wird über den PDF-Pfad identifiziert (`doc:<klasse>:h-<hash>`), weil `name` nur
innerhalb einer Stunde eindeutig ist. Bei Apps beschreiben `app_titel`, `thumb` und `titel`
die Variante (Modus/Stufe) und gehören zum Einsatz. Nicht darstellbare Namen werden gehasht
(`…:h-<sha256[:24]>`). Bestehende Stunden-
kennungen (`id`, `id_alt`, abgeleitete `std-…`) bleiben unverändert und sind als
`collection_id`/`aliases` auflösbar. Weichen Einsätze desselben Inhalts in ihren
Metadaten ab, hält der Katalog das als `Placement.overrides` fest (`Catalog.conflicts()`).

## Offene Entscheidungen

Diese Punkte sind noch nicht entschieden. Bis dahin wird nichts umgesetzt, was von ihnen abhängt.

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
2. Konsumenten in Core und Frontend auf `CatalogReader` umstellen; Golden-Master-Tests
   für die bestehenden Auswertungen. Erledigt mit Core/Frontend 0.3.0: `stats.load_manifest`
   liefert die Schema-1-Projektion des Katalogs, Klassenlisten kommen aus
   `webroot_reader().scopes()`, der doppelte Manifestleser im Frontend entfällt. Golden Master
   auf den veröffentlichten Manifesten klasse-05/-10/-12 bytegleich. Offen: App-Katalog
   `klasse-katalog/katalog.json` und `player/catalog.py` lesen noch Dateien direkt.
3. Kursraum-Import in den Katalog (Collection-Typ `course`).
4. Release-Endpunkt in Classroom, Pilotklasse und Pilotkurs.
5. Lernlaufzeit, Identität und Datenmigration (nach den offenen Entscheidungen).
6. View-Bindung der Domains, Rückbau der Altpfade.

## Konsequenzen

- Neue Lesezugriffe auf `manifest.json` außerhalb von `catalog/` sind zu vermeiden.
- Jede Änderung an der Schema-1-Abbildung muss den Verlustfrei-Test bestehen.
- Alte IDs, Stundenkennungen, Codes und Inhaltsversionen bleiben auflösbar, solange
  Aufträge, Events oder Statistiken darauf verweisen.
