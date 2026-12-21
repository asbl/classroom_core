"""Lehrkraft-Dashboard (/lehrkraft) — Login per Bcrypt-Passwort, Session-Cookie.

Übersicht je Code (Label „ABCD-****“): Aufgaben gesamt, ohne Hilfe richtig, mit Hilfe richtig,
falsch, Wiederholungen danach, Zeit (ms), aktiv vor/nach due (aus dem Manifest im Webroot),
Logins (session-Events) je Code. Klassenweit: Nutzungsstatistik (Logins gesamt/7 Tage, aktive
Codes, Aufgaben, ok0-Quote, Aktivität je Tag), häufigste Fehlertypen.
Detail je Code (anzeigen, Ablauf ändern, entfernen = sperren + Daten sofort löschen),
Export als CSV (Semikolon, deutsch) und JSON. Kein Klartext-Code, keine Namen.
"""

from __future__ import annotations

import csv
import html
import io
import sqlite3
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import totp
from .klasse import foerder_liste, hervorgehoben
from .stats import SCHULZEIT, cockpit_zeitraum
from .stats import code_rows, fehler_hotspots, klassen_name, lokalzeit, nutzungs_stats, set_overview
from .teacher_auth import (_require, _token_ok, einrichten, einrichten_page, login, login_page,
                           logout, zwei_faktor, zwei_faktor_page)
from .teacher_codes import code_ablauf, code_detail, code_entfernen, codes_form_page, create_codes
from .teacher_layout import _balken, _e, _klassen, _klassen_query, _page, _typ, _catalog, stylesheet


def empfehlungen(einzel, klasse):
    gruppen = {}
    for row in einzel:
        typen = {typ for eintrag in row['aktuell']['per_einsatz'].values() for typ in eintrag['fehler']}
        for typ in typen:
            gruppen[typ] = gruppen.get(typ, 0) + 1
    hinweise = []
    for typ, anzahl in sorted(gruppen.items(), key=lambda paar: (-paar[1], paar[0]))[:3]:
        aktion = 'Gemeinsam wiederholen' if anzahl >= 3 and anzahl * 3 >= len(einzel) else 'Gezielt fördern'
        hinweise.append(f"<li>{aktion}: {_e(typ)} bei {anzahl} von {len(einzel)} Einzelcodes · "
                        f"<a href='/lehrkraft/foerder?klasse={_e(klasse)}&amp;typ={_e(typ)}&amp;cockpit=1#zuweisen'>Übung auswählen</a></li>")
    offen = [row for row in einzel if not row['aktuell']['n']]
    if offen:
        links = ' '.join(f"<a href='/lehrkraft/code/{row['id']}'>{_e(row['label'])}</a>" for row in offen)
        hinweise.append(f'<li><details><summary>Nachfragen: Einzelcodes ohne gemeldete Aufgabe ({len(offen)})</summary>'
                        f'{links}</details></li>')
    stark = sum(row['aktuell']['n'] >= 10 and row['aktuell']['ok0'] * 10 >= row['aktuell']['n'] * 9 for row in einzel)
    if stark:
        hinweise.append(f"<li>Vertiefung prüfen: {stark} von {len(einzel)} Einzelcodes mit mindestens 90 % ohne Hilfe richtig "
                        f"(ab 10 Aufgaben) · <a href='/lehrkraft/hervorheben?klasse={_e(klasse)}'>Stunde auswählen</a></li>")
    return '<ul>' + ''.join(hinweise) + '</ul>' if hinweise else ''


