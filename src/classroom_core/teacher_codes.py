from __future__ import annotations

import html
import json
import sqlite3

from fastapi import Request
from fastapi.responses import HTMLResponse

from . import codes
from .stats import done_einsaetze, done_marks, err_codes, lokalzeit, manifest_index, task_stats
from .teacher_auth import _require
from .teacher_layout import _e, _klassen_query, _page, _typ, _catalog

CODES_FORM = """
      <h1>Codes erzeugen</h1>
      <p class="lead">Einzelcodes für jedes Kind oder ein gemeinsamer Klassencode für die Lerngruppe.
      Später lässt sich jeder Code in der Übersicht per Klick wieder ansehen.</p>
      {fehler}
      <form method="post" action="/lehrkraft/codes">
        <div class="radio">
          <label><input type="radio" name="kind" value="einzeln" {einzeln_checked}>
            <span class="wahl">Einzelcodes <small>je Kind ein eigener Code, Liste zum Ausdrucken</small></span></label>
          <label><input type="radio" name="kind" value="klasse" {klasse_checked}>
            <span class="wahl">Klassencode <small>ein Code für die ganze Lerngruppe</small></span></label>
        </div>
        <div class="row">
          <label><span>Anzahl (nur Einzelcodes)</span>
            <input type="number" name="count" min="1" max="500" value="{count}"></label>
          <label><span>Klasse</span>
            <input name="klasse" value="{klasse}" placeholder="klasse-05" pattern="klasse-[0-9]{{2}}" required></label>
        </div>
        <div class="row">
          <label><span>Lerngruppe</span>
            <input name="lerngruppe" value="{lerngruppe}" maxlength="32" placeholder="5a" required></label>
          <label><span>Ablaufdatum (leer = Schuljahresende)</span>
            <input type="date" name="expires" value="{expires}"></label>
        </div>
        <p><button type="submit">Codes erzeugen</button></p>
      </form>
      <div class="noprint">
        <h2>So funktioniert es</h2>
        <p><b>Einzelcodes:</b> jede Zeile ein eigener Code. Die Liste lässt sich drucken (Strg+P);
        die Codes werden an die Kinder verteilt, die Zuordnung Kind zu Code bleibt bei dir.</p>
        <p><b>Klassencode:</b> ein Code für alle Kinder der Lerngruppe, etwa an der Tafel.
        Die Auswertung läuft dann gemeinsam auf diesen Code.</p>
        <p class="hinweis">Codes gelten bis zum Ablaufdatum; danach werden Code und zugehörige Daten gelöscht.</p>
      </div>"""


def codes_form_page(request: Request, app, fehler: str = "", werte: dict | None = None, status: int = 200):
    """GET /lehrkraft/codes — Formular (Session-pflichtig)."""
    denied = _require(request, app)
    if denied:
        return denied
    w = werte or {"klasse": request.query_params.get("klasse", "")}
    kind = str(w.get("kind") or "einzeln")
    body = CODES_FORM.format(
        fehler=f"<p class='fehler'>{html.escape(fehler)}</p>" if fehler else "",
        einzeln_checked="checked" if kind != "klasse" else "",
        klasse_checked="checked" if kind == "klasse" else "",
        count=html.escape(str(w.get("count") or 10)),
        klasse=html.escape(str(w.get("klasse") or "")),
        lerngruppe=html.escape(str(w.get("lerngruppe") or "")),
        expires=html.escape(str(w.get("expires") or "")))
    return HTMLResponse(_page("Codes erzeugen", body, "/lehrkraft/codes", w.get("klasse")), status_code=status)


async def create_codes(request: Request, app):
    """POST /lehrkraft/codes — Einzel- oder Klassencodes anlegen, Klartext einmalig anzeigen."""
    denied = _require(request, app)
    if denied:
        return denied
    from . import admin
    form = await request.form()
    werte = {k: str(form.get(k) or "") for k in ("kind", "count", "klasse", "lerngruppe", "expires")}
    kind = "klasse" if werte["kind"] == "klasse" else "einzeln"
    try:
        count = 1 if kind == "klasse" else int(werte["count"] or "1")
    except ValueError:
        count = 0
    try:
        result = admin.create_codes_for(app.state.settings, app.state.db, klasse=werte["klasse"],
                                        lerngruppe=werte["lerngruppe"], count=count,
                                        expires=werte["expires"], kind=kind)
    except ValueError as error:
        return codes_form_page(request, app, str(error), werte |
                               {"count": werte["count"] or "10", "kind": kind}, status=400)
    titel = ("Klassencode" if result["kind"] == "klasse"
             else f"{len(result['codes'])} Einzelcodes")
    rows = "".join(f"<tr><td class='code'>{html.escape(code)}</td><td>{html.escape(result['klasse'])}</td>"
                   f"<td>{html.escape(result['lerngruppe'])}</td><td>{html.escape(result['expires'])}</td></tr>"
                   for code in result["codes"])
    query = _klassen_query(result["klasse"])
    body = (f"<h1>{html.escape(titel)} — {html.escape(result['lerngruppe'])}</h1>"
            "<p class='lead'><b>Jetzt notieren oder drucken.</b> Später lässt sich jeder Code "
            "in der Übersicht per Klick wieder ansehen.</p>"
            "<div class='tablewrap'><table><tr><th>Code</th><th>Klasse</th><th>Gruppe</th><th>Ablauf</th></tr>"
            + rows + "</table></div>"
            f"<p class='noprint'><a href='/lehrkraft/codes{query}'>Weitere Codes erzeugen</a> · "
            f"<a href='/lehrkraft/{query}'>Zur Übersicht</a></p>")
    response = HTMLResponse(_page("Codes erzeugt", body, "/lehrkraft/codes", result["klasse"]))
    response.headers["Cache-Control"] = "no-store"
    return response


