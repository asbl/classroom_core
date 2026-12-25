# Inhaltstyp Kompetenztest (`classroom.test/1`)

Ein Kompetenztest prüft, ob jemand eine Kompetenz beherrscht. Er ist eine JSON-Datei ohne ausführbaren Inhalt.
Classroom zeigt die Aufgaben an und wertet sie auf dem Server aus. Der Typ ist nicht an Selbstdiagnosebögen gebunden.

- Format, Auswertung: `classroom_core/kompetenztest.py`
- Oberfläche: `classroom_frontend/static/classroom-test.js` und `.css`
- Eigene Seite: `/classroom/test/<klasse>/<name>`, optional `?kompetenzen=3,4`; in Aufträgen zusätzlich `pos=<index>` und das Classroom-Ticket im Fragment

## Wo er vorkommt

| Kontext | Einbindung | Speicherung |
|---|---|---|
| Selbstdiagnosebogen | `diagnose[].test` nennt das Set. „Teste dich“ öffnet die gleich nummerierte Kompetenz | Punkte je Kompetenz als Event `test` |
| Übungsliste einer Stunde | normaler Eintrag in `uebungen` | ebenso |
| Classroom-Auftrag | Karte im Katalog wie jede Übung | Fortschritt und Player-Events des Auftrags |
| eigene Seite | `ClassroomTest.starte({ziel, senden, …})`; nur leere HTML-Hülle öffentlich, POST mit Ticket + Position oder Lehrkraft-Login | entscheidet der Aufrufer |

Im Klassenmanifest ist ein Test eine Übung mit der Adresse einer Testdatei:

```json
{"set": "test-potenzen", "titel": "Teste dich", "url": "/klasse-10/tests/potenzen.json", "sha256": "…"}
```

Im Katalog wird daraus ein Inhalt `test:<klasse>:<name>` mit dem Player `test`.

## Aufbau

```yaml
schema: classroom.test/1
titel: Potenzen
kompetenzen:
  - id: "1"                     # beim Selbstdiagnosebogen die Nummer
    titel: Potenzen berechnen
    tipp: Verdopple.            # optional, erscheint nur nach einem nicht bestandenen Test
    ueben: {app: c11_potenzrechnung, modus: regeln, stufe: 1}   # optional, siehe unten
    aufgaben:
      - typ: eingabe
        text: Berechne.
        kompetenz: Ich kann …   # optional
        felder: [{vor: "{{a}} =", loesung: "{{e}}"}]
        varianten: [{a: "2^{5}", e: 32}, {a: "3^{4}", e: 81}]
        erklaerung: …           # optional, erscheint nach der Auswertung
```

Jede Variante ersetzt die Platzhalter `{{name}}` in allen Texten, Lösungen und Grafiken. Bei jedem Versuch
wird eine Variante gezogen, die Antworten werden gemischt. Werte stehen ausdrücklich da, es gibt keine Formeln.

| `typ` | Felder | Punkte |
|---|---|---|
| `eingabe` | `felder: [{vor, nach, art, loesung, falsch}]`, `loesung` als Wert oder Liste erlaubter Schreibweisen | je Feld |
| `auswahl` | `optionen: [{text, richtig, hinweis, fehler}]`, `mehrere: true` bei mehreren richtigen | 1 |
| `zuordnung` | `kategorien`, `zeilen: [{text, loesung}]` | je Zeile |
| `reihenfolge` | `zeilen` in richtiger Folge, `stoerer`, `als_code: true` | 1 |

`fest: true` verhindert das Mischen bei `auswahl` und `zuordnung`. `hinweis` erklärt genau den Denkfehler einer
falschen Option, `fehler` gibt ihm einen kurzen Namen. Bei Eingabefeldern nennt
`falsch: [{wert, fehler, hinweis}]` typische falsche Eingaben. Ein Wert darf nur zu einem Fehler gehören und nicht
als richtig zählen. Lernende lesen „Fehlername. Hinweis“. Bestanden ist eine Kompetenz mit höchstens einem Fehler
oder ab 80 % der Punkte. Ohne einen einzigen Punkt ist sie nie bestanden.

`ueben` nennt eine Lernapp für die Zeit nach einem Fehler. Die Auswertung gibt den Verweis nur zu nicht
bestandenen Kompetenzen zurück. Classroom macht daraus einen Link in den App-Katalog; unbekannte Apps entfallen.

