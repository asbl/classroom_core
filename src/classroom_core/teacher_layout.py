from __future__ import annotations

import html
import re
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, Response

from .stats import klassen_name, lokalzeit, parse_due

CSS = """
/* Ruhiges, typografiegetriebenes Layout: Linien statt Karten, keine Schatten,
   keine Farbflaechen. Einzige Akzentfarbe ist der Text selbst. */
:root {
  --ink: #17191d;
  --muted: #6b7078;
  --line: #e3e4e7;
  --line-stark: #c9cbd0;
  --fehler: #a1140f;
  --bg: #ffffff;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font: 16px/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  -webkit-text-size-adjust: 100%;
}
a { color: inherit; text-decoration: underline; text-underline-offset: .15em; }
a:hover { text-decoration-thickness: 2px; }
:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }

.top {
  display: flex; flex-wrap: wrap; gap: .5rem 1.5rem; align-items: baseline;
  max-width: 74rem; margin: 0 auto; padding: 1.4rem 1.5rem .9rem;
  border-bottom: 1px solid var(--line);
}
.brand { font-weight: 600; text-decoration: none; letter-spacing: -.01em; }
.brand span { color: var(--muted); font-weight: 400; }
nav { margin-left: auto; display: flex; flex-wrap: wrap; gap: 1.1rem; font-size: .93rem; }
nav a { text-decoration: none; color: var(--muted); padding-bottom: .15rem; }
nav .logout-form { display: inline; margin: 0; }
nav .logout-form button { background: none; border: 0; padding: 0; font: inherit;
  color: var(--muted); cursor: pointer; text-decoration: none; }
nav .logout-form button:hover { color: var(--ink); text-decoration: underline; }
nav a:hover { color: var(--ink); text-decoration: underline; }
nav a[aria-current="page"] { color: var(--ink); font-weight: 600; box-shadow: inset 0 -.12em 0 var(--ink); }

.wrap { max-width: 74rem; margin: 0 auto; padding: 2rem 1.5rem 4rem; }
h1 { margin: 0 0 .4rem; font-size: 1.5rem; font-weight: 600; letter-spacing: -.01em; }
h2 { margin: 2.2rem 0 .5rem; font-size: 1.05rem; font-weight: 600; }
.lead { margin: 0 0 1.6rem; color: var(--muted); max-width: 48rem; }
.muted { color: var(--muted); }
.fehler { color: var(--fehler); font-weight: 600; margin: .8rem 0; }

.zahlen { margin: 0 0 1.4rem; color: var(--muted); font-size: .95rem; }
.zahlen b { color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }
.zahlen .t { padding: 0 .45rem; }
.cockpit { margin: 1.2rem 0; padding: 1rem; border: 1px solid var(--line); border-radius: .8rem; overflow-wrap: anywhere; }
.cockpit h2 { margin: 0 0 .6rem; }
.cockpit ul { padding: 0; margin: .8rem 0; list-style: none; }
.cockpit li { padding: .55rem 0; border-top: 1px solid var(--line); }
.cockpit summary { cursor: pointer; }
.cockpit details a { display: inline-block; margin: .35rem .7rem 0 0; }
.kennzahlen { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(11rem, 100%), 1fr)); gap: .6rem; margin: .8rem 0; }
.kennzahlen div { background: #f2f6f5; color: #234840; padding: .65rem .9rem; border-radius: .5rem; }
.kennzahlen strong { display: block; font-size: 1.35rem; font-variant-numeric: tabular-nums; }
.aktionen { display: flex; flex-wrap: wrap; gap: .5rem 1.2rem; margin-top: .8rem; }
.zahlen a.t { color: var(--ink); }
.zahlen a.t[aria-current] { text-decoration-thickness: 2px; font-weight: 600; }
button.klein { padding: .25rem .6rem; font-size: .85rem; }
td form { margin: 0; }
optgroup { font-style: normal; color: var(--muted); }

.filter { display: flex; flex-wrap: wrap; gap: .4rem 1.1rem; margin: 0 0 .6rem; font-size: .93rem; }
.filter a { color: var(--muted); text-decoration: none; }
.filter a:hover { color: var(--ink); text-decoration: underline; }
.filter a[aria-current="true"] { color: var(--ink); font-weight: 600; text-decoration: underline; text-underline-offset: .2em; }

table { width: 100%; border-collapse: collapse; font-size: .93rem; font-variant-numeric: tabular-nums; }
caption { text-align: left; color: var(--muted); font-size: .85rem; padding: .2rem 0 .5rem; }
th {
  text-align: left; font-weight: 600; font-size: .8rem; color: var(--muted);
  padding: .4rem .8rem .4rem 0; border-bottom: 1px solid var(--line-stark); white-space: nowrap;
}
td { padding: .5rem .8rem .5rem 0; border-bottom: 1px solid var(--line); vertical-align: top; }
tbody tr:hover td { background: #fafafa; }
th:last-child, td:last-child { padding-right: 0; }
.tablewrap { overflow-x: auto; }

.grosscode { font-size: 1.6rem; margin: .6rem 0 1rem; }
.codezeigen summary { cursor: pointer; margin-bottom: .4rem; }
.code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; letter-spacing: .04em; }
.typ { color: var(--muted); font-size: .85rem; }
.balken { white-space: nowrap; letter-spacing: .08em; }
.hinweis { color: var(--muted); font-size: .85rem; margin: .5rem 0 0; }

form { margin: 0; }
form p { margin: 0 0 1rem; }
label { display: block; margin: 0 0 1.1rem; }
label > span, .label {
  display: block; font-size: .85rem; color: var(--muted); margin-bottom: .3rem;
}
input, select {
  font: inherit; width: 100%; max-width: 24rem; padding: .5rem .6rem;
  color: var(--ink); background: #fff; border: 1px solid var(--line-stark); border-radius: 2px;
}
input:focus, select:focus { border-color: var(--ink); }
button {
  font: inherit; font-weight: 600; padding: .55rem 1.2rem;
  color: #fff; background: var(--ink); border: 1px solid var(--ink);
  border-radius: 2px; cursor: pointer;
}
button:hover { background: #000; }
button.gefahr { background: #fff; color: var(--fehler); border-color: var(--fehler); }
button.gefahr:hover { background: var(--fehler); color: #fff; }
.row { display: flex; flex-wrap: wrap; gap: 0 1.5rem; }
.row > label { flex: 1 1 12rem; }
.radio { display: flex; flex-direction: column; gap: .55rem; margin: 0 0 1.4rem; }
.radio label {
  display: grid; grid-template-columns: auto 1fr; gap: 0 .55rem;
  align-items: start; margin: 0; cursor: pointer;
}
.radio input { width: auto; max-width: none; margin: .35rem 0 0; }
.radio .wahl { display: block; font-size: 1rem; color: var(--ink); margin: 0; }
.radio .wahl small { display: block; color: var(--muted); font-size: .85rem; }

.login { max-width: 20rem; margin: 3rem auto 0; }
.schritte { padding-left: 1.2rem; max-width: 40rem; }
.schritte > li { margin: 0 0 1.6rem; padding-left: .3rem; }
.qr { margin: .8rem 0 .4rem; }
.qr svg { display: block; border: 1px solid var(--line); }
.geheim { color: var(--ink); white-space: nowrap; }
.login h1 { margin-bottom: 1.4rem; }

.preview { display: block; width: 100%; height: 36rem; border: 1px solid var(--line-stark); border-radius: 2px; }
.leer { color: var(--muted); margin: 1.2rem 0; }
.leer p { margin: .3rem 0 1rem; }

/* Zusatzinfos erst auf Klick: die Seiten bleiben kurz, die Daten bleiben erreichbar. */
details.kompakt { margin: .8rem 0 1.3rem; }
details.kompakt > summary {
  cursor: pointer; color: var(--muted); font-size: .93rem;
  padding: .35rem 0; list-style: none;
}
details.kompakt > summary::-webkit-details-marker { display: none; }
details.kompakt > summary::before { content: "▸ "; }
details.kompakt[open] > summary::before { content: "▾ "; }
details.kompakt > summary:hover { color: var(--ink); }
details.kompakt[open] > summary { border-bottom: 1px solid var(--line); margin-bottom: .6rem; }

/* Selten gebrauchte Nav-Punkte hinter „Mehr“, damit die Kopfzeile atmet. */
nav details.mehr { position: relative; }
.mehr > summary { cursor: pointer; list-style: none; color: var(--muted); }
.mehr > summary::-webkit-details-marker { display: none; }
.mehr > summary::after { content: " ▾"; }
.mehr[open] > summary, .mehr > summary:hover { color: var(--ink); }
.mehr-inhalt {
  position: absolute; right: 0; top: 100%; z-index: 10;
  display: grid; gap: .45rem; min-width: 9rem;
  padding: .6rem .9rem; background: var(--bg); border: 1px solid var(--line-stark);
}
.mehr-inhalt a { color: var(--muted); text-decoration: none; }
.mehr-inhalt a:hover { color: var(--ink); text-decoration: underline; }

@media (max-width: 40rem) {
  .wrap { padding: 1.4rem 1.1rem 3rem; }
  .top { padding: 1rem 1.1rem .8rem; }
  nav { gap: .8rem; }
  .preview { height: 26rem; }
}
@media print {
  .top, nav, .filter, .noprint { display: none; }
  .wrap { padding: 0; max-width: none; }
  td, th { border-color: #bbb; }
  .code { font-size: 1.2rem; }
}
/* Classroom (Phase 7) */
.code-anzeige { font-size: 1.6rem; background: var(--panel); border: 1px solid var(--linie);
  border-radius: .5rem; padding: .6rem 1rem; display: inline-block; }
.code-anzeige code { font-size: 1.6rem; letter-spacing: .12em; }
form.inline { display: inline-block; margin-right: 1rem; }
.matrix td, .matrix th { min-width: 6rem; text-align: left; }
.matrix td.st-erledigt { background: #dcfce7; }
.matrix td.st-in_arbeit { background: #fef3c7; }
.matrix .quelle, .matrix .zahl { color: var(--muted); font-size: .8rem; }
"""


