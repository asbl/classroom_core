from contextlib import closing
from types import SimpleNamespace

import pytest

from classroom_core import codes
from classroom_core.db import connect
from classroom_core.material_import import _rekey


def test_nur_gesperrter_hash_darf_beim_pepperwechsel_bleiben(tmp_path):
    old = SimpleNamespace(code_pepper="old", seal_key=b"original")
    new = SimpleNamespace(code_pepper="new", seal_key=b"target")
    with closing(connect(tmp_path / "copy.sqlite3")) as db:
        fields = dict(klasse="klasse-05", lerngruppe="A", pepper=old.code_pepper, expires="2099-12-31")
        legacy = codes.create_code(db, **fields)
        active = codes.create_code(db, **fields, seal_key=old.seal_key)
        with pytest.raises(RuntimeError, match="Codes ohne"), db:
            _rekey(db, old, new, confirmed=True)
        assert codes.verify_code(db, active, old.code_pepper)
        with db:
            db.execute("UPDATE codes SET revoked=1 WHERE id=1")
            assert _rekey(db, old, new, confirmed=False) == (1, 0, 1)
        assert db.execute("SELECT id, revoked, lti_code_enc FROM codes WHERE id=1").fetchone() == (1, 1, None)
        assert not codes.verify_code(db, legacy, old.code_pepper)
        assert not codes.verify_code(db, legacy, new.code_pepper)
        assert codes.verify_code(db, active, new.code_pepper)["id"] == 2
