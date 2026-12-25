"""Offline-Provisionierung. Bestehende Datenbanken werden nie überschrieben."""

import argparse
import base64
import hashlib
import hmac
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import InvalidToken

from . import bereichskonten, codes, gruppen, kompetenztest_ergebnisse, materialkopien, rueckmeldungen
from .config import Settings
from .db import DB_NAME, connect

PRODUCTS = ('material', 'classroom', 'courses')
MATERIAL = ('codes', 'events', 'user_storage', 'xapi_statements', 'foerder', 'foerder_empfaenger',
            'loesung_freigabe', 'hervorhebung')
GRUPPENTABELLEN = (*gruppen.TABELLEN, *gruppen.UNTERRICHT, *gruppen.ABGABE_SYNC,
                   'classroom_lernstand5', 'classroom_lernstand5_auftraege', 'classroom_lernstand5_vergabe',
                   'classroom_lernstand5_aufbewahrung', 'classroom_lernstand5_verlauf',
                   'classroom_lernstand5_nachtest', 'classroom_lernstand5_mit_tageswerten',
                   'classroom_lernstand5_tageswerte')
CLASSROOM = ('classroom_lehrer', 'classroom_recovery', 'classroom_einladungen',
             'classroom_auftraege', 'classroom_pseudonyme', 'classroom_fortschritt',
             'classroom_runden', 'classroom_feedback', 'classroom_sessions',
             'player_attempts', 'player_events', 'kompetenztest_attempts',
             'classroom_plugins', 'classroom_views', 'classroom_view_access',
             *GRUPPENTABELLEN, *rueckmeldungen.TABELLEN,
             *bereichskonten.TABELLEN, *materialkopien.TABELLEN,
             *kompetenztest_ergebnisse.TABELLEN)
# Bekannte Anmeldeadressen verfallen und werden nie zwischen Instanzen übertragen.
FLUECHTIG = ('anmelde_herkunft',)
CLASSROOM_SETTING = "(key GLOB 'classroom_totp:*' OR key='classroom_totp_secret')"


def key_check(settings: Settings) -> str:
    return hmac.new(settings.seal_key, b'instance-v1\0' + settings.code_pepper.encode(),
                    hashlib.sha256).hexdigest()


def readonly(path: Path):
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)


def check_instance(settings: Settings) -> None:
    if settings.product == 'legacy':
        if any((settings.data_dir / f'{name}.sqlite3').exists() for name in PRODUCTS):
            raise RuntimeError('Getrenntes Datenverzeichnis benötigt OM_PRODUCT')
        return
    others = [DB_NAME, *(f'{name}.sqlite3' for name in PRODUCTS if name != settings.product)]
    if not settings.database.is_file() or any((settings.data_dir / name).exists() for name in others):
        raise RuntimeError('Separate Instanz fehlt oder enthält Altbestand; kein automatischer Neustart mit leerer DB')
    with closing(readonly(settings.database)) as database:
        rows = database.execute('SELECT product, material_key FROM instance_info').fetchall()
        if len(rows) != 1 or rows[0][0] != settings.product:
            raise RuntimeError('Falsche Produktdatenbank')
        if (settings.product == 'material' or rows[0][1] is not None) and not hmac.compare_digest(
                rows[0][1] or '', key_check(settings)):
            raise RuntimeError('Material-Schlüssel stimmen nicht mit der Migration überein')


def verify(database):
    if (database.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or
            database.execute('PRAGMA foreign_key_check').fetchone()):
        raise RuntimeError('Datenbankprüfung fehlgeschlagen')


def copy_rows(database, product, snapshot, *, include_settings=True):
    database.execute('ATTACH DATABASE ? AS alt', (str(snapshot),))
    tables = MATERIAL if product == 'material' else CLASSROOM
    if include_settings:
        tables = (*tables, 'teacher_settings')
    for table in tables:
        # Identifier doppelt quoten (Defense-in-Depth; table stammt aus festen Tupeln)
        columns = [row[1] for row in database.execute(f'PRAGMA main.table_info("{table}")')]
        old = [row[1] for row in database.execute(f'PRAGMA alt.table_info("{table}")')]
        if not old and table in ('classroom_runden', 'classroom_feedback', *GRUPPENTABELLEN, *rueckmeldungen.TABELLEN, *bereichskonten.TABELLEN,
                                 *kompetenztest_ergebnisse.TABELLEN):
            continue
        if set(columns) != set(old):
            raise RuntimeError(f'Abweichende Spalten: {table}')
        names = '","'.join(columns)
        condition = ''
        if table == 'teacher_settings':
            condition = ' WHERE ' + ('NOT ' if product == 'material' else '') + CLASSROOM_SETTING
        source = f'SELECT "{names}" FROM alt."{table}"{condition}'
        database.execute(f'INSERT INTO main."{table}" ("{names}") {source}')
        if database.execute(f'{source} EXCEPT SELECT "{names}" FROM main."{table}"').fetchone():
            raise RuntimeError(f'Unvollständige Übernahme: {table}')


