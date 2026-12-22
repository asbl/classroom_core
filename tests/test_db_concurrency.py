import threading

from cryptography.fernet import Fernet

from classroom_core import plugins
from classroom_core.config import Settings
from classroom_core.db import connect


def test_parallele_transaktionen_werden_nicht_vermischt(tmp_path):
    database = connect(tmp_path / "concurrency.sqlite3")
    settings = Settings(
        data_dir=tmp_path,
        webroot=tmp_path,
        base_url="https://classroom.example.org",
        code_pepper="pepper",
        teacher_password_hash="hash",
        publish_key="publish",
        lti_state_key=Fernet.generate_key(),
        lti_tool_key_pem="",
        lti_tool_kid="test",
        lti_salt_current="salt",
    )
    manifest = plugins.Manifest.model_validate({
        "protocol": "classroom.plugin/1",
        "id": "probe",
        "name": "Probe",
        "version": "1",
        "api_base": "https://plugin.example.org/api",
        "join_url": "https://plugin.example.org/",
    })
    inserted = threading.Event()
    release = threading.Event()
    plugin_started = threading.Event()
    plugin_done = threading.Event()
    errors = []

    def code_writer():
        try:
            with database:
                database.execute(
                    "INSERT INTO codes(hash, label, klasse, lerngruppe, created, expires, kind) "
                    "VALUES ('code-hash', 'CODE-****', 'klasse-01', 'A', '2026-01-01', '2099-01-01', 'einzeln')"
                )
                inserted.set()
                release.wait(5)
        except Exception as error:
            errors.append(("code", error))

    def plugin_writer():
        plugin_started.set()
        try:
            plugins.installieren(
                database, settings, manifest, "https://plugin.example.org/manifest", "token", None
            )
        except Exception as error:
            errors.append(("plugin", error))
        finally:
            plugin_done.set()

    code_thread = threading.Thread(target=code_writer)
    plugin_thread = threading.Thread(target=plugin_writer)
    try:
        code_thread.start()
        assert inserted.wait(5)
        plugin_thread.start()
        assert plugin_started.wait(5)
        # Ohne Transaktionssperre committet der Plugin-Schreiber hier auch den Code-Insert.
        assert not plugin_done.wait(0.1), "Parallele Transaktion wurde vorzeitig committed"
    finally:
        release.set()
        code_thread.join(5)
        plugin_thread.join(5)
        database.close()

    assert not code_thread.is_alive()
    assert not plugin_thread.is_alive()
    assert errors == []
