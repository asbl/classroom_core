import html
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median, quantiles

from .stats import SCHULZEIT


def material_export(db, webroot, klasse=None):
    from . import feedback
    from .catalog.schema_v1 import stunden_id
    from .stats import err_codes, load_manifest, lokalzeit, manifest_index, num

    gruppen = {}
    stimmen = []
    for (name,) in db.execute('SELECT DISTINCT klasse FROM codes WHERE revoked=0'):
        if klasse and name != klasse:
            continue
        manifest = load_manifest(webroot, name)
        index = manifest_index(manifest)
        je_blatt = {}
        for material in feedback.auswertung(db, name, manifest)['materialien']:
            if material['pdf']:
                stimmen.append({'klasse': name, 'stunde': material['stunde'], 'material': material['material'],
                                **bewertung(material['hilfreich'], material['nicht_hilfreich'])})
                je_blatt[material['stunde'], material['material']] = stimmen[-1]
            elif material['uebung']:
                stimmen.append({'klasse': name, 'stunde': material['stunde'], 'set_id': material['material'],
                                **bewertung(material['hilfreich'], material['nicht_hilfreich'])})
        zuordnung = {}
        for stunde_meta in (manifest or {}).get('stunden', []):
            kennung = stunden_id(stunde_meta)
            blaetter = defaultdict(list)
            for blatt in stunde_meta.get('material') or []:
                if blatt.get('titel') and blatt.get('kind') not in ('loesung', 'presentation'):
                    blaetter[blatt['titel']].append(blatt.get('name'))
            for uebung in stunde_meta.get('uebungen') or []:
                treffer = blaetter.get(uebung.get('gruppe'), [])
                if len(treffer) == 1 and (kennung, treffer[0]) in je_blatt:
                    zuordnung[kennung, uebung['set']] = je_blatt[kennung, treffer[0]]
        for stunde, nummer, version, zeit, daten in db.execute(
                'SELECT stunde,set_id,version,ts,data FROM events JOIN codes ON codes.id=events.code_id '
                "WHERE codes.revoked=0 AND codes.klasse=? AND events.type='task'", (name,)):
            meta = index.get((stunde or '', nummer), {})
            sid = meta.get('stunde', stunde or '')
            key = name, sid, nummer, version or ''
            try:
                werte = json.loads(daten)
            except ValueError:
                continue
            if not isinstance(werte, dict) or not nummer:
                continue
            if key not in gruppen:
                gruppe = gruppe_fuer({'klasse': name, 'stunde': sid, 'set': nummer, 'v': version})
                gruppe.update(titel=meta.get('titel', nummer), zeitbasis='Aufgabe', wiederholungen=0,
                              event_art='task', aufgaben_art='task_events')
                for feld in ('codes', 'erledigt', 'runden'):
                    del gruppe[feld]
                if (sid, nummer) in zuordnung:
                    gruppe['feedback'] = zuordnung[sid, nummer]
                gruppen[key] = gruppe
            gruppe = gruppen[key]
            tag = lokalzeit(zeit, '%Y-%m-%d')
            gruppe['n'] += 1
            gruppe['wiederholungen'] += int(werte.get('rep') == 1)
            feld = 'okHint' if num(werte.get('hint')) else 'ok0'
            feld = feld if werte.get('ok') == 1 else 'wrong'
            gruppe[feld] += 1
            tageswerte(gruppe, tag, feld == 'ok0', feld == 'okHint', feld == 'wrong')
            gruppe['fehler'].update(err_codes(werte))
            dauer = num(werte.get('ms'))
            if dauer:
                gruppe['ms'] += dauer
                gruppe['zeit_n'] += 1
                gruppe['zeiten'].append(dauer)
    return {'versionen': [kennzahlen(gruppe) for gruppe in gruppen.values()], 'feedback': stimmen}


def material_statistik(db, reader, klasse=None):
    """Codebasierte Materialstatistik mit getrennten Task- und Rundengruppen."""
    from .stats import fehler_hotspots, nutzungs_stats, round_overview, set_overview

    sql = 'SELECT DISTINCT klasse FROM codes WHERE revoked=0'
    params: list = []
    if klasse:
        sql += ' AND klasse=?'
        params.append(klasse)
    klassen = sorted(row[0] for row in db.execute(sql, params))
    pro_set = set_overview(db, reader, klasse)
    pro_set.extend(round_overview(db, reader, klasse))
    return {'klassen': klassen, 'nutzung': nutzungs_stats(db, klasse),
            'pro_set': pro_set, 'hotspots': fehler_hotspots(db, klasse),
            **material_export(db, reader, klasse)}


