from __future__ import annotations

import sqlite3
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import diagnose as sd
from . import feedback as fb
from .stats import lokalzeit
from .teacher_auth import _require
from .teacher_layout import (_balken, _datum, _e, _filter, _klasse_wahl, _klassen, _leer, _page, _catalog)


# ---------------------------------------------------------------- Selbstdiagnose

def _wechsel(z: dict) -> str:
    teile = ([f"{z['besser']} → Kann ich"] if z["besser"] else []) + ([f"{z['schlechter']} → Übe ich"] if z["schlechter"] else [])
    return "<br>".join(teile) or "—"


def _quote_text(g: dict) -> str:
    return f"{round(100 * g['ok0'] / g['n'])} % <small class='muted'>({g['n']})</small>" if g["n"] else "—"


def _bogen_wahl(app, request: Request, klasse: str):
    manifest = _catalog(app).manifest_v1(klasse)
    return manifest, sd.finde_bogen(manifest, request.query_params.get("bogen") or "")


def diagnose_page(request: Request, app) -> HTMLResponse:
    denied = _require(request, app)
    if denied:
        return denied
    db: sqlite3.Connection = app.state.db
    klasse = _klasse_wahl(app, request)
    if klasse not in _klassen(app):
        return _leer(app, "Selbstdiagnose", "/lehrkraft/diagnose", klasse)
    manifest, bogen = _bogen_wahl(app, request, klasse)
    parts = ["<h1>Selbstdiagnose</h1>", _filter(app, "/lehrkraft/diagnose", klasse)]
    if not bogen:
        parts.append("<p class='muted'>In dieser Klasse ist noch kein Selbstdiagnosebogen veröffentlicht.</p>")
        return HTMLResponse(_page("Selbstdiagnose", "".join(parts), "/lehrkraft/diagnose", klasse))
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
                 "<th>Test bestanden</th><th>seit der 1. Einschätzung</th><th>auffällig</th><th></th></tr>")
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
            f"<td>{str(z['bestanden']) + ' von ' + str(z['geprueft']) if z['geprueft'] else '—'}</td>"
            f"<td>{_wechsel(z)}</td><td>{'<br>'.join(auff) or '—'}</td>"
            f"<td><a href='/lehrkraft/foerder?klasse={quote(klasse)}&amp;typ={quote(z['typ'])}'>Förderung</a></td></tr>")
    parts.append("</table></div>"
                 "<p class='hinweis'>„Übungen“: ohne Hilfe richtig gelöste Aufgaben zu Übungen dieser Nummer "
                 "(Titel „Nr. …“ in derselben Stunde), getrennt nach Einschätzung – nur Schülercodes. "
                 "Liegt ein Kompetenztest zur Nummer vor, zählen stattdessen die Punkte des neuesten Versuchs. "
                 "Bestanden: höchstens ein Fehler oder mindestens 80 % der Punkte. "
                 f"Überschätzt: „Kann ich“, aber weniger als die Hälfte ohne Hilfe richtig (ab {sd.MIN_AUFGABEN} Aufgaben).</p>")
    if a["codes"]:
        parts.append("<details class='kompakt'><summary>Je Schülercode</summary><div class='tablewrap'><table>"
                     "<tr><th>Code</th><th>eingetragen</th><th>Übe ich noch</th><th>überschätzt</th></tr>" + "".join(
                         f"<tr><td><a href='/lehrkraft/code/{c['code_id']}'>{_e(c['label'])}</a></td>"
                         f"<td>{c['eingetragen']} von {len(bogen['items'])}</td>"
                         f"<td>{_e(', '.join(c['ueben']) or '—')}</td><td>{_e(', '.join(c['ueberschaetzt']) or '—')}</td></tr>"
                         for c in a["codes"]) + "</table></div></details>")
    resp = HTMLResponse(_page("Selbstdiagnose", "".join(parts), "/lehrkraft/diagnose", klasse))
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
    if klasse not in _klassen(app):
        return _leer(app, "Feedback", "/lehrkraft/feedback", klasse)
    a = fb.auswertung(db, klasse, _catalog(app).manifest_v1(klasse))
    parts = ["<h1>Feedback der Kinder</h1>", _filter(app, "/lehrkraft/feedback", klasse)]
    if not a["materialien"]:
        parts.append("<p class='muted'>Noch kein Feedback eingegangen. Auf der Materialseite kann jedes Kind nach einer "
                     "Übungsrunde und zu jedem Blatt eine Rückmeldung geben („hilfreich“ / „nicht hilfreich“, optional mit "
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
            gruende = " · ".join(f"{fb.GRUENDE[g]}: {n}" for g, n in m["gruende"].items())
            gruende = f"<br><small class='muted'>{_e(gruende)}</small>" if gruende else ""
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
                            f"{quote(fb_typ)}'>zuweisen</a>"
                            if m["nicht_hilfreich"] and not m["uebung"] and fb.ist_fb_typ(fb_typ) else "—")
            parts.append(
                f"<tr><td>{_e(m['titel'])}<br><span class='muted'>{_e(m['material'])}</span></td>"
                f"<td>{_datum(m['datum'])} {_e(m['stundentitel'])}</td>"
                f"<td>{_balken(m['hilfreich'], maxw, 8)} {m['hilfreich']}</td>"
                f"<td>{_balken(m['nicht_hilfreich'], maxw, 8)} {m['nicht_hilfreich']}{gruende}</td>"
                f"<td>{texte or '—'}</td><td>{foerder_link}</td></tr>")
        parts.append("</table></div>"
                     "<p class='hinweis'>„hilfreich“/„nicht hilfreich“: neueste Bewertung je Code (bei Klassencodes je "
                     "Gerät) zählt. Kommentare sind Freitext der Kinder (serverseitig auf 280 Zeichen begrenzt), "
                     "pseudonym über das Code-Label. „zuweisen“ legt eine Förderung an, die nur Einzelcodes mit "
                     "„nicht hilfreich“-Feedback zu diesem Material sehen.</p>")
    resp = HTMLResponse(_page("Feedback", "".join(parts), "/lehrkraft/feedback", klasse))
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
    return JSONResponse(fb.auswertung(app.state.db, klasse, _catalog(app).manifest_v1(klasse)))