NAV = (("/lehrkraft/", "Übersicht"), ("/lehrkraft/codes", "Codes"),
       ("/lehrkraft/diagnose", "Selbstdiagnose"), ("/lehrkraft/feedback", "Feedback"),
       ("/lehrkraft/foerder", "Förderung"), ("/lehrkraft/loesungen", "Lösungen"),
       ("/lehrkraft/hervorheben", "Hervorheben"), ("/lehrkraft/vorschau", "Vorschau"))


def _klassen_query(klasse: str | None) -> str:
    return f"?klasse={klasse}" if re.fullmatch(r"klasse-[0-9]{2}", klasse or "") else ""


def _page(title: str, body: str, active: str = "", klasse: str | None = None) -> str:
    query = _klassen_query(klasse)
    # Kein Inline-<style>/<script>: die nginx-CSP (default-src 'self') würde es blocken.
    nav = "".join(
        f"<a href='{href}{query}'{' aria-current=\"page\"' if href == active else ''}>{html.escape(label)}</a>"
        for href, label in NAV)
    nav += ("<details class='mehr'><summary>Mehr</summary><div class='mehr-inhalt'>"
            f"<a href='/lehrkraft/2fa/einrichten{query}'>Zwei-Faktor</a>"
            f"<a href='/lehrkraft/export.csv{query}'>CSV-Export</a>"
            "</div></details>"
            "<form method='post' action='/lehrkraft/logout' class='logout-form'>"
            "<button type='submit'>Abmelden</button></form>")
    return ("<!doctype html><html lang='de'><head><meta charset='utf-8'>"
            "<meta name='referrer' content='same-origin'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{html.escape(title)}</title>"
            "<link rel='stylesheet' href='/lehrkraft.css'></head><body>"
            f"<header class='top'><a class='brand' href='/lehrkraft/{query}'>Online-Material <span>Lehrkraft</span></a>"
            f"<nav>{nav}</nav>"
            "</header><main class='wrap'>" + body + "</main></body></html>")