def bewertung(positiv, negativ):
    gesamt = positiv + negativ
    return {'hilfreich': positiv, 'nicht_hilfreich': negativ, 'gesamt': gesamt,
            'negativquote': round(negativ / gesamt, 4) if gesamt >= 3 else None}


def tageswerte(gruppe, tag, selbst, hilfe, falsch):
    werte = gruppe.setdefault('pro_tag', {}).setdefault(tag, {'ok0': 0, 'okHint': 0, 'wrong': 0})
    werte['ok0'] += selbst
    werte['okHint'] += hilfe
    werte['wrong'] += falsch


def kennzahlen(gruppe):
    anzahl = gruppe['n']
    zeiten = gruppe.pop('zeiten')
    gruppe['fehler'] = gruppe['fehler'].most_common(8)
    gruppe['median_ms'] = median(zeiten) if len(zeiten) >= 3 else None
    gruppe['quartile_ms'] = quantiles(zeiten, method='inclusive') if len(zeiten) >= 4 else None
    for feld in ('ok0', 'okHint', 'wrong'):
        gruppe[feld + '_quote'] = round(gruppe[feld] / anzahl, 4) if anzahl >= 3 else None
    return gruppe


def gruppe_fuer(position):
    return {'klasse': position.get('klasse', ''), 'stunde': position.get('stunde', ''),
            'set_id': position.get('set', ''), 'version': position.get('v') or '',
            'n': 0, 'ms': 0, 'zeit_n': 0, 'zeiten': [], 'ok0': 0, 'okHint': 0, 'wrong': 0,
            'fehler': Counter(), 'erledigt': 0, 'codes': 0, 'runden': 0}


def auftragsdaten(db):
    """Runden und Fortschritt aller Aufträge in zwei Abfragen für gebündelte Auswertungen."""
    runden = defaultdict(list)
    for auftrag_id, pid, pos, zeit, daten in db.execute(
            'SELECT p.auftrag_id,r.pseudonym_id,r.pos,r.erstellt,r.daten FROM classroom_runden r '
            'JOIN classroom_pseudonyme p ON p.id=r.pseudonym_id ORDER BY r.id'):
        runden[auftrag_id].append((pid, pos, zeit, daten))
    fortschritt = defaultdict(list)
    for auftrag_id, pos, status, wert, kommentar, grund in db.execute(
            'SELECT p.auftrag_id,f.pos,f.status,fb.wert,fb.kommentar,fb.grund FROM classroom_fortschritt f '
            'JOIN classroom_pseudonyme p ON p.id=f.pseudonym_id '
            'LEFT JOIN classroom_feedback fb USING(pseudonym_id,pos)'):
        fortschritt[auftrag_id].append((pos, status, wert, kommentar, grund))
    return runden, fortschritt


def auftragsgruppen(db, auftrag_id, positionen, lokal=False, *, runden=None, fortschritt=None):
    gruppen = [gruppe_fuer(position) for position in positionen]
    stimmen = [Counter() for position in positionen]
    verlauf = defaultdict(list)
    if runden is None:
        runden = db.execute(
            'SELECT pseudonym_id,pos,erstellt,daten FROM classroom_runden r JOIN classroom_pseudonyme p '
            'ON p.id=r.pseudonym_id WHERE p.auftrag_id=? ORDER BY r.id', (auftrag_id,))
    for pid, pos, zeit, daten in runden:
        werte = json.loads(daten)
        gruppe = gruppen[pos]
        anzahl = werte['bearbeitet']
        gruppe['runden'] += 1
        gruppe['wiederholungen'] = gruppe.get('wiederholungen', 0) + werte.get('wiederholungen', 0)
        gruppe['n'] += anzahl
        gruppe['ok0'] += werte['selbst']
        gruppe['okHint'] += werte['geloest'] - werte['selbst']
        gruppe['wrong'] += werte['falsch']
        gruppe['fehler'].update(werte.get('fehler', {}))
        if anzahl and werte.get('ms'):
            gruppe['ms'] += werte['ms']
            gruppe['zeit_n'] += anzahl
            gruppe['zeiten'].append(werte['ms'] / anzahl)
        tag = datetime.fromisoformat(zeit).astimezone(SCHULZEIT).date().isoformat()
        tageswerte(gruppe, tag, werte['selbst'], werte['geloest'] - werte['selbst'], werte['falsch'])
        if anzahl:
            verlauf[pid, pos].append(werte['selbst'] / anzahl)
    if fortschritt is None:
        fortschritt = db.execute(
            'SELECT pos,status,wert,kommentar,grund FROM classroom_fortschritt f JOIN classroom_pseudonyme p '
            'ON p.id=f.pseudonym_id LEFT JOIN classroom_feedback USING(pseudonym_id,pos) '
            'WHERE p.auftrag_id=?', (auftrag_id,))
    for pos, status, wert, kommentar, grund in fortschritt:
        gruppe = gruppen[pos]
        gruppe['erledigt'] += int(status == 'erledigt')
        gruppe['codes'] += int(status != 'offen')
        if wert:
            stimmen[pos][wert] += 1
        if lokal and grund:
            gruppe.setdefault('gruende', Counter())[grund] += 1
        if lokal and kommentar:
            gruppe.setdefault('kommentare', []).append(kommentar)
    for pos, gruppe in enumerate(gruppen):
        gruppe['einsatz'] = f'{auftrag_id}:{pos}'
        gruppe['titel'] = positionen[pos]['titel'] if lokal else gruppe['set_id']
        gruppe['feedback'] = bewertung(stimmen[pos]['hilfreich'], stimmen[pos]['nicht-hilfreich'])
        gruppe['zeitbasis'] = 'Rundenmittel je Aufgabe'
        if lokal:
            gruppe.setdefault('gruende', Counter())
            gruppe['fehler_alle'] = Counter(gruppe['fehler'])
        gruppe['event_art'] = 'round'
        gruppe['aufgaben_art'] = 'aus_runden'
        paare = [reihe for (_, index), reihe in verlauf.items() if index == pos and len(reihe) > 1]
        gruppe['vergleich_n'] = len(paare)
        gruppe['entwicklung_pp'] = (round(100 * sum(reihe[-1] - reihe[0] for reihe in paare) / len(paare), 1)
                                     if len(paare) >= 3 else None)
        kennzahlen(gruppe)
    return gruppen


