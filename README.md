# classroom_core

Python-Bibliothek für eigenständig betriebene Lernanwendungen. Kein zentraler
Dienst. Jede Anwendung hält ihre eigenen Codes, Konten, Lernstände und Schlüssel.
Python ab 3.12. Lizenz: Apache-2.0.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest
```

## Einbinden

```python
from fastapi import FastAPI
from classroom_core.config import Settings
from classroom_core.routes import register_learning_routes
from classroom_core.runtime import learning_lifespan

app = FastAPI(lifespan=learning_lifespan)
app.state.settings = Settings.from_env()
register_learning_routes(app)
```

`register_learning_routes` ergänzt die Codeverwaltung (`/api/admin/codes`),
Lehrkraftansicht (`/lehrkraft/`), Events, xAPI und UserStorage. Nur in einer
Anwendung mit vertrauenswürdigem Proxy, HTTPS und eigenen Secrets aktivieren.
Hinter einem Proxy, der `X-Real-IP` garantiert überschreibt, zusätzlich
`OM_TRUST_PROXY=1` setzen — nur dann wird der Header für Rate-Limits vertraut
(sonst zählt die direkte Peer-Adresse, damit der Header nicht täuschen kann).
Die Lehrkraft-Routen sind per Origin-Check (CSRF) und Security-Headern gehärtet;
LTI-Starts sind über single-use Nonces gegen Replay geschützt.
Alternativ die Module `codes`, `stats`, `classroom_basis` und `diagnose` direkt
nutzen. `lti.register_lti` ist optional. Ein Prozess pro SQLite-Datenbank.

`OM_PRODUCT` auf `material`, `classroom` oder `courses` setzen, dazu `OM_BASE_URL`,
`OM_WEBROOT`, `OM_DATA_DIR` und eigene `CODE_PEPPER_FILE`, `PUBLISH_KEY_FILE`,
`TEACHER_PASSWORD_HASH_FILE` (bcrypt). Für eine **neue** Instanz einmalig
`python -m classroom_core.instances init NEUES_ZIEL` ausführen; danach `OM_DATA_DIR`
auf `NEUES_ZIEL/<produkt>` setzen. Bestehende Datenbanken nicht initialisieren.
`legacy` und `split` sind ausschließlich für die Migration eines kompatiblen
Altbestands gedacht. Vor Änderungen Backup und Wiederherstellung testen.
`python -m classroom_core.backup ZIEL` sichert nur die konfigurierte Instanz.

Beim ersten Öffnen mit `db.connect` werden neue und bisher unversionierte
Datenbanken automatisch auf den aktuellen Schema-Stand gebracht. Alle ausstehenden Migrationen
laufen in einer Transaktion mit Fremdschlüsselprüfung. Bei Fehlern wird die
Transaktion zurückgerollt. Neuere, unbekannte Versionen werden abgelehnt.
Vor einem Update eine Sicherung erstellen und die Wiederherstellung prüfen.
`PRAGMA user_version` nicht manuell ändern. Neue Schritte in `db.MIGRATIONS`
anhängen, ohne eigene Commits oder `executescript` zu verwenden.

GitHub Actions testet bei Push und Pull Request das installierte Paket mit
Python 3.12 bis 3.14. Die Tests verwenden temporäre Instanzen für alle drei Produkte.

Persönliche Codes speichern Lernstände serverseitig. Gemeinsame Klassencodes
geben keinen Zugriff auf individuellen UserStorage. Die Anwendung verwaltet
lokale Stände selbst. Ablaufbereinigung läuft beim Start und alle sechs Stunden.
Keine realen Daten, Zugangscodes oder Konfigurationsdateien in Issues oder Tests.