def unterrichts_cockpit(db, rows, klasse, heute):
    gueltig = [row for row in rows if not row['revoked'] and row['expires'] >= heute]
    einzel = [row for row in gueltig if row['kind'] == 'einzeln']
    aktiv = sum(bool(row['aktuell']['n']) for row in einzel)
    gesamt = sum(row['aktuell']['n'] for row in gueltig)
    richtig = sum(row['aktuell']['ok0'] for row in gueltig)
    quote = f'{100 * richtig / gesamt:.0f} %' if gesamt else '—'
    teilnahme = f'{aktiv} von {len(einzel)}' if einzel else '—'
    titel = klassen_name(klasse) if klasse else 'Alle Klassen'
    teile = [f"<section class='cockpit'><h2>Unterrichts-Cockpit · {_e(titel)}</h2>",
             "<div class='muted'>Letzte 7 Tage einschließlich heute · gültige Codes</div>",
             "<div class='kennzahlen'>",
             f"<div><strong>{teilnahme}</strong>Einzelcodes mit Aufgaben</div>",
             f"<div><strong>{gesamt}</strong>gemeldete Aufgaben</div>",
             f"<div><strong>{quote}</strong>ohne Hilfe richtig</div></div>"]
    if len(gueltig) > len(einzel):
        teile.append("<p class='hinweis'>Aufgaben und Quote enthalten auch Klassencodes. "
                     "Einzelne Lernende lassen sich damit nicht unterscheiden.</p>")
    if klasse:
        tipps = empfehlungen(einzel, klasse)
        if tipps:
            teile.append("<h2>Nächste Unterrichtsstunde</h2>" + tipps)
            teile.append("<p class='hinweis'>Nur Einzelcodes. Auch korrigierte Fehler zählen. "
                         "Eine Förderung wird erst nach Bestätigung zugewiesen.</p>")
        query = _klassen_query(klasse)
        teile.append(f"<div class='aktionen'><a href='/lehrkraft/foerder{query}'>Förderzuweisungen "
                     f"({len(foerder_liste(db, klasse))})</a>"
                     f"<a href='/lehrkraft/hervorheben{query}'>Hervorgehobene Stunden "
                     f"({len(hervorgehoben(db, klasse, heute))})</a>"
                     f"<a href='/lehrkraft/diagnose{query}'>Selbstdiagnose ansehen</a></div>")
    else:
        teile.append("<p class='hinweis'>Wähle eine Klasse für Empfehlungen zur nächsten Stunde.</p>")
    return ''.join(teile) + '</section>'


