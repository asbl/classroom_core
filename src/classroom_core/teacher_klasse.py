"""Lehrkraftbereich: Förderung zuweisen (Hotspot → Förderung) und Lösungsfreigabe je Klasse.

Seiten (Session; GET-JSON zusätzlich mit Maschinen-Token, siehe teacher.TOKEN_PFADE):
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

import html
import sqlite3
from datetime import date
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import diagnose as sd
from . import feedback as fb
from . import klasse as kl
from .stats import klassen_name, fehler_hotspots, load_manifest, parse_due, lokalzeit
from .teacher import _balken, _e, _klassen, _page, _require, _webroot


def _klasse_wahl(app, request: Request) -> str:
    klassen = _klassen(app)
    gewaehlt = request.query_params.get("klasse") or ""
    if gewaehlt not in klassen:
        gewaehlt = klassen[0] if klassen else ""
    return gewaehlt


def _filter(app, pfad: str, gewaehlt: str) -> str:
    links = "".join(
        f"<a href='{pfad}?klasse={html.escape(name)}'{' aria-current=\'true\'' if name == gewaehlt else ''}>"
        f"{html.escape(klassen_name(name))}</a>" for name in _klassen(app))
    return f"<div class='filter'>{links}</div>"


def _datum(d: str) -> str:
    return f"{d[8:10]}.{d[5:7]}." if len(d) >= 10 else d


def _due_text(due: str) -> str:
    ts = parse_due(due)
    return lokalzeit(ts, "%d.%m., %H:%M Uhr") if ts is not None else ""


def _leer(text: str, aktiv: str) -> HTMLResponse:
    return HTMLResponse(_page("Klasse", f"<h1>{html.escape(text)}</h1><div class='leer'><p>Noch nichts "
                              "veröffentlicht. Sobald ein Publish für eine Klasse gelaufen ist, erscheint sie hier."
                              "</p></div>", aktiv))


# ---------------------------------------------------------------- Förderung

def _item_text(it: dict) -> str:
    art = "Übung" if it["art"] == "uebung" else "Arbeitsblatt"
    return f"{it['titel']} — {art}, {_datum(it['datum'])} {it['stunde']}"


def foerder_page(request: Request, app, fehler: str = "", status: int = 200,
                 klasse: str | None = None, typ: str | None = None) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = klasse or _klasse_wahl(app, request)
    if not klasse:
        return _leer("Förderung", "/lehrkraft/foerder")
    typ = (request.query_params.get("typ") or "") if typ is None else typ
    typ = typ if kl.ist_gueltiger_typ(typ) else ""
    manifest = load_manifest(_webroot(app), klasse)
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

    fb_a = fb.auswertung(db, klasse, manifest)
    fb_top = [m for m in fb_a["materialien"]
              if m["nicht_hilfreich"] > 0 and fb.ist_fb_typ(fb.fb_typ(m["stunde"], m["material"]))][:6]
    if fb_top:
        parts.append("<h2>Material mit „nicht hilfreich“-Feedback</h2><p class='zahlen'>" + "".join(
            f"<a class='t' href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(fb.fb_typ(m['stunde'], m['material']))}'"
            f"{' aria-current=\'true\'' if fb.ist_fb_typ(typ) and fb.fb_teile(typ) == (m['stunde'], m['material']) else ''}>"
            f"{_e(m['titel'])} <b>({m['nicht_hilfreich']})</b></a>" for m in fb_top) +
            f"</p><p class='hinweis'>Auswertung: <a href='/lehrkraft/feedback?klasse={quote(klasse)}'>Feedback</a></p>")

    if sd.ist_sd_typ(typ):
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
            if f["ziel"] != "betroffene" or not f["fehlertyp"]:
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
                 "<p class='muted'>Klassencodes sehen jede Förderung: dort teilen sich alle Kinder einen "
                 "Code, der Server kann nicht unterscheiden, wer den Fehler gemacht hat.</p></details>")
    resp = HTMLResponse(_page("Förderung", "".join(parts), "/lehrkraft/foerder"), status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _zuweisen_form(db, klasse: str, typ: str, auswahl: dict) -> str:
    items = auswahl["items"]
    je_set = kl.fehler_je_set(db, klasse, typ)
    titel = {it["set"]: it["titel"] for it in items.values() if it["art"] == "uebung"}
    wo = ", ".join(f"{_e(titel.get(s, s or 'ohne Set'))} ({n})"
                   for s, n in sorted(je_set.items(), key=lambda x: -x[1])[:6]) or "—"
    vorschlag = kl.vorschlaege(auswahl, je_set)
    if not items:
        return (f"<h2>Förderung zu {_e(typ)}</h2><p class='muted'>Im Manifest dieser Klasse gibt es keine "
                "Übungen oder Arbeitsblätter, die sich zuweisen lassen.</p>")
    return (f"<h2>Förderung zu {_e(typ)}</h2>"
            f"<p class='muted'>Vorgekommen in: {wo}</p>"
            + _formular(klasse, typ, items, vorschlag, auswahl, "leichteste Stufe derselben Nummer",
                        "Nur für Codes mit diesem Fehler", "Einzelcodes, bei denen der Fehlertyp mindestens einmal vorkam"))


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
              betroffene: str, betroffene_klein: str, standard: str = "", titel_placeholder: str = "") -> str:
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
    return ("<form method='post' action='/lehrkraft/foerder'>"
            f"<input type='hidden' name='klasse' value='{html.escape(klasse)}'>"
            f"<input type='hidden' name='typ' value='{html.escape(typ)}'>"
            f"<div class='radio'>{radios}</div>"
            "<div class='row'><label><span>Andere Übung / anderes Arbeitsblatt</span>"
            f"<select name='item_andere'><option value=''>—</option>{select}</select></label></div>"
            "<div class='row'><label><span>Erscheint in der Stunde</span>"
            f"<select name='stunde' required>{stunden}</select></label>"
            "<label><span>Titel für die Kinder (leer = Titel der Übung)</span>"
            f"<input name='titel' maxlength='120' placeholder='{html.escape(titel_placeholder or 'z. B. Nochmal: Stellenwerte beim Abziehen')}'></label></div>"
            "<div class='radio'>"
            f"<label><input type='radio' name='ziel' value='betroffene' checked><span class='wahl'>{_e(betroffene)} "
            f"<small>{_e(betroffene_klein)}</small></span></label>"
            "<label><input type='radio' name='ziel' value='alle'><span class='wahl'>Für die ganze Klasse</span></label>"
            "</div><p><button type='submit'>Förderung zuweisen</button></p></form>")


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
    auswahl = kl.manifest_auswahl(load_manifest(_webroot(app), klasse))
    item = auswahl["items"].get(wahl)
    if not item:
        return foerder_page(request, app, "Bitte eine Übung oder ein Arbeitsblatt auswählen.", status=400,
                            klasse=klasse, typ=typ)
    try:
        ziel = str(form.get("stunde") or "")
        if ziel not in {stunde["key"] for stunde in auswahl["stunden"]}:
            raise ValueError("Bitte eine veröffentlichte Stunde wählen.")
        kl.foerder_anlegen(app.state.db, klasse, ziel, item,
                           str(form.get("titel") or ""), typ, str(form.get("ziel") or "betroffene"))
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
    if not klasse:
        return _leer("Lösungen", "/lehrkraft/loesungen")
    manifest = load_manifest(_webroot(app), klasse)
    blaetter = kl.loesungsblaetter(manifest)
    freigabe = kl.freigabe_lesen(db, klasse)
    gesperrt = kl.loesungen_gesperrt(db, _webroot(app), klasse, manifest=manifest)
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
    resp = HTMLResponse(_page("Lösungen", "".join(parts), "/lehrkraft/loesungen"))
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
    bekannt = {b["key"] for b in kl.loesungsblaetter(load_manifest(_webroot(app), klasse))}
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
    if not klasse:
        return _leer("Hervorheben", "/lehrkraft/hervorheben")
    stunden = kl.stunden_liste(load_manifest(_webroot(app), klasse))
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
    resp = HTMLResponse(_page("Hervorheben", "".join(parts), "/lehrkraft/hervorheben"))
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
    bekannt = {s["key"] for s in kl.stunden_liste(load_manifest(_webroot(app), klasse))}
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
    return JSONResponse(kl.einstellungen(app.state.db, _webroot(app), klasse, code_id=None))


# ---------------------------------------------------------------- Selbstdiagnose

def _wechsel(z: dict) -> str:
    teile = ([f"{z['besser']} → Kann ich"] if z["besser"] else []) + ([f"{z['schlechter']} → Übe ich"] if z["schlechter"] else [])
    return "<br>".join(teile) or "—"


def _quote_text(g: dict) -> str:
    return f"{round(100 * g['ok0'] / g['n'])} % <small class='muted'>({g['n']})</small>" if g["n"] else "—"


def _bogen_wahl(app, request: Request, klasse: str):
    manifest = load_manifest(_webroot(app), klasse)
    return manifest, sd.finde_bogen(manifest, request.query_params.get("bogen") or "")


def diagnose_page(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = _klasse_wahl(app, request)
    if not klasse:
        return _leer("Selbstdiagnose", "/lehrkraft/diagnose")
    manifest, bogen = _bogen_wahl(app, request, klasse)
    parts = ["<h1>Selbstdiagnose</h1>", _filter(app, "/lehrkraft/diagnose", klasse)]
    if not bogen:
        parts.append("<p class='muted'>In dieser Klasse ist noch kein Selbstdiagnosebogen veröffentlicht.</p>")
        return HTMLResponse(_page("Selbstdiagnose", "".join(parts), "/lehrkraft/diagnose"))
    alle = sd.boegen(manifest)
    if len(alle) > 1:
        parts.append("<div class='filter'>" + "".join(
            f"<a href='/lehrkraft/diagnose?klasse={quote(klasse)}&amp;bogen={quote(sd.bogen_wahl(b))}'"
            f"{' aria-current=\'true\'' if sd.bogen_wahl(b) == sd.bogen_wahl(bogen) else ''}>"
            f"{_datum(b['datum'])} {_e(b['stunde'])}</a>" for b in alle) + "</div>")
    a = sd.auswertung(db, klasse, manifest, bogen)
    parts.append(f"<p class='lead'>„{_e(bogen['titel'])}“ · {_datum(bogen['datum'])} {_e(bogen['stunde'])}</p>"
                 f"<p class='zahlen'><b>{a['teilnehmer']}</b> Einschätzungen<span class='t'>·</span>"
                 f"<b>{a['einzel']}</b> Schülercodes<span class='t'>·</span>"
                 f"<b>{a['geraete']}</b> Geräte mit Klassencode<span class='t'>·</span>"
                 f"<b>{a['neu_eingeschaetzt']}</b> neu eingeschätzt</p>")
    if not a["teilnehmer"]:
        parts.append("<p class='muted'>Noch keine Einschätzung eingetragen. Klassencodes melden ihre Einträge, "
                     "sobald die Kinder die Einstiegsseite wieder öffnen.</p>")
    maxw = max([z["ueben"] for z in a["zeilen"]] + [1])
    parts.append("<div class='tablewrap'><table><tr><th>Nr.</th><th>Ich kann …</th><th>Übe ich noch</th>"
                 "<th>Kann ich</th><th>offen</th><th>Übungen: „Kann ich“</th><th>Übungen: „Übe ich“</th>"
                 "<th>seit der 1. Einschätzung</th><th>auffällig</th><th></th></tr>")
    for z in a["zeilen"]:
        auff = []
        if z["ueberschaetzt"]:
            auff.append(f"{len(z['ueberschaetzt'])} überschätzt: " + ", ".join(
                f"<a href='/lehrkraft/code/{c['code_id']}'>{_e(c['label'])}</a>" for c in z["ueberschaetzt"][:6]))
        if z["unterschaetzt"]:
            auff.append(f"{len(z['unterschaetzt'])} sicherer als gedacht")
        parts.append(
            f"<tr><td>{_e(z['nr'])}</td><td>{_e(z['text'])}</td>"
            f"<td>{_balken(z['ueben'], maxw, 8)} {z['ueben']}</td><td>{z['ok']}</td><td>{z['offen']}</td>"
            f"<td>{_quote_text(z['gruppe']['ok'])}</td><td>{_quote_text(z['gruppe']['ueben'])}</td>"
            f"<td>{_wechsel(z)}</td><td>{'<br>'.join(auff) or '—'}</td>"
            f"<td><a href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(z['typ'])}'>Förderung</a></td></tr>")
    parts.append("</table></div>"
                 "<p class='hinweis'>„Übungen“: ohne Hilfe richtig gelöste Aufgaben zu Übungen dieser Nummer "
                 "(Titel „Nr. …“ in derselben Stunde), getrennt nach Einschätzung – nur Schülercodes. "
                 f"Überschätzt: „Kann ich“, aber weniger als die Hälfte ohne Hilfe richtig (ab {sd.MIN_AUFGABEN} Aufgaben).</p>")
    if a["codes"]:
        parts.append("<details class='kompakt'><summary>Je Schülercode</summary><div class='tablewrap'><table>"
                     "<tr><th>Code</th><th>eingetragen</th><th>Übe ich noch</th><th>überschätzt</th></tr>" + "".join(
                         f"<tr><td><a href='/lehrkraft/code/{c['code_id']}'>{_e(c['label'])}</a></td>"
                         f"<td>{c['eingetragen']} von {len(bogen['items'])}</td>"
                         f"<td>{_e(', '.join(c['ueben']) or '—')}</td><td>{_e(', '.join(c['ueberschaetzt']) or '—')}</td></tr>"
                         for c in a["codes"]) + "</table></div></details>")
    resp = HTMLResponse(_page("Selbstdiagnose", "".join(parts), "/lehrkraft/diagnose"))
    resp.headers["Cache-Control"] = "no-store"
    return resp


def api_diagnose(request: Request, app) -> JSONResponse:
    """JSON: {klasse, bogen: {datum, name, titel}, auswertung} – für Agenten und Exporte (nur lesend)."""
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or ""
    if klasse not in _klassen(app):
        return JSONResponse({"detail": "Unbekannte Klasse."}, status_code=400)
    manifest, bogen = _bogen_wahl(app, request, klasse)
    if not bogen:
        return JSONResponse({"klasse": klasse, "bogen": None, "auswertung": None})
    return JSONResponse({"klasse": klasse, "bogen": {k: bogen[k] for k in ("datum", "name", "titel", "stunde", "stunden_id")},
                         "auswertung": sd.auswertung(app.state.db, klasse, manifest, bogen)})


# ---------------------------------------------------------------- Feedback der Kinder zu Materialien

def feedback_page(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = _klasse_wahl(app, request)
    if not klasse:
        return _leer("Feedback", "/lehrkraft/feedback")
    a = fb.auswertung(db, klasse, load_manifest(_webroot(app), klasse))
    parts = ["<h1>Feedback der Kinder</h1>", _filter(app, "/lehrkraft/feedback", klasse)]
    if not a["materialien"]:
        parts.append("<p class='muted'>Noch kein Feedback eingegangen. Auf der Einstiegsseite kann jedes Kind "
                     "zu jedem Blatt eine Rückmeldung geben („hilfreich“ / „nicht hilfreich“, optional mit "
                     "kurzem Kommentar).</p>")
    else:
        g = a["gesamt"]
        parts.append(f"<p class='zahlen'><b>{g['materialien']}</b> Materialien mit Feedback"
                     f"<span class='t'>·</span><b>{g['bewertungen']}</b> Bewertungen"
                     f"<span class='t'>·</span><b>{g['texte']}</b> Kommentare</p>")
        parts.append("<div class='tablewrap'><table><tr><th>Material</th><th>Stunde</th>"
                     "<th>hilfreich</th><th>nicht hilfreich</th><th>Kommentare</th><th>Förderung</th></tr>")
        for m in a["materialien"]:
            maxw = max(m["hilfreich"], m["nicht_hilfreich"], 1)
            texte = ""
            if m["texte"]:
                texte = (f"<details class='kompakt'><summary>{len(m['texte'])}</summary>"
                         "<ul class='fb-texte'>" + "".join(
                             f"<li><b>{_e(t['label'])}</b>"
                             f"{' · Gerät ' + _e(t['geraet']) if t['geraet'] else ''}"
                             f" · {lokalzeit(t['ts'], '%d.%m., %H:%M')}<br>{_e(t['text'])}</li>"
                             for t in m["texte"]) + "</ul></details>")
            fb_typ = fb.fb_typ(m["stunde"], m["material"])
            foerder_link = (f"<a class='link' href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ="
                            f"{quote(fb_typ)}>zuweisen</a>"
                            if m["nicht_hilfreich"] and fb.ist_fb_typ(fb_typ) else "—")
            parts.append(
                f"<tr><td>{_e(m['titel'])}<br><span class='muted'>{_e(m['material'])}</span></td>"
                f"<td>{_datum(m['datum'])} {_e(m['stundentitel'])}</td>"
                f"<td>{_balken(m['hilfreich'], maxw, 8)} {m['hilfreich']}</td>"
                f"<td>{_balken(m['nicht_hilfreich'], maxw, 8)} {m['nicht_hilfreich']}</td>"
                f"<td>{texte or '—'}</td><td>{foerder_link}</td></tr>")
        parts.append("</table></div>"
                     "<p class='hinweis'>„hilfreich“/„nicht hilfreich“: neueste Bewertung je Code (bei Klassencodes je "
                     "Gerät) zählt. Kommentare sind Freitext der Kinder (serverseitig auf 280 Zeichen begrenzt), "
                     "pseudonym über das Code-Label. „zuweisen“ legt eine Förderung an, die nur Einzelcodes mit "
                     "„nicht hilfreich“-Feedback zu diesem Material sehen.</p>")
    resp = HTMLResponse(_page("Feedback", "".join(parts), "/lehrkraft/feedback"))
    resp.headers["Cache-Control"] = "no-store"
    return resp


def api_feedback(request: Request, app) -> JSONResponse:
    """JSON: Auswertung des Material-Feedbacks (app/feedback.py) – für Agenten und Exporte (nur lesend)."""
    denied = _require(request, app)
    if denied:
        return denied
    klasse = request.query_params.get("klasse") or ""
    if klasse not in _klassen(app):
        return JSONResponse({"detail": "Unbekannte Klasse."}, status_code=400)
    return JSONResponse(fb.auswertung(app.state.db, klasse, load_manifest(_webroot(app), klasse)))