def code_detail(request: Request, app, code_id: int, fehler: str = "", hinweis: str = "") -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    return _code_detail(app, code_id, fehler=fehler, hinweis=hinweis)


def _code_detail(app, code_id: int, fehler: str = "", hinweis: str = "", status: int = 200) -> HTMLResponse:
    db: sqlite3.Connection = app.state.db
    row = db.execute("SELECT id, label, klasse, lerngruppe, expires, revoked, kind, lti_code_enc FROM codes"
                     " WHERE id = ?", (code_id,)).fetchone()
    if not row:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    manifest = _catalog(app).manifest_v1(row[2])
    mindex = manifest_index(manifest)
    # Stats über ALLE Events des Codes; angezeigt werden nur die letzten 500.
    all_task_rows = db.execute(
        "SELECT ts, set_id, stunde, data FROM events WHERE code_id = ? AND type = 'task'", (code_id,)).fetchall()
    stats = task_stats(all_task_rows, mindex)
    events = db.execute(
        "SELECT ts, type, set_id, stunde, data FROM events WHERE code_id = ? ORDER BY ts DESC LIMIT 500",
        (code_id,)).fetchall()
    # set-titel/pflicht für die Set-Tabelle aus dem Manifest; Häkchen aus dem UserStorage
    done = done_einsaetze(done_marks(db, code_id), mindex) if row[6] != "klasse" else {}
    sess = db.execute("SELECT ts FROM events WHERE code_id = ? AND type = 'session' ORDER BY ts",
                      (code_id,)).fetchall()
    login_txt = f"<b>{len(sess)}</b> Logins" + (f" (zuletzt {lokalzeit(sess[-1][0], '%d.%m.%Y %H:%M')})"
                                                if sess else "")
    parts = [f"<h1>Code {html.escape(row[1])}</h1>",
             f"<p class='lead'>{_typ(row[6])} · {html.escape(row[2])} · {html.escape(row[3])} · "
             f"Ablauf {html.escape(row[4])}{' · gesperrt' if row[5] else ''} · {login_txt} · "
             f"<a href='/lehrkraft/{_klassen_query(row[2])}'>Zur Übersicht</a></p>",
             _code_verwaltung(app, row, fehler, hinweis),
             "<h2>Sets</h2><div class='tablewrap'><table><tr><th>Set</th><th>Stunde</th><th>Pflicht</th><th>Aufgaben</th>"
             "<th>ohne Hilfe</th><th>falsch</th><th>Fehlertypen</th><th>Häkchen</th></tr>"]
    for einsatz, ps in sorted(stats["per_einsatz"].items(), key=lambda item: (item[1]["datum"], item[1]["titel"])):
        d = done.get(einsatz)
        haekchen = (f"erledigt, {d.get('stars')} Sterne" if d and d.get("stars") is not None
                    else "erledigt" if d else "—")
        stunde = " · ".join(filter(None, (ps["datum"], ps["stundentitel"])))
        parts.append(f"<tr><td>{html.escape(ps['titel'])}</td><td>{_e(stunde or '—')}</td><td>{'ja' if ps['pflicht'] else 'optional'}</td>"
                     f"<td>{ps['n']}</td><td>{ps['ok0']}</td><td>{ps['wrong']}</td>"
                     f"<td>{_e(', '.join(f'{k} ({v})' for k, v in sorted(ps['fehler'].items(), key=lambda x: -x[1])))}</td>"
                     f"<td>{_e(haekchen)}</td></tr>")
    parts.append("</table></div>")   # Sets-Tabelle schließen
    if row[6] != "klasse":
        parts.append(_selbstdiagnose(app, row, manifest))
    # xAPI (interaktive H5P-Inhalte): „welcher Code was bearbeitet hat“
    xrows = db.execute(
        "SELECT received, verb, object_id, success, score_scaled, completion FROM xapi_statements"
        " WHERE code_id = ? ORDER BY received DESC LIMIT 50", (code_id,)).fetchall()
    if xrows:
        parts.append(f"<details class='kompakt'><summary>Interaktive Inhalte (H5P/xAPI) — "
                     f"{len(xrows)} neueste</summary>"
                     "<div class='tablewrap'><table><tr><th>Zeit</th><th>Verb</th><th>Inhalt</th>"
                     "<th>erfolgreich</th><th>Score</th><th>abgeschlossen</th></tr>")
        for received, verb, object_id, success, score, completion in xrows:
            parts.append(f"<tr><td>{_e(received)}</td><td>{_e(verb.rsplit('/', 1)[-1])}</td>"
                         f"<td>{_e(object_id)}</td><td>{_e(success)}</td><td>{_e(score)}</td>"
                         f"<td>{_e(completion)}</td></tr>")
        parts.append("</table></div></details>")
    parts.append("<details class='kompakt'><summary>Letzte Ereignisse</summary>"
                 "<div class='tablewrap'><table><tr><th>Zeit</th><th>Typ</th>"
                 "<th>Set</th><th>Stunde</th><th>ok</th><th>Versuche</th><th>Fehler</th><th>Hilfe</th><th>ms</th><th>rep</th></tr>")
    for ts, typ, set_id, stunde, data_json in events:
        try:
            d = json.loads(data_json)
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        try:
            when = lokalzeit(ts, "%d.%m.%Y %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            when = str(ts)
        parts.append(f"<tr><td>{when}</td><td>{_e(typ)}</td><td>{_e(set_id)}</td>"
                     f"<td>{_e(stunde)}</td><td>{_e(d.get('ok'))}</td><td>{_e(d.get('tries', ''))}</td>"
                     f"<td>{_e(', '.join(err_codes(d)))}</td><td>{_e(d.get('hint', 0))}</td>"
                     f"<td>{_e(d.get('ms', ''))}</td><td>{_e(d.get('rep', ''))}</td></tr>")
    parts.append("</table></div></details>")
    response = HTMLResponse(_page(f"Code {row[1]}", "".join(parts), klasse=row[2]), status_code=status)
    response.headers["Cache-Control"] = "no-store"
    return response


URTEIL_TEXT = {"ueberschaetzt": "überschätzt", "unterschaetzt": "sicherer als gedacht", "passt": "passt"}


def _wert_text(wert: str) -> str:
    return "Übe ich noch" if wert == "ueben" else "Kann ich" if wert == "ok" else "—"


def _selbstdiagnose(app, row, manifest) -> str:
    """Selbsteinschätzung des Schülercodes je Bogen neben dem Ergebnis der Übungen zu jeder Nummer."""
    from . import diagnose as sd
    boegen = sd.fuer_code(app.state.db, row[2], manifest, row[0])
    out = []
    for b in boegen:
        zeilen = "".join(
            f"<tr><td>{_e(z['nr'])}</td><td>{_e(z['text'])}</td>"
            f"<td>{_wert_text(z['erst']) + ' → ' if z['erst'] and z['erst'] != z['wert'] else ''}{_wert_text(z['wert'])}</td>"
            f"<td>{z['ok0']} von {z['n']}</td><td>{URTEIL_TEXT.get(z['urteil'], '—')}</td></tr>"
            for z in b["zeilen"] if z["wert"] or z["n"])
        out.append(f"<h2>Selbsteinschätzung: {_e(b['bogen']['titel'])}</h2>"
                   "<div class='tablewrap'><table><tr><th>Nr.</th><th>Ich kann …</th><th>Einschätzung</th>"
                   f"<th>Test bzw. Übungen ohne Hilfe</th><th>Abgleich</th></tr>{zeilen}</table></div>")
    return "".join(out)


def _code_verwaltung(app, row, fehler: str, hinweis: str) -> str:
    """Code per Klick ansehen, Ablaufdatum ändern, Code entfernen (sperren + Daten löschen)."""
    klartext = ""
    if row[7]:
        try:
            klartext = codes.open_code(row[7], app.state.settings.seal_key)
        except Exception:
            klartext = ""
    if klartext:
        ansehen = ("<p class='code grosscode'>" + html.escape(klartext[:4] + "-****") + "</p>"
                   "<details class='codezeigen'><summary>Code anzeigen</summary>"
                   f"<p class='code grosscode'>{html.escape(klartext)}</p></details>")
    else:
        ansehen = ("<p class='muted'>Der Klartext dieses Codes ist nicht gespeichert (er wurde vor dieser "
                   "Funktion erzeugt). Er lässt sich nicht wiederherstellen; bei Bedarf einen neuen Code anlegen.</p>")
    meldung = (f"<p class='fehler'>{html.escape(fehler)}</p>" if fehler else
               f"<p class='hinweis'>{html.escape(hinweis)}</p>" if hinweis else "")
    if row[5]:
        entfernen = ("<p class='muted'>Dieser Code ist gesperrt und kann nicht mehr verwendet werden; "
                     "seine Daten wurden entfernt.</p>")
    else:
        entfernen = (f"<form method='post' action='/lehrkraft/code/{row[0]}/entfernen'>"
                     "<p><button type='submit' class='gefahr'>Code entfernen…</button></p></form>"
                     "<p class='hinweis'>Sperrt den Code sofort und löscht alle zugehörigen Daten "
                     "(Ereignisse, xAPI, Häkchen). Danach ist ein Export nicht mehr möglich.</p>")
    return (meldung + ansehen +
            "<details class='kompakt'><summary>Code verwalten</summary>"
            + ("" if row[5] else
               f"<form method='post' action='/lehrkraft/code/{row[0]}/ablauf'>"
               "<div class='row'><label><span>Ablaufdatum</span>"
               f"<input type='date' name='expires' value='{html.escape(row[4])}' required></label></div>"
               "<p><button type='submit'>Ablaufdatum speichern</button></p></form>"
               "<p class='muted'>Nach dem Ablaufdatum werden Code und zugehörige Daten gelöscht.</p>")
            + entfernen + "</details>")


async def code_ablauf(request: Request, app, code_id: int):
    """POST /lehrkraft/code/{id}/ablauf — Ablaufdatum ändern."""
    denied = _require(request, app)
    if denied:
        return denied
    from . import admin
    form = await request.form()
    try:
        neu = admin.set_expiry(app.state.db, code_id, str(form.get("expires") or ""))
    except LookupError:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    except ValueError as error:
        return _code_detail(app, code_id, fehler=str(error), status=400)
    return _code_detail(app, code_id, hinweis=f"Ablaufdatum gespeichert: {neu}.")


def _entfernen_confirm(app, code_id: int) -> HTMLResponse:
    """Bestätigungsseite vor dem Entfernen (reines Formular, kein JS wegen CSP)."""
    db: sqlite3.Connection = app.state.db
    row = db.execute("SELECT id, label, klasse, lerngruppe, revoked FROM codes WHERE id = ?",
                     (code_id,)).fetchone()
    if not row:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    if row[4]:
        body = (f"<h1>Code {html.escape(row[1])} ist bereits gesperrt</h1>"
                "<p class='lead'>Er kann nicht mehr verwendet werden; seine Daten wurden bereits entfernt.</p>"
                f"<p><a href='/lehrkraft/code/{row[0]}'>Zurück zum Code</a> · "
                f"<a href='/lehrkraft/{_klassen_query(row[2])}'>Zur Übersicht</a></p>")
    else:
        body = (f"<h1>Code {html.escape(row[1])} entfernen?</h1>"
                f"<p class='lead'>{html.escape(row[2])} · {html.escape(row[3])}</p>"
                "<p>Der Code wird sofort <b>gesperrt</b> und kann nicht mehr eingegeben werden. Alle "
                "gespeicherten Daten des Codes — Ereignisse, xAPI, Häkchen — werden <b>sofort gelöscht</b>; "
                "ein späterer Export ist nicht mehr möglich.</p>"
                f"<form method='post' action='/lehrkraft/code/{row[0]}/entfernen'>"
                "<input type='hidden' name='bestaetigt' value='1'>"
                "<p><button type='submit' class='gefahr'>Ja, Code entfernen und Daten löschen</button></p></form>"
                f"<p class='hinweis'><a href='/lehrkraft/code/{row[0]}'>Abbrechen</a></p>")
    response = HTMLResponse(_page("Code entfernen", body, klasse=row[2]))
    response.headers["Cache-Control"] = "no-store"
    return response


async def code_entfernen(request: Request, app, code_id: int):
    """POST /lehrkraft/code/{id}/entfernen — ohne bestaetigt=1 erst die Bestätigungsseite,
    dann Code sperren und seine Daten sofort löschen (wie POST /api/admin/codes/revoke)."""
    denied = _require(request, app)
    if denied:
        return denied
    from . import admin
    form = await request.form()
    if str(form.get("bestaetigt") or "") != "1":
        return _entfernen_confirm(app, code_id)
    try:
        admin.revoke_code_by_id(app.state.db, code_id)
    except LookupError:
        return HTMLResponse(_page("Code", "<p>Unbekannter Code.</p>"), status_code=404)
    return _code_detail(app, code_id, hinweis="Code entfernt: gesperrt, alle Daten wurden gelöscht.")