def overview(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or None
    db: sqlite3.Connection = app.state.db
    zeitraum = cockpit_zeitraum()
    heute = datetime.fromtimestamp(zeitraum[1], SCHULZEIT)
    reader = _catalog(app)
    rows = code_rows(db, reader, klasse=klasse, zeitraum=zeitraum)
    query = _klassen_query(klasse)
    einzel = sum(1 for r in rows if r.get("kind") != "klasse")
    klassen = sum(1 for r in rows if r.get("kind") == "klasse")
    aktiv = sum(1 for r in rows if r["stats"]["n"])
    filter_links = ["<a href='/lehrkraft/'%s>Alle</a>" % ("" if klasse else " aria-current='true'")]
    for name in _klassen(app):
        current = " aria-current='true'" if name == klasse else ""
        filter_links.append(f"<a href='/lehrkraft/?klasse={html.escape(name)}'{current}>"
                            f"{html.escape(klassen_name(name))}</a>")
    zahlen = (f"<p class='zahlen'><b>{len(rows)}</b> Codes<span class='t'>·</span>"
              f"<b>{einzel}</b> einzeln<span class='t'>·</span>"
              f"<b>{klassen}</b> als Klasse<span class='t'>·</span>"
              f"<b>{aktiv}</b> mit Aktivität</p>")
    parts = ["<h1>Übersicht</h1>", f"<div class='filter'>{''.join(filter_links)}</div>",
             unterrichts_cockpit(db, rows, klasse, heute.date().isoformat()),
             "<h2>Gesamter Zeitraum</h2>", zahlen,
             f"<a href='/lehrkraft/codes{query}'>Codes erzeugen</a>"]
    hot = fehler_hotspots(db, klasse)
    if hot:
        if klasse:
            # Hotspot → Förderung: ein Klick führt zum Zuweisen einer Übung für genau diesen Fehler.
            chips = "".join(f"<a class='t' href='/lehrkraft/foerder?klasse={html.escape(klasse)}&amp;typ={_e(typ)}'>"
                            f"{_e(typ)} <b>({n})</b></a>" for typ, n in hot)
            hinweis = "Fehlertyp auswählen, um eine Förderung vorzubereiten."
        else:
            chips = "".join(f"<span class='t'>{_e(typ)} <b>({n})</b></span>" for typ, n in hot)
            hinweis = "Klasse wählen, um zu einem Fehlertyp eine Förderung zuzuweisen."
        parts.append("<details class='kompakt'><summary>Häufigste Fehlertypen</summary>"
                     f"<p class='zahlen'>{chips}</p>"
                     f"<p class='hinweis'>{hinweis}</p></details>")
    ns = nutzungs_stats(db, klasse)
    if ns["logins"] or ns["aufgaben"]:
        prozent = round(100 * ns["ok0"] / ns["aufgaben"]) if ns["aufgaben"] else 0
        parts.append("<details class='kompakt'><summary>Nutzung und Aktivität</summary>"
                     f"<p class='zahlen'><b>{ns['logins']}</b> Logins<span class='t'>·</span>"
                     f"<b>{ns['logins_7d']}</b> in 7 Tagen<span class='t'>·</span>"
                     f"<b>{ns['aktive_7d']}</b> von <b>{ns['codes']}</b> Codes aktiv (7 Tage)"
                     f"<span class='t'>·</span><b>{ns['aufgaben']}</b> Aufgaben<span class='t'>·</span>"
                     f"<b>{prozent} %</b> ohne Hilfe richtig</p>")
        max_l = max((t["logins"] for t in ns["pro_tag"]), default=0)
        max_a = max((t["aufgaben"] for t in ns["pro_tag"]), default=0)
        if max_l or max_a:
            reihen = "".join(
                f"<tr><td>{datetime.strptime(t['datum'], '%Y-%m-%d').strftime('%d.%m.')}</td>"
                f"<td>{_balken(t['logins'], max_l)} {t['logins']}</td>"
                f"<td>{_balken(t['aufgaben'], max_a)} {t['aufgaben']}</td></tr>"
                for t in ns["pro_tag"])
            parts.append("<details class='kompakt'><summary>Aktivität der letzten 14 Tage</summary>"
                         "<div class='tablewrap'><table>"
                         "<tr><th>Tag</th><th>Logins</th><th>Aufgaben</th></tr>" + reihen + "</table></div></details>")
        parts.append("</details>")
    if not totp.stored_secret(db):
        parts.insert(1, "<p class='fehler'>Zwei-Faktor-Anmeldung ist noch nicht eingerichtet. "
                        f"<a href='/lehrkraft/2fa/einrichten{query}'>Jetzt einrichten</a></p>")
    if not rows:
        parts.append("<div class='leer'><p>Noch keine Codes. Lege Einzelcodes für die Kinder "
                     "oder einen gemeinsamen Klassencode an.</p>"
                     f"<p><a href='/lehrkraft/codes{query}'>Codes erzeugen</a></p></div>")
        return HTMLResponse(_page("Übersicht", "".join(parts), "/lehrkraft/", klasse))
    parts.append("<details class='kompakt'><summary>Codes und Lernstände</summary>"
                 "<p class='hinweis'>Code-Kürzel auswählen, um den Code und seine Auswertung zu sehen.</p>"
                 "<div class='tablewrap'><table><tr><th>Code</th><th>Gruppe</th>"
                 "<th>Aufgaben</th><th>ohne Hilfe</th><th>falsch</th><th>Wiederh.</th>"
                 "<th>zuletzt aktiv</th><th>Logins</th><th>Ablauf</th></tr>")
    for r in rows:
        s = r["stats"]
        last = lokalzeit(s["last_ts"], "%d.%m.%Y %H:%M") if s["last_ts"] else "—"
        state = " (gesperrt)" if r["revoked"] else ""
        parts.append(
            f"<tr><td><a href='/lehrkraft/code/{r['id']}'>{html.escape(r['label'])}</a>{state} "
            f"{_typ(r.get('kind'))}</td>"
            f"<td>{html.escape(r['lerngruppe'])}</td>"
            f"<td>{s['n']}</td><td>{s['ok0']}</td><td>{s['wrong']}</td><td>{s['rep']}</td>"
            f"<td>{last}</td><td>{s['logins']}</td><td>{html.escape(r['expires'])}</td></tr>")
    parts.append("</table></div></details>")
    # Klassenübersicht je Übungsset (Nummer) mit den häufigsten Fehlertypen und Häkchen
    so = set_overview(db, reader, klasse)
    if so:
        from .lernstatistik import analyse_html, material_export, matrix_html
        analyse = material_export(db, reader, klasse)
        spalten = {(code['klasse'], einsatz): f"{code['klasse']} · {gruppe['datum']} · {gruppe['titel']}"
                   for code in rows if not code['revoked'] for einsatz, gruppe in code['stats']['per_einsatz'].items()}
        matrix = [(code['label'], [code['stats']['per_einsatz'].get(einsatz) if name == code['klasse'] else None
                                  for name, einsatz in spalten]) for code in rows
                  if not code['revoked'] and code['kind'] != 'klasse']
        parts.append(matrix_html(list(spalten.values()), matrix))
        parts.append("<details><summary>Materialqualität nach App-Version</summary>"
                     "<p>Feedback betrifft das zugehörige Blatt, nicht eine bestimmte App-Version. Median je Aufgabe.</p>"
                     + analyse_html(analyse['versionen']) + "</details>")
        parts.append("<details class='kompakt'><summary>Übungen je Nummer</summary>"
                     "<div class='tablewrap'><table><tr><th>Set</th><th>Stunde</th><th>Codes</th><th>Aufgaben</th>"
                     "<th>ohne Hilfe</th><th>falsch</th><th>häufigste Fehlertypen</th><th>erledigt</th></tr>")
        for o in so:
            fehler = ", ".join(f"{k} ({v})" for k, v in o["fehler"]) or "—"
            beschriftung = " · ".join(filter(None, ("" if klasse else klassen_name(o["klasse"]), o["datum"], o["stundentitel"])))
            parts.append(f"<tr><td>{html.escape(o['titel'])}</td><td>{_e(beschriftung or '—')}</td>"
                         f"<td>{o['codes']}</td><td>{o['n']}</td><td>{o['ok0']}</td><td>{o['wrong']}</td>"
                         f"<td>{_e(fehler)}</td><td>{o['erledigt']}</td></tr>")
        parts.append("</table></div></details>")
    return HTMLResponse(_page("Übersicht", "".join(parts), "/lehrkraft/", klasse))


def vorschau(request: Request, app) -> HTMLResponse:
    """Klassenvorschau: Einstiegsseite (?klasse=…) im iframe — so sehen es die Kinder."""
    denied = _require(request, app)
    if denied:
        return denied
    klassen = _klassen(app)
    gewaehlt = request.query_params.get("klasse") or (klassen[0] if klassen else "")
    parts = ["<h1>Vorschau</h1>",
             "<p class='lead'>So sieht die Klasse den Zeitstrahl: Stunden, bereinigte Arbeitsblätter, "
             "Fördermaterial und Übungssets. Oben im Rahmen kann ein Code eingegeben werden — "
             "mit Klassencode gilt er für die ganze Lerngruppe.</p>"]
    if gewaehlt not in klassen:
        name = _e(klassen_name(gewaehlt)) + ': ' if gewaehlt else ''
        parts.append(f"<div class='leer'><p>{name}Noch nichts veröffentlicht. Die Vorschau zeigt den "
                     "Zeitstrahl aus dem Webroot; sobald ein Publish für eine Klasse gelaufen ist, "
                     "erscheint sie hier.</p></div>")
        return HTMLResponse(_page("Vorschau", "".join(parts), "/lehrkraft/vorschau", gewaehlt))
    filter_links = "".join(
        f"<a href='/lehrkraft/vorschau?klasse={html.escape(name)}'"
        f"{' aria-current=\'true\'' if name == gewaehlt else ''}>{html.escape(klassen_name(name))}</a>"
        for name in klassen)
    parts.append(f"<div class='filter'>{filter_links}</div>")
    if gewaehlt:
        parts.append(f"<iframe class='preview' title='Vorschau {html.escape(gewaehlt)}' "
                     f"src='/index.html?klasse={html.escape(gewaehlt)}&amp;vorschau=1' loading='lazy'></iframe>"
                     "<p class='muted'>Die Vorschau zeigt den aktuellen Stand aus dem Webroot.</p>")
    return HTMLResponse(_page("Vorschau", "".join(parts), "/lehrkraft/vorschau", gewaehlt))


def export(request: Request, app, fmt: str):
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or None
    db: sqlite3.Connection = app.state.db
    rows = code_rows(db, _catalog(app), klasse=klasse)
    if fmt == "json":
        return JSONResponse({"klasse": klasse, "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"), "codes": rows})
    def cell(v):
        # CSV-Formelinjection: mit = + - @ beginnende Texte entschärfen.
        s = str(v)
        return "'" + s if s[:1] in "=+-@" else s

    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Code", "Typ", "Klasse", "Gruppe", "Aufgaben", "ohne Hilfe richtig", "mit Hilfe richtig", "falsch",
                "Wiederholungen", "davon ohne Hilfe", "Zeit ms", "vor due", "nach due", "ohne due-Bezug",
                "erstes Event", "letztes Event", "Logins", "Ablauf"])
    for r in rows:
        s = r["stats"]
        w.writerow([cell(r["label"]), "Klassencode" if r.get("kind") == "klasse" else "Einzelcode",
                    cell(r["klasse"]), cell(r["lerngruppe"]), s["n"], s["ok0"], s["okHint"], s["wrong"],
                    s["rep"], s["rep_ok0"], s["ms"], s["in_time"], s["late"], s["no_due"],
                    s["first_ts"], s["last_ts"], s["logins"], cell(r["expires"])])
    from fastapi.responses import Response
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=online-material.csv"})