def classroom_export(db):
    gruppen = []
    tage = Counter()
    fehler = Counter()
    auftraege = db.execute('SELECT id,positionen,created FROM classroom_auftraege ORDER BY id').fetchall()
    runden, fortschritt = auftragsdaten(db) if auftraege else ({}, {})
    for nummer, daten, erstellt in auftraege:
        for gruppe in auftragsgruppen(db, nummer, json.loads(daten), runden=runden.get(nummer, ()),
                                      fortschritt=fortschritt.get(nummer, ())):
            if not (gruppe['runden'] or gruppe['feedback']['gesamt'] or gruppe['codes']):
                continue
            gruppe['einsatz'] = hashlib.sha256(f"{erstellt}:{gruppe['einsatz']}".encode()).hexdigest()[:20]
            gruppen.append(gruppe)
            tage.update({tag: sum(werte.values()) for tag, werte in gruppe.get('pro_tag', {}).items()})
            fehler.update(dict(gruppe['fehler']))
    heute = datetime.now(SCHULZEIT).date()
    daten = [(heute - timedelta(days=offset)).isoformat() for offset in reversed(range(14))]
    aktive = db.execute('SELECT count(DISTINCT pseudonym_id) FROM classroom_runden WHERE erstellt>=?',
                        ((datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec='seconds'),)).fetchone()[0]
    runden_tage = Counter()
    for (zeit,) in db.execute('SELECT erstellt FROM classroom_runden'):
        try:
            tag = datetime.fromisoformat(zeit).astimezone(SCHULZEIT).date().isoformat()
        except ValueError:
            continue
        runden_tage[tag] += 1
    return {'klassen': sorted({gruppe['klasse'] for gruppe in gruppen}), 'pro_set': gruppen,
            'feedback': [{key: gruppe[key] for key in ('klasse', 'stunde', 'set_id', 'einsatz', 'version')}
                         | gruppe['feedback'] for gruppe in gruppen if gruppe['feedback']['gesamt']],
            'hotspots': fehler.most_common(8),
            'nutzung': {'codes': db.execute('SELECT count(*) FROM classroom_pseudonyme').fetchone()[0],
                        'aktive_7d': aktive, 'logins': None, 'sessions': None,
                        'runden': sum(runden_tage.values()), 'aufgaben': sum(tage.values()),
                        'ok0': sum(gruppe['ok0'] for gruppe in gruppen),
                        'code_art': 'pseudonyme', 'aktivitaet': 'runden',
                        'aufgaben_art': 'aus_runden',
                        'pro_tag': [{'datum': tag, 'aufgaben': tage[tag], 'logins': None,
                                     'runden': runden_tage[tag]} for tag in daten]}}


