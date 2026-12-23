"""Lehrkraftbereich: Förderung zuweisen (Hotspot → Förderung) und Lösungsfreigabe je Klasse.

Seiten (Session; GET-JSON zusätzlich mit Maschinen-Token, siehe teacher_auth.TOKEN_PFADE):
  GET  /lehrkraft/foerder?klasse=…&typ=…   Zuweisen zu einem Fehlertyp + Liste der Zuweisungen
  POST /lehrkraft/foerder                   Zuweisung anlegen
  POST /lehrkraft/foerder/{id}/entfernen    Zuweisung löschen
  GET  /lehrkraft/loesungen?klasse=…        Freigabe je Klasse und Lösungsblatt
  POST /lehrkraft/loesungen                 Freigabe speichern
  GET  /lehrkraft/hervorheben?klasse=…      Stunden oben auf der Einstiegsseite hervorheben
  POST /lehrkraft/hervorheben               Hervorhebung speichern
  GET  /lehrkraft/api/klasse?klasse=…       JSON für die Lehrkraft-Vorschau der Einstiegsseite
  GET  /lehrkraft/diagnose?klasse=…&bogen=… Selbstdiagnose: Einschätzung je Nummer, Abgleich mit den Übungen
  GET  /lehrkraft/api/diagnose?klasse=…     dasselbe als JSON
  GET  /lehrkraft/feedback?klasse=…        Feedback der Kinder zu Materialien (Bewertung + Kommentare)
  GET  /lehrkraft/api/feedback?klasse=…      dasselbe als JSON
Reines HTML, kein JS/Inline-Style (CSP default-src 'self').
"""

from __future__ import annotations

import hashlib
import html
import sqlite3
from datetime import date, datetime
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import diagnose as sd
from . import feedback as fb
from . import klasse as kl
from .stats import SCHULZEIT, cockpit_zeitraum, code_rows, set_overview
from .stats import fehler_hotspots, lokalzeit, parse_due
from .teacher_auth import _require
from .teacher_layout import (_balken, _datum, _due_text, _e, _filter, _klasse_wahl, _klassen, _leer, _page, _catalog)
from .teacher_reports import api_diagnose, api_feedback, diagnose_page, feedback_page


# ---------------------------------------------------------------- Förderung

def _item_text(it: dict) -> str:
    art = "Übung" if it["art"] == "uebung" else "Arbeitsblatt"
    return f"{it['titel']} — {art}, {_datum(it['datum'])} {it['stunde']}"


MIN_SET_N = 3      # erst ab so vielen Aufgaben je Set eine Erfolgsquote (wie Webroot/aggregate.py)


def _schwierige_sets(db, webroot, klasse: str) -> list[tuple[float, dict]]:
    """Sets mit mindestens MIN_SET_N Aufgaben, aufsteigend nach Erfolgsquote (ok0+okHint)/n —
    die schwierigste Übung zuerst. Gleiche Zählweise wie set_overview/stats."""
    out = []
    for o in set_overview(db, webroot, klasse):
        if o["n"] >= MIN_SET_N:
            out.append(((o["ok0"] + o["okHint"]) / o["n"], o))
    out.sort(key=lambda t: (t[0], -t[1]["wrong"]))
    return out