def api_uebersicht(request: Request, app) -> JSONResponse:
    """GET /lehrkraft/api/uebersicht — JSON-Übersicht je Code (Session ODER Maschinen-Token).

    Für Agenten/CI: stabile JSON-Struktur statt HTML — dieselben Daten wie export.json.
    """
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or None
    rows = code_rows(app.state.db, _catalog(app), klasse=klasse)
    return JSONResponse({"klasse": klasse,
                         "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         "codes": rows})


def api_statistik(request: Request, app, fuer_classroom=False) -> JSONResponse:
    """GET /lehrkraft/api/statistik — aggregierte, anonymisierte Nutzungsstatistik (Session ODER
    Maschinen-Token). Nur Zähler je Set/Fehlertyp/Klasse, keine pro-Code-Daten (die bleiben in
    /lehrkraft/api/uebersicht). Grundlage für den externen Aggregator, siehe
    docs/statistik-instanzen-plan.md."""
    if not fuer_classroom:
        denied = _require(request, app)
        if denied:
            return denied
    # Version/Commit stellt die einbindende Anwendung bereit (FastAPI(version=…), app.state.commit).
    db, reader = app.state.db, _catalog(app)
    from .lernstatistik import classroom_export, material_export
    if fuer_classroom or app.state.product == 'classroom':
        if not _token_ok(request, app.state.settings):
            return JSONResponse({'detail': 'nicht angemeldet'}, status_code=401)
        statistik = classroom_export(db)
    else:
        statistik = {'klassen': _klassen(app), 'nutzung': nutzungs_stats(db),
                     'pro_set': set_overview(db, reader), 'hotspots': fehler_hotspots(db),
                     **material_export(db, reader)}
    from .plugin_adapters.statistics import statistics_response
    return statistics_response({
        "instance": {"base_url": str(request.base_url).rstrip('/') if fuer_classroom else app.state.settings.base_url,
                     "product": 'classroom' if fuer_classroom else app.state.product,
                     "version": app.version, "commit": getattr(app.state, "commit", None)},
        "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **statistik,
    })