def matrix_html(titel, zeilen):
    if not titel or not zeilen:
        return ''
    kopf = ''.join(f'<th>{html.escape(name)}</th>' for name in titel)
    inhalt = []
    for name, werte in zeilen:
        zellen = []
        for wert in werte:
            text = '—'
            if wert and wert['n']:
                text = f"{wert['ok0']}/{wert['n']}"
                if 'erste' in wert and wert['runden'] > 1:
                    text += f" · {wert['erste']:.0%} → {wert['letzte']:.0%}"
            zellen.append(f'<td>{text}</td>')
        inhalt.append(f'<tr><th>{html.escape(name)}</th>{"".join(zellen)}</tr>')
    return ('<details><summary>Kompetenzmatrix nach Übung</summary>'
            '<p>Ohne Hilfe richtig / bearbeitet · bei mehreren Runden: erste → letzte. '
            'Ein Strich bedeutet keine Messung. Übungen sind Anhaltspunkte, keine Kompetenznachweise.</p>'
            '<div class="tablewrap"><table><tr><th>Kennung</th>' + kopf + '</tr>' + ''.join(inhalt)
            + '</table></div></details>')


def auftragsmatrix_html(db, auftrag_id, positionen):
    zeilen = {}
    for pid, name, quelle, pos, daten in db.execute(
            'SELECT p.id,p.pseudonym,p.quelle,r.pos,r.daten FROM classroom_pseudonyme p '
            'LEFT JOIN classroom_runden r ON r.pseudonym_id=p.id WHERE p.auftrag_id=? ORDER BY p.id,r.id',
            (auftrag_id,)):
        if pid not in zeilen:
            zeilen[pid] = (f'{name} · {quelle}', [Counter() for position in positionen])
        if daten:
            werte = json.loads(daten)
            if not werte['bearbeitet']:
                continue
            zelle = zeilen[pid][1][pos]
            zelle['runden'] += 1
            zelle['ok0'] += werte['selbst']
            zelle['n'] += werte['bearbeitet']
            zelle['letzte'] = werte['selbst'] / werte['bearbeitet']
            zelle.setdefault('erste', zelle['letzte'])
    return matrix_html([position['titel'] for position in positionen], list(zeilen.values()))


def analyse_html(gruppen):
    from .feedback import GRUENDE

    def quote(wert):
        return '—' if wert is None else f'{wert:.0%}'

    zeilen = []
    for gruppe in gruppen:
        feedback = gruppe.get('feedback', {})
        hinweise = []
        if (feedback.get('negativquote') or 0) >= 0.33:
            hinweise.append('Feedback prüfen')
        if (gruppe['wrong_quote'] or 0) >= 0.3:
            hinweise.append('Fehler besprechen')
        if (gruppe['okHint_quote'] or 0) >= 0.3:
            hinweise.append('Hilfebedarf prüfen')
        stimmen = (f"{feedback['nicht_hilfreich']} / {feedback['gesamt']} · {quote(feedback['negativquote'])}"
                   if feedback.get('gesamt') else '—')
        zeit = gruppe['median_ms']
        trend = gruppe.get('entwicklung_pp')
        wiederholt = gruppe.get('wiederholungen', 0)
        wiederholquote = quote(wiederholt / gruppe['n']) if gruppe['n'] >= 3 else '—'
        felder = [gruppe['titel'], gruppe['version'] or '—', gruppe['n'], wiederholquote,
                  *[quote(gruppe[key + '_quote']) for key in ('ok0', 'okHint', 'wrong')],
                  f'{zeit / 1000:.1f} s' if zeit else '—', f'{trend:+.1f} PP' if trend is not None else '—',
                  stimmen, ', '.join(f"{typ} ({zahl}; {100 * zahl / gruppe['n']:.1f} je 100)"
                                     for typ, zahl in gruppe['fehler'][:3] if gruppe['n']),
                  ' · '.join(hinweise + [f'{GRUENDE[g]}: {n}' for g, n in gruppe.get('gruende', {}).items() if g in GRUENDE]
                             + gruppe.get('kommentare', []))]
        zeilen.append('<tr>' + ''.join(f'<td>{html.escape(str(wert))}</td>' for wert in felder) + '</tr>')
    return ('<h2>Übungsanalyse</h2><p>Quoten und Median ab drei Beobachtungen. Entwicklung: '
            'erste bis letzte Runde ohne Hilfe, ab drei vergleichbaren Teilnahmen, in Prozentpunkten. '
            'Hinweise sind Prüfanlässe, keine Leistungsbewertung.</p><div class="tablewrap"><table><tr>'
            '<th>Übung</th><th>Version</th><th>Aufgaben</th><th>Wiederholt</th><th>Ohne Hilfe</th><th>Mit Hilfe</th>'
            '<th>Falsch</th><th>Median</th><th>Entwicklung</th><th>Nicht hilfreich / gesamt</th>'
            '<th>Häufige Fehler</th><th>Hinweise und Kommentare</th></tr>' + ''.join(zeilen) + '</table></div>')