def _schwierige_html(db, reader, klasse: str, typ: str) -> str:
    """Abschnitt „Schwierige Übungen dieser Klasse“: Top-Sets nach Erfolgsquote, dazu der
    häufigste Fehlertyp je Set als Link auf die Zuweisung (Messen → Fördern)."""
    schwere = _schwierige_sets(db, reader, klasse)
    if not schwere:
        return ""
    zeilen = []
    for q, o in schwere[:6]:
        if o["fehler"]:
            t, n = o["fehler"][0]
            cur = " aria-current='true'" if t == typ else ""
            chip = (f"<a class='t' href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(t)}'"
                    f"{cur}>{_e(t)} <b>({n})</b></a>")
        else:
            chip = "—"
        zeilen.append(f"<tr><td>{_e(o['titel'])}</td><td>{_datum(o['datum'])} {_e(o['stundentitel'])}</td>"
                      f"<td>{o['n']}</td><td>{round(100 * q)} %</td><td>{o['wrong']}</td><td>{chip}</td></tr>")
    return ("<h2>Schwierige Übungen dieser Klasse</h2>"
            f"<p class='muted'>Sets mit mindestens {MIN_SET_N} Aufgaben, nach Erfolgsquote sortiert. "
            "Klick auf den Fehlertyp öffnet die Zuweisung dafür.</p>"
            "<div class='tablewrap'><table><tr><th>Set</th><th>Stunde</th><th>Aufgaben</th>"
            "<th>richtig</th><th>falsch</th><th>häufigster Fehlertyp</th></tr>" + "".join(zeilen) + "</table></div>")