`art` eines Eingabefelds:

- `zahl` (Standard): `15 096`, `15.096`, `-0,5`, `1/8`. Verglichen wird der Wert.
- `menge`: `-2; 2`, auch `±2`; mehrdeutige Tausender-/Dezimalpunkte wie `1.234` werden abgelehnt
- `term`: `3^6`, `3⁶`, `8/x^2`. Verglichen wird die Schreibweise, nicht die Umformung. Andere richtige Formen angeben.
- `text`: ohne Groß- und Kleinschreibung
- `code`: ohne Leerraum, `'` gleich `"`

Auszeichnung in Texten: `^{hoch}`, `_{tief}`, `frac{a}{b}`, `**fett**`, `` `code` ``, Zeilenumbruch. `code:` zeigt
einen Codeblock. HTML wird als Text angezeigt.

`grafik` mit `art`: `punktefeld` (zeilen, spalten, teilung), `flaeche` (oben, links, felder), `rechenstrich`
(knoten, spruenge), `koordinaten` (x, y, graphen mit y = a(x − h)^n + k), `tabelle` (kopf, zeilen), `klasse`
(name, attribute, methoden).

## Vom Bogen zum Test

In der Materialwerkstatt liegt neben `selbstdiagnose.qmd` die Datei `selbstdiagnose.test.yaml` mit `titel`, `thema`
und `nummern: {1: [Aufgaben], …}`. Titel, Ich-kann-Sätze und Tipps kommen beim Paketbau aus dem Bogen.
`kompetenz: 2` meint dort den zweiten Ich-kann-Satz der Nummer. Jede Bogennummer braucht einen YAML-Eintrag und
jede Ich-kann-Aussage eine Aufgabe; fehlt etwas, bricht der Bau ab. Die YAML-Datei ist Teil der
Veröffentlichungsrevision. `inv paketcheck` prüft jede Variante gegen das Format.

Kopfübungen: Liegt neben einem Arbeitsblatt `<blatt>.test.yaml` mit `titel` und `aufgaben`, wird jede Aufgabe eine
eigene Kompetenz mit sprechender `id`. Das Manifest kennzeichnet die Übung mit `art: Kopfübung`.

## Auswertung und Zugriff

Ein Start liefert eine zufällige `attempt`-Kennung, niemals einen Client-Seed. Die Auswertung akzeptiert nur
den zugehörigen, noch nicht verbrauchten serverseitigen Versuch. Versuch, Nutzer-/Aktionskontext, Test-Hash und
freigegebene Kompetenzen sind aneinander gebunden; ein Versuch läuft nach zwei Stunden ab und ist nur einmal
auswertbar. Die Materialansicht prüft ihren Lerncode und die Aktionsfreigabe. Die eigenständige Seite prüft beim
POST ein Classroom-Ticket samt Auftragsposition oder den Lehrkraft-Login; ihr öffentlicher GET liefert nur die
HTML-Hülle ohne Aufgaben oder Lösungen.

## Daten

Die Lösungen verlassen den Server erst mit der Auswertung. Gespeichert werden im Material nur richtige und
mögliche Punkte je Kompetenz, bei Klassencodes mit Gerätekennung. Für die kurze Versuchsdauer speichert die
Tabelle `kompetenztest_attempts` nur Versuchkennung, Kontext, Test-Hash, Kompetenzauswahl, Seed, Zeitstempel und
Verbrauchsflag; eingegebene Antworten werden nie gespeichert. Der Client kann die Punkte-Events nicht selbst
schreiben. In Aufträgen meldet der Browser das Ergebnis wie bei den Lernapps. Zusätzlich speichert der Server in
`kompetenztest_ergebnisse` die Punkte des ersten Versuchs je Pseudonym, Position und Kompetenz. Daraus sieht die
Lehrkraft ab drei Personen, welche Aufgabe schwerfiel; mit dem Auftrag werden die Punkte gelöscht. Bei
Gruppendiagnosen speichert der Server zum ersten Versuch außerdem die Namen der erkannten Fehler je Kürzel, nie die
Antwort selbst. Nur die Lehrkraft sieht sie unter „Diagnose & Förderung“; mit dem Auftrag werden sie gelöscht. In der Selbstdiagnose-Auswertung
zählt je Nummer der neueste Versuch.