def stylesheet() -> Response:
    return Response(CSS, media_type="text/css")


def _webroot(app) -> str:
    return (app.state.settings and app.state.settings.webroot) or "/webroot"


def _klassen(app) -> list[str]:
    """Klassen mit veröffentlichtem Manifest im Webroot (für Filter und Vorschau)."""
    try:
        root = Path(_webroot(app))
        return sorted(p.name for p in root.iterdir()
                      if p.is_dir() and p.name.startswith("klasse-") and (p / "manifest.json").is_file())
    except OSError:
        return []


def _e(value) -> str:
    """Werte aus Client-Daten (Events, xAPI) immer escapen — sie kommen von den SuS-Geraeten."""
    return html.escape("" if value is None else str(value))


def _typ(kind: str) -> str:
    return "<span class='typ'>Klasse</span>" if kind == "klasse" else "<span class='typ'>einzeln</span>"


def _balken(wert: int, maxwert: int, laenge: int = 16) -> str:
    """Textbalken aus █ — kein Inline-Style (nginx-CSP default-src 'self' blockt style="")."""
    if not wert:
        return "<span class='muted'>·</span>"
    n = max(1, round(laenge * wert / maxwert)) if maxwert else laenge
    return f"<span class='balken'>{'█' * n}</span>"


def _klasse_wahl(app, request: Request) -> str:
    klassen = _klassen(app)
    gewaehlt = request.query_params.get("klasse") or ""
    if not gewaehlt:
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


def _leer(app, text: str, aktiv: str, klasse: str) -> HTMLResponse:
    name = _e(klassen_name(klasse)) + ': ' if klasse else ''
    return HTMLResponse(_page("Klasse", f"<h1>{_e(text)}</h1>" + _filter(app, aktiv, klasse)
                              + f"<div class='leer'><p>{name}Noch nichts veröffentlicht.</p></div>", aktiv, klasse))