def prepare(snapshot, settings):
    with closing(readonly(settings.database)) as source, closing(sqlite3.connect(snapshot)) as target:
        verify(source)
        tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'codes' not in tables or tables - {*MATERIAL, *CLASSROOM, *FLUECHTIG, 'teacher_settings', 'sqlite_sequence'}:
            raise RuntimeError('Unbekannter Datenbestand; erst Zuordnung prüfen')
        if 'teacher_settings' in tables and source.execute(
                f"SELECT 1 FROM teacher_settings WHERE key IS NULL OR (key != 'totp_secret' AND NOT {CLASSROOM_SETTING})"
        ).fetchone():
            raise RuntimeError('Unbekannte Kontoeinstellungen; erst Zuordnung prüfen')
        source.backup(target)
    with closing(connect(snapshot)) as database:
        verify(database)
        for digest, encrypted in database.execute('SELECT hash,lti_code_enc FROM codes WHERE lti_code_enc IS NOT NULL'):
            plain = codes.open_code(encrypted, settings.seal_key)
            if not hmac.compare_digest(digest, codes.hash_code(plain, settings.code_pepper)):
                raise RuntimeError('Material-Code lässt sich nicht verifizieren')


def _plugin_tokens(database, source_key: bytes, target_key: bytes) -> None:
    """Vor der Veröffentlichung alle Tokens prüfen und bei Schlüsselwechsel umschlüsseln."""
    for row_id, encrypted in database.execute(
            'SELECT id, token_enc FROM classroom_plugins').fetchall():
        try:
            token = codes.open_code(encrypted, source_key)
        except InvalidToken:
            raise RuntimeError('Plugin-Zugangsdaten mit Quellschlüssel nicht lesbar') from None
        if source_key != target_key:
            encrypted = codes.seal_code(token, target_key)
            database.execute('UPDATE classroom_plugins SET token_enc=? WHERE id=?',
                             (encrypted, row_id))
        if not token or codes.open_code(encrypted, target_key) != token:
            raise RuntimeError('Plugin-Zugangsdaten nicht verifizierbar')


def provision(settings: Settings, destination: Path, *, split: bool,
              classroom_key: bytes | None = None) -> None:
    if classroom_key is not None and (not split or not classroom_key):
        raise ValueError('Ein nicht leerer Classroom-Zielschlüssel ist nur bei split zulässig')
    if split != (settings.product == 'legacy'):
        raise ValueError('split nur im Altbetrieb, init nur für explizite Produkte')
    if destination.resolve().is_relative_to(settings.data_dir.resolve()):
        raise ValueError('Ziel muss außerhalb des laufenden Datenverzeichnisses liegen')
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    with TemporaryDirectory(dir=destination) as temporary:
        staging = Path(temporary)
        snapshot = staging / DB_NAME
        if split:
            prepare(snapshot, settings)
        for product in PRODUCTS if split else (settings.product,):
            folder = staging / product
            folder.mkdir(mode=0o700)
            path = folder / f'{product}.sqlite3'
            path.touch(mode=0o600)
            with closing(connect(path)) as database, database:
                database.execute('CREATE TABLE instance_info(product TEXT PRIMARY KEY, material_key TEXT)')
                database.execute('INSERT INTO instance_info VALUES (?,?)',
                                 (product, key_check(settings) if product == 'material' else None))
                if split and product != 'courses':
                    copy_rows(database, product, snapshot)
                    if product == 'classroom':
                        _plugin_tokens(database, settings.seal_key, classroom_key or settings.seal_key)
                verify(database)
        for product in PRODUCTS if split else (settings.product,):
            (staging / product).rename(destination / product)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['split', 'init'])
    parser.add_argument('destination', type=Path)
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--classroom-pepper-file', type=Path)
    target.add_argument('--classroom-state-key-file', type=Path)
    arguments = parser.parse_args()
    key = None
    if arguments.classroom_state_key_file:
        key = base64.b64decode(arguments.classroom_state_key_file.read_bytes().strip(), validate=True)
    elif arguments.classroom_pepper_file:
        key = arguments.classroom_pepper_file.read_bytes().strip()
    provision(Settings.from_env(), arguments.destination, split=arguments.action == 'split',
              classroom_key=key)