def foerder_page(request: Request, app, fehler: str = "", status: int = 200,
                 klasse: str | None = None, typ: str | None = None) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = klasse or _klasse_wahl(app, request)
    if klasse not in _klassen(app):
        return _leer(app, "Förderung", "/lehrkraft/foerder", klasse)
    typ = (request.query_params.get("typ") or "") if typ is None else typ
    typ = typ if kl.ist_gueltiger_typ(typ) else ""
    reader = _catalog(app)
    manifest = reader.manifest_v1(klasse)
    auswahl = kl.manifest_auswahl(manifest)
    parts = ["<h1>Förderung</h1>",
             "<p class='lead'>Fehlertyp oder Nummer der Selbstdiagnose wählen, Übung zuordnen — die Kinder sehen "
             "sie im Zeitstrahl als „Extra zum Wiederholen“.</p>",
             _filter(app, "/lehrkraft/foerder", klasse)]
    if request.query_params.get("ok") == "1":
        parts.append("<p class='hinweis'>Gespeichert.</p>")
    if fehler:
        parts.append(f"<p class='fehler'>{html.escape(fehler)}</p>")

    bogen, top = sd.haeufig_ueben(db, klasse, manifest)
    if top:
        parts.append(f"<h2>Selbstdiagnose: häufig „Übe ich noch“</h2><p class='zahlen'>" + "".join(
            f"<a class='t' href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(t)}'"
            f"{' aria-current=\'true\'' if t == typ else ''}>Nr. {_e(nr)} <b>({n})</b></a>" for nr, n, t in top) +
            f"</p><p class='hinweis'>Bogen „{_e(bogen['titel'])}“ vom {_datum(bogen['datum'])} · "
            f"<a href='/lehrkraft/diagnose?klasse={quote(klasse)}'>Auswertung</a></p>")

    hot = fehler_hotspots(db, klasse)
    if hot:
        parts.append("<h2>Häufigste Fehlertypen</h2><p class='zahlen'>" + "".join(
            f"<a class='t' href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(t)}'"
            f"{' aria-current=\'true\'' if t == typ else ''}>{_e(t)} <b>({n})</b></a>" for t, n in hot) + "</p>")
    elif not typ:
        parts.append("<p class='muted'>In dieser Klasse wurden noch keine Fehlertypen gemeldet.</p>")

    parts.append(_schwierige_html(db, reader, klasse, typ))

    fb_a = fb.auswertung(db, klasse, manifest)
    fb_top = [m for m in fb_a["materialien"]
              if m["nicht_hilfreich"] > 0 and not m["uebung"] and fb.ist_fb_typ(fb.fb_typ(m["stunde"], m["material"]))][:6]
    if fb_top:
        parts.append("<h2>Material mit „nicht hilfreich“-Feedback</h2><p class='zahlen'>" + "".join(
            f"<a class='t' href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(fb.fb_typ(m['stunde'], m['material']))}'"
            f"{' aria-current=\'true\'' if fb.ist_fb_typ(typ) and fb.fb_teile(typ) == (m['stunde'], m['material']) else ''}>"
            f"{_e(m['titel'])} <b>({m['nicht_hilfreich']})</b></a>" for m in fb_top) +
            f"</p><p class='hinweis'>Auswertung: <a href='/lehrkraft/feedback?klasse={quote(klasse)}'>Feedback</a></p>")

    if request.query_params.get("cockpit") == "1" and typ:
        parts.append(_zuweisen_form(db, klasse, typ, auswahl, _cockpit_gruppe(app, reader, klasse, typ)))
    elif sd.ist_sd_typ(typ):
        parts.append(_zuweisen_form_sd(db, klasse, typ, auswahl, manifest))
    elif fb.ist_fb_typ(typ):
        parts.append(_zuweisen_form_fb(db, klasse, typ, auswahl, manifest))
    elif typ:
        parts.append(_zuweisen_form(db, klasse, typ, auswahl))

    liste = kl.foerder_liste(db, klasse)
    parts.append("<h2>Zugewiesen</h2>")
    if not liste:
        parts.append("<p class='muted'>Noch keine Förderung zugewiesen.</p>")
    else:
        termine = {s["key"]: s["datum"] for s in auswahl["stunden"]}
        parts.append("<div class='tablewrap'><table><tr><th>Stunde</th><th>Titel für die Kinder</th>"
                     "<th>Art</th><th>Fehlertyp</th><th>sichtbar für</th><th></th></tr>")
        for f in liste:
            art = "Übung" if f["url"] else "Arbeitsblatt"
            typ_name = sd.sd_text(f["fehlertyp"] or "") or fb.fb_text(f["fehlertyp"] or "") or f["fehlertyp"] or "—"
            if f["ziel"] == "cockpit":
                fuer = "Bestätigte Einzelcodes aus dem Cockpit"
            elif f["ziel"] != "betroffene" or not f["fehlertyp"]:
                fuer = "alle"
            elif sd.ist_sd_typ(f["fehlertyp"]):
                fuer = "Codes mit „Übe ich noch“"
            elif fb.ist_fb_typ(f["fehlertyp"]):
                fuer = "Codes mit „nicht hilfreich“-Feedback"
            else:
                fuer = "Codes mit diesem Fehler"
            parts.append(
                f"<tr><td>{_e(_datum(termine.get(f['stunde'], f['stunde'])))}</td><td>{_e(f['titel'])}</td><td>{art}</td>"
                f"<td>{_e(typ_name)}</td><td>{fuer}</td>"
                f"<td><form method='post' action='/lehrkraft/foerder/{f['id']}/entfernen'>"
                f"<input type='hidden' name='klasse' value='{html.escape(klasse)}'>"
                "<button type='submit' class='gefahr klein'>Entfernen</button></form></td></tr>")
        parts.append("</table></div>")
    parts.append("<details class='kompakt'><summary>Hinweis zu Klassencodes</summary>"
                 "<p class='muted'>Klassencodes sehen keine Cockpit-Zuweisungen, aber alle anderen Förderungen. "
                 "Bei Klassencodes teilen sich alle Kinder einen "
                 "Code, der Server kann nicht unterscheiden, wer den Fehler gemacht hat.</p></details>")
    resp = HTMLResponse(_page("Förderung", "".join(parts), "/lehrkraft/foerder", klasse), status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _cockpit_gruppe(app, reader, klasse, typ):
    zeitraum = cockpit_zeitraum()
    heute = datetime.fromtimestamp(zeitraum[1], SCHULZEIT).date().isoformat()
    rows = code_rows(app.state.db, reader, klasse, zeitraum=zeitraum)
    empfaenger, je_set = [], {}
    for row in rows:
        if row["kind"] != "einzeln" or row["revoked"] or row["expires"] < heute:
            continue
        betroffen = False
        for kennung, stats in row["aktuell"]["per_set"].items():
            anzahl = stats["fehler"].get(typ, 0)
            if anzahl:
                betroffen = True
                je_set[kennung] = je_set.get(kennung, 0) + anzahl
        if betroffen:
            empfaenger.append(row["id"])
    stand = repr((klasse, typ, heute, sorted(empfaenger))).encode()
    return empfaenger, je_set, hashlib.sha256(stand).hexdigest()


def _zuweisen_form(db, klasse: str, typ: str, auswahl: dict, gruppe=None) -> str:
    items = auswahl["items"]
    je_set = gruppe[1] if gruppe else kl.fehler_je_set(db, klasse, typ)
    if gruppe and not gruppe[0]:
        return "<p id='zuweisen'>Keine passenden Einzelcodes in den letzten sieben Tagen.</p>"
    titel = {it["set"]: it["titel"] for it in items.values() if it["art"] == "uebung"}
    wo = ", ".join(f"{_e(titel.get(s, s or 'ohne Set'))} ({n})"
                   for s, n in sorted(je_set.items(), key=lambda x: -x[1])[:6]) or "—"
    vorschlag = kl.vorschlaege(auswahl, je_set)
    if not items:
        return (f"<h2>Förderung zu {_e(typ)}</h2><p class='muted'>Im Manifest dieser Klasse gibt es keine "
                "Übungen oder Arbeitsblätter, die sich zuweisen lassen.</p>")
    return (f"<h2 id='zuweisen'>Förderung zu {_e(typ)}</h2>"
            f"<p class='muted'>Vorgekommen in: {wo}</p>"
            + _formular(klasse, typ, items, vorschlag, auswahl, "leichteste Stufe derselben Nummer",
                        "Nur für Codes mit diesem Fehler", "Einzelcodes, bei denen der Fehlertyp mindestens einmal vorkam",
                        gruppe=gruppe))


def _zuweisen_form_sd(db, klasse: str, typ: str, auswahl: dict, manifest: dict | None) -> str:
    """Förderung zu einer Nummer des Selbstdiagnosebogens: Vorschlag = leichteste Übung dieser Nummer je Blatt."""
    bogen, nr = sd.foerder_bogen(manifest, typ)
    if not bogen:
        return f"<h2>{_e(sd.sd_text(typ))}</h2><p class='muted'>Diesen Bogen gibt es im Manifest nicht mehr.</p>"
    zeile = next((z for z in sd.auswertung(db, klasse, manifest, bogen)["zeilen"] if z["nr"] == nr), None)
    items = auswahl["items"]
    passend = sorted(((k, it) for k, it in items.items() if it["art"] == "uebung" and it["stunden_id"] == bogen["stunden_id"]
                      and it["nr"] == nr), key=lambda kv: (kv[1]["gruppe"], kv[1]["stufe"] or 1, kv[0]))
    vorschlag, gruppen_gesehen = [], set()
    for k, it in passend:                          # je Blatt die leichteste Stufe
        if it["gruppe"] not in gruppen_gesehen:
            gruppen_gesehen.add(it["gruppe"])
            vorschlag.append(k)
    text = next((it["text"] for it in bogen["items"] if it["nr"] == nr), "")
    kopf = (f"<h2>Förderung zu Nr. {_e(nr)} des Selbstdiagnosebogens</h2>"
            f"<p class='lead'>„Ich kann {_e(text)}“</p>"
            + (f"<p class='zahlen'><b>{zeile['ueben']}</b> × „Übe ich noch“<span class='t'>·</span>"
               f"<b>{zeile['ok']}</b> × „Kann ich“</p>" if zeile else ""))
    return kopf + _formular(klasse, typ, items, vorschlag, auswahl, "leichteste Stufe dieser Nummer",
                            f"Nur für Codes mit „Übe ich noch“ bei Nr. {nr}",
                            "Einzelcodes, die bei dieser Nummer „Übe ich noch“ angekreuzt haben",
                            standard=bogen["veroeffentlichte_id"] or bogen["datum"])


def _zuweisen_form_fb(db, klasse: str, typ: str, auswahl: dict, manifest: dict | None) -> str:
    """Förderung zu einem Material mit „nicht hilfreich“-Feedback (FB_<stunde>|<material>):
    Vorschlag = leichteste Übung derselben Stunde je Blatt/Nummer."""
    stunde, material = fb.fb_teile(typ)
    a = fb.auswertung(db, klasse, manifest)
    gruppe = next((m for m in a["materialien"] if (m["stunde"], m["material"]) == (stunde, material)), None)
    titel = gruppe["titel"] if gruppe else material
    n = gruppe["nicht_hilfreich"] if gruppe else 0
    items = auswahl["items"]
    if not items:
        return (f"<h2>Förderung zu {_e(titel)}</h2><p class='muted'>Im Manifest dieser Klasse gibt es keine "
                "Übungen oder Arbeitsblätter, die sich zuweisen lassen.</p>")
    selbe = [(k, it) for k, it in items.items() if it["art"] == "uebung" and it.get("stunden_id") == stunde]
    vorschlag, gesehen = [], set()
    for k, it in sorted(selbe, key=lambda kv: (kv[1].get("gruppe") or "", kv[1].get("nr") or "", kv[1].get("stufe") or 1, kv[0])):
        key = (it.get("gruppe") or "", it.get("nr") or "")
        if key not in gesehen:
            gesehen.add(key)
            vorschlag.append(k)
    kopf = (f"<h2>Förderung zu „{_e(titel)}“</h2>"
            f"<p class='lead'>Material mit <b>{n}</b> × „nicht hilfreich“-Feedback</p>")
    return kopf + _formular(klasse, typ, items, vorschlag, auswahl, "Übung derselben Stunde",
                           "Nur für Codes mit „nicht hilfreich“-Feedback zu diesem Material",
                           "Einzelcodes, deren neueste Meldung zu diesem Material „nicht hilfreich“ ist",
                           standard=stunde, titel_placeholder=f"z. B. Nochmal: {titel}")


def _formular(klasse: str, typ: str, items: dict, vorschlag: list[str], auswahl: dict, vorschlag_text: str,
              betroffene: str, betroffene_klein: str, standard: str = "", titel_placeholder: str = "", gruppe=None) -> str:
    """Zuweisungsformular (Übung/Blatt, Stunde, Titel, Ziel) – gemeinsam für Fehlertyp und Selbstdiagnose."""
    radios = "".join(
        f"<label><input type='radio' name='item' value='{html.escape(k)}'{' checked' if i == 0 else ''}>"
        f"<span class='wahl'>{_e(items[k]['titel'])} <small>{_e(vorschlag_text)} · "
        f"{_datum(items[k]['datum'])} {_e(items[k]['stunde'])}</small></span></label>"
        for i, k in enumerate(vorschlag))
    radios += ("<label><input type='radio' name='item' value='andere'"
               f"{'' if vorschlag else ' checked'}><span class='wahl'>Andere Übung oder anderes Arbeitsblatt "
               "<small>unten auswählen</small></span></label>")
    gruppen: dict[str, list[str]] = {}
    for k, it in items.items():
        gruppen.setdefault(f"{_datum(it['datum'])} {it['stunde']}", []).append(
            f"<option value='{html.escape(k)}'>{_e(_item_text(it))}</option>")
    select = "".join(f"<optgroup label='{html.escape(g)}'>{''.join(o)}</optgroup>" for g, o in gruppen.items())
    ziel_stunde = standard or kl.standard_stunde(auswahl["stunden"], date.today().isoformat())
    stunden = "".join(
        f"<option value='{_e(s['key'])}'{' selected' if s['key'] == ziel_stunde else ''}>"
        f"{_datum(s['datum'])} {_e(s['titel'])}</option>" for s in auswahl["stunden"])
    if gruppe:
        zielwahl = (f"<input type='hidden' name='stand' value='{gruppe[2]}'>"
                    f"<p><b>Empfangende Einzelcodes: {len(gruppe[0])}</b> · Fehler in den letzten 7 Tagen. "
                    "Die Gruppe bleibt nach der Zuweisung fest. Klassencodes sind ausgeschlossen.</p>")
    else:
        zielwahl = ("<div class='radio'>"
                    f"<label><input type='radio' name='ziel' value='betroffene' checked><span class='wahl'>{_e(betroffene)} "
                    f"<small>{_e(betroffene_klein)}</small></span></label>"
                    "<label><input type='radio' name='ziel' value='alle'><span class='wahl'>Für die ganze Klasse</span></label></div>")
    query = "?cockpit=1" if gruppe else ""
    return (f"<form method='post' action='/lehrkraft/foerder{query}'>"
            f"<input type='hidden' name='klasse' value='{html.escape(klasse)}'>"
            f"<input type='hidden' name='typ' value='{html.escape(typ)}'>"
            f"<div class='radio'>{radios}</div>"
            "<div class='row'><label><span>Andere Übung / anderes Arbeitsblatt</span>"
            f"<select name='item_andere'><option value=''>—</option>{select}</select></label></div>"
            "<div class='row'><label><span>Erscheint in der Stunde</span>"
            f"<select name='stunde' required>{stunden}</select></label>"
            "<label><span>Titel für die Kinder (leer = Titel der Übung)</span>"
            f"<input name='titel' maxlength='120' placeholder='{html.escape(titel_placeholder or 'z. B. Nochmal: Stellenwerte beim Abziehen')}'></label></div>"
            f"{zielwahl}<p><button type='submit'>Förderung zuweisen</button></p></form>")


async def foerder_post(request: Request, app):
    denied = _require(request, app)
    if denied:
        return denied
    form = await request.form()
    klasse = str(form.get("klasse") or "")
    typ = str(form.get("typ") or "")
    if klasse not in _klassen(app):
        return JSONResponse({"detail": "Unbekannte Klasse."}, status_code=400)
    wahl = str(form.get("item") or "")
    if wahl == "andere" or not wahl:
        wahl = str(form.get("item_andere") or "")
    reader = _catalog(app)
    auswahl = kl.manifest_auswahl(reader.manifest_v1(klasse))
    item = auswahl["items"].get(wahl)
    if not item:
        return foerder_page(request, app, "Bitte eine Übung oder ein Arbeitsblatt auswählen.", status=400,
                            klasse=klasse, typ=typ)
    try:
        ziel = str(form.get("stunde") or "")
        if ziel not in {stunde["key"] for stunde in auswahl["stunden"]}:
            raise ValueError("Bitte eine veröffentlichte Stunde wählen.")
        empfaenger = None
        if request.query_params.get("cockpit") == "1" or "stand" in form:
            empfaenger, _, stand = _cockpit_gruppe(app, reader, klasse, typ)
            if not empfaenger or stand != form.get("stand"):
                return foerder_page(request, app, "Zielgruppe geändert. Bitte erneut prüfen und bestätigen.",
                                    status=409, klasse=klasse, typ=typ)
        kl.foerder_anlegen(app.state.db, klasse, ziel, item,
                           str(form.get("titel") or ""), typ, str(form.get("ziel") or "betroffene"),
                           empfaenger=empfaenger)
    except ValueError as error:
        return foerder_page(request, app, str(error), status=400, klasse=klasse, typ=typ)
    return RedirectResponse(f"/lehrkraft/foerder?klasse={quote(klasse)}&ok=1", status_code=303)


async def foerder_entfernen(request: Request, app, foerder_id: int):
    denied = _require(request, app)
    if denied:
        return denied
    form = await request.form()
    klasse = str(form.get("klasse") or "")
    if not kl.foerder_entfernen(app.state.db, foerder_id):
        return HTMLResponse(_page("Förderung", "<p>Unbekannte Zuweisung.</p>"), status_code=404)
    return RedirectResponse(f"/lehrkraft/foerder?klasse={quote(klasse)}&ok=1", status_code=303)


# ---------------------------------------------------------------- Lösungsfreigabe

def _modus_select(name: str, aktuell: str, mit_standard: str = "") -> str:
    opts = []
    if mit_standard:
        opts.append(f"<option value=''{' selected' if not aktuell else ''}>wie Klasse ({mit_standard})</option>")
    for m in kl.MODI:
        opts.append(f"<option value='{m}'{' selected' if aktuell == m else ''}>{kl.MODUS_TEXT[m]}</option>")
    return f"<select name='{html.escape(name)}'>{''.join(opts)}</select>"


def loesungen_page(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = _klasse_wahl(app, request)
    if klasse not in _klassen(app):
        return _leer(app, "Lösungen", "/lehrkraft/loesungen", klasse)
    reader = _catalog(app)
    manifest = reader.manifest_v1(klasse)
    blaetter = kl.loesungsblaetter(manifest)
    freigabe = kl.freigabe_lesen(db, klasse)
    gesperrt = kl.loesungen_gesperrt(db, reader, klasse, manifest=manifest)
    standard = freigabe.get("*") or "sofort"
    parts = ["<h1>Lösungen</h1>",
             "<p class='lead'>Sichtbarkeit der Lösungsblätter: sofort, nach Abgabe der Stunde oder erst "
             "nach Freigabe durch dich.</p>",
             _filter(app, "/lehrkraft/loesungen", klasse)]
    if request.query_params.get("ok") == "1":
        parts.append("<p class='hinweis'>Gespeichert.</p>")
    parts.append("<form method='post' action='/lehrkraft/loesungen'>"
                 f"<input type='hidden' name='klasse' value='{html.escape(klasse)}'>"
                 "<div class='row'><label><span>Standard für diese Klasse</span>"
                 f"{_modus_select('modus:*', standard)}</label></div>")
    if not blaetter:
        parts.append("<p class='muted'>Im Manifest dieser Klasse gibt es keine Lösungsblätter.</p>")
    else:
        parts.append("<div class='tablewrap'><table><tr><th>Stunde</th><th>Lösung</th><th>Abgabe</th>"
                     "<th>Einstellung</th><th>für die Kinder jetzt</th></tr>")
        for b in blaetter:
            g = gesperrt.get(b["key"])
            jetzt = ("gesperrt" if g and g["modus"] == "gesperrt" else
                     f"ab {_due_text(g['ab'])}" if g else "sichtbar")
            parts.append(
                f"<tr><td>{_datum(b['datum'])} {_e(b['stunde'])}</td><td>{_e(b['titel'])}</td>"
                f"<td>{_e(_due_text(b['due']) or '—')}</td>"
                f"<td>{_modus_select('modus:' + b['key'], freigabe.get(b['key'], ''), kl.MODUS_TEXT[standard])}</td>"
                f"<td>{jetzt}</td></tr>")
        parts.append("</table></div>")
    parts.append("<p><button type='submit'>Speichern</button></p></form>"
                 "<details class='kompakt'><summary>Hinweis zur Sperre</summary>"
                 "<p class='muted'>Gesperrte Lösungen erscheinen im Zeitstrahl als „Lösung später“ ohne Link. "
                 "Das ist eine Sperre in der Oberfläche: wer die Adresse der PDF kennt, kann sie weiterhin "
                 "abrufen.</p></details>")
    resp = HTMLResponse(_page("Lösungen", "".join(parts), "/lehrkraft/loesungen", klasse))
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def loesungen_post(request: Request, app):
    denied = _require(request, app)
    if denied:
        return denied
    form = await request.form()
    klasse = str(form.get("klasse") or "")
    if klasse not in _klassen(app):
        return JSONResponse({"detail": "Unbekannte Klasse."}, status_code=400)
    bekannt = {b["key"] for b in kl.loesungsblaetter(_catalog(app).manifest_v1(klasse))}
    werte = {}
    for name, wert in form.multi_items():
        if not name.startswith("modus:"):
            continue
        blatt = name[len("modus:"):]
        if blatt == "*" or blatt in bekannt:
            werte[blatt] = str(wert)
    try:
        kl.freigabe_speichern(app.state.db, klasse, werte)
    except ValueError as error:
        return JSONResponse({"detail": str(error)}, status_code=400)
    return RedirectResponse(f"/lehrkraft/loesungen?klasse={quote(klasse)}&ok=1", status_code=303)


# ---------------------------------------------------------------- Hervorhebung

def _grund_select(name: str, aktuell: str) -> str:
    opts = [f"<option value=''{' selected' if not aktuell else ''}>—</option>"]
    for g in kl.GRUENDE:
        opts.append(f"<option value='{g}'{' selected' if aktuell == g else ''}>{kl.GRUND_TEXT[g]}</option>")
    return f"<select name='{html.escape(name)}'>{''.join(opts)}</select>"


def hervorheben_page(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = _klasse_wahl(app, request)
    if klasse not in _klassen(app):
        return _leer(app, "Hervorheben", "/lehrkraft/hervorheben", klasse)
    stunden = kl.stunden_liste(_catalog(app).manifest_v1(klasse))
    gespeichert = kl.hervorhebung_lesen(db, klasse)
    heute = kl.heute_schule()
    parts = ["<h1>Hervorheben</h1>",
             "<p class='lead'>Markierte Stunden stehen oben auf der Einstiegsseite — mit „bis“ endet die "
             "Hervorhebung automatisch.</p>",
             _filter(app, "/lehrkraft/hervorheben", klasse)]
    if request.query_params.get("ok") == "1":
        parts.append("<p class='hinweis'>Gespeichert.</p>")
    if not stunden:
        parts.append("<p class='muted'>Im Manifest dieser Klasse gibt es keine Stunden.</p>")
    else:
        parts.append("<form method='post' action='/lehrkraft/hervorheben'>"
                     f"<input type='hidden' name='klasse' value='{html.escape(klasse)}'>"
                     "<div class='tablewrap'><table><tr><th>Stunde</th><th>Thema</th><th>Hervorheben als</th>"
                     "<th>bis einschließlich</th><th>für die Kinder jetzt</th></tr>")
        for s in stunden:
            h = gespeichert.get(s["key"], {})
            grund, bis = h.get("grund", ""), h.get("bis", "")
            jetzt = ("—" if not grund else "abgelaufen" if bis and bis < heute else "oben")
            parts.append(
                f"<tr><td>{_datum(s['datum'])} {_e(s['titel'])}</td><td>{_e(s['thema'])}</td>"
                f"<td>{_grund_select('grund:' + s['key'], grund)}</td>"
                f"<td><input type='date' name='bis:{html.escape(s['key'])}' value='{html.escape(bis)}'></td>"
                f"<td>{jetzt}</td></tr>")
        parts.append("</table></div><p><button type='submit'>Speichern</button></p></form>")
    resp = HTMLResponse(_page("Hervorheben", "".join(parts), "/lehrkraft/hervorheben", klasse))
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def hervorheben_post(request: Request, app):
    denied = _require(request, app)
    if denied:
        return denied
    form = await request.form()
    klasse = str(form.get("klasse") or "")
    if klasse not in _klassen(app):
        return JSONResponse({"detail": "Unbekannte Klasse."}, status_code=400)
    bekannt = {s["key"] for s in kl.stunden_liste(_catalog(app).manifest_v1(klasse))}
    werte = {}
    for name, wert in form.multi_items():
        if name.startswith("grund:") and name[len("grund:"):] in bekannt:
            key = name[len("grund:"):]
            werte[key] = (str(wert), str(form.get("bis:" + key) or ""))
    try:
        kl.hervorhebung_speichern(app.state.db, klasse, werte)
    except ValueError as error:
        return JSONResponse({"detail": str(error)}, status_code=400)
    return RedirectResponse(f"/lehrkraft/hervorheben?klasse={quote(klasse)}&ok=1", status_code=303)


# ---------------------------------------------------------------- Vorschau

def api_klasse(request: Request, app) -> JSONResponse:
    """GET /lehrkraft/api/klasse?klasse=… — Einstellungen für die Vorschau (alle Förderungen)."""
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or ""
    if klasse not in _klassen(app):
        return JSONResponse({"detail": "Unbekannte Klasse."}, status_code=404)
    return JSONResponse(kl.einstellungen(app.state.db, _catalog(app), klasse, code_id=None))
