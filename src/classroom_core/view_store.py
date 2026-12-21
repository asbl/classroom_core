"""Eigentümerbezogene Views mit eigener Release-Auswahl."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from .view_rules import ViewRules
from .catalog.release import RELEASE_ID_RE, SCOPE_RE

MAX_VIEW_NAME = 120
KINDS = frozenset({"material", "course"})
_FELDER = "id, lehrer_id, kind, name, scope, release_id, created, updated, public_id, revision, rules, follow_release"


class ViewError(ValueError):
    """Eine View-Angabe ist ungültig oder der Scope bereits vergeben."""


@dataclass(frozen=True)
class ClassroomView:
    id: int
    owner_id: int
    kind: str
    name: str
    scope: str
    release_id: str
    created: str
    updated: str
    public_id: str | None
    revision: int
    rules: ViewRules = ViewRules()
    follow_release: bool = False

    @property
    def selected_release(self):
        return None if self.follow_release else self.release_id


def _jetzt() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _kind(value: str) -> str:
    if value not in KINDS:
        raise ViewError("Unbekannte View-Art.")
    return value


def _name(value: str) -> str:
    if not isinstance(value, str):
        raise ViewError("Name fehlt.")
    name = value.strip()
    if not name or len(name) > MAX_VIEW_NAME:
        raise ViewError(f"Name muss 1 bis {MAX_VIEW_NAME} Zeichen haben.")
    return name


def _scope(value: str) -> str:
    if not isinstance(value, str) or not SCOPE_RE.fullmatch(value):
        raise ViewError("Scope fehlt oder ist ungültig.")
    return value


def _release(value: str) -> str:
    if not isinstance(value, str) or not RELEASE_ID_RE.fullmatch(value):
        raise ViewError("Release-ID ist ungültig.")
    return value


def _view(row: tuple | None) -> ClassroomView | None:
    return ClassroomView(*row[:-2], ViewRules.model_validate_json(row[-2]), bool(row[-1])) if row else None


def create_view(db: sqlite3.Connection, *, owner_id: int, kind: str, name: str, scope: str,
                release_id: str) -> ClassroomView:
    kind = _kind(kind)
    name = _name(name)
    scope = _scope(scope)
    release_id = _release(release_id)
    if not permitted(db, owner_id, kind, scope, "manage"):
        raise ViewError("Keine Berechtigung für diesen Bereich.")
    jetzt = _jetzt()
    try:
        with db:
            cursor = db.execute(
                "INSERT INTO classroom_views(lehrer_id, kind, name, scope, release_id, created, updated)"
                " VALUES (?,?,?,?,?,?,?)",
                (owner_id, kind, name, scope, release_id, jetzt, jetzt),
            )
    except sqlite3.IntegrityError as error:
        raise ViewError("Für diesen Scope existiert bereits eine View.") from error
    view = get_view(db, cursor.lastrowid, kind=kind, owner_id=owner_id)
    assert view is not None
    return view


def get_view(db: sqlite3.Connection, view_id: int, *, kind: str | None = None,
             owner_id: int | None = None) -> ClassroomView | None:
    sql = f"SELECT {_FELDER} FROM classroom_views WHERE id=?"
    params: list[object] = [view_id]
    if kind is not None:
        sql += " AND kind=?"
        params.append(_kind(kind))
    if owner_id is not None:
        sql += " AND lehrer_id=?"
        params.append(owner_id)
    return _view(db.execute(sql, params).fetchone())


def list_views(db: sqlite3.Connection, *, owner_id: int, kind: str) -> list[ClassroomView]:
    kind = _kind(kind)
    rows = db.execute(
        f"SELECT {_FELDER} FROM classroom_views WHERE lehrer_id=? AND kind=? ORDER BY name, id",
        (owner_id, kind),
    ).fetchall()
    return [_view(row) for row in rows]


def _can_manage(db, view_id, owner_id):
    view = get_view(db, view_id, owner_id=owner_id)
    return view is not None and permitted(db, owner_id, view.kind, view.scope, "manage")


def rename_view(db: sqlite3.Connection, *, view_id: int, owner_id: int, revision: int, name: str) -> ClassroomView | None:
    name = _name(name)
    if not _can_manage(db, view_id, owner_id):
        return None
    with db:
        cursor = db.execute(
            "UPDATE classroom_views SET name=?, updated=?, revision=revision+1 WHERE id=? AND lehrer_id=? AND revision=?",
            (name, _jetzt(), view_id, owner_id, revision),
        )
    if not cursor.rowcount:
        return None
    return get_view(db, view_id, owner_id=owner_id)


def set_view_release(db: sqlite3.Connection, *, view_id: int, owner_id: int,
                     revision: int, release_id: str, follow: bool = False) -> ClassroomView | None:
    release_id = _release(release_id)
    if not _can_manage(db, view_id, owner_id):
        return None
    with db:
        cursor = db.execute(
            "UPDATE classroom_views SET release_id=?, follow_release=?, updated=?, revision=revision+1 WHERE id=? AND lehrer_id=? AND revision=?",
            (release_id, follow, _jetzt(), view_id, owner_id, revision),
        )
    if not cursor.rowcount:
        return None
    return get_view(db, view_id, owner_id=owner_id)


def delete_view(db: sqlite3.Connection, *, view_id: int, owner_id: int, revision: int) -> bool:
    if not _can_manage(db, view_id, owner_id):
        return False
    with db:
        cursor = db.execute("DELETE FROM classroom_views WHERE id=? AND lehrer_id=? AND revision=?",
                            (view_id, owner_id, revision))
    return cursor.rowcount == 1


PERMISSIONS = ("none", "read", "manage", "publish")


def is_admin(db, owner_id):
    return bool(db.execute("SELECT 1 FROM classroom_lehrer WHERE id=? AND aktiv=1 AND rolle='admin'",
                           (owner_id,)).fetchone())


def permitted(db, owner_id, kind, scope, required):
    row = db.execute("""SELECT CASE WHEN l.rolle='admin' THEN 'publish' ELSE a.permission END
        FROM classroom_lehrer l LEFT JOIN classroom_view_access a
        ON a.lehrer_id=l.id AND a.kind=? AND a.scope=?
        WHERE l.id=? AND l.aktiv=1 AND l.rolle IN ('admin','lehrer')""",
        (kind, scope, owner_id)).fetchone()
    return bool(row and row[0] and PERMISSIONS.index(row[0]) >= PERMISSIONS.index(required))


def grant_access(db, admin_id, username, kind, scope, permission):
    if not is_admin(db, admin_id) or permission not in PERMISSIONS:
        raise ViewError("Ungültige Berechtigung.")
    key = (_kind(kind), _scope(scope))
    row = db.execute("SELECT id FROM classroom_lehrer WHERE username=? AND rolle='lehrer'",
                     (username,)).fetchone()
    if not row:
        raise ViewError("Lehrkraft nicht gefunden.")
    params = (row[0], *key)
    with db:
        if permission == "none":
            db.execute("DELETE FROM classroom_view_access WHERE lehrer_id=? AND kind=? AND scope=?", params)
        else:
            db.execute("""INSERT INTO classroom_view_access(lehrer_id, kind, scope, permission)
                VALUES (?,?,?,?) ON CONFLICT(lehrer_id, kind, scope)
                DO UPDATE SET permission=excluded.permission""", (*params, permission))
        db.execute("""UPDATE classroom_views SET public_id=CASE WHEN ?='publish' THEN public_id END,
            updated=?, revision=revision+1 WHERE lehrer_id=? AND kind=? AND scope=?""",
            (permission, _jetzt(), *params))


def set_public(db, view, publish):
    if not permitted(db, view.owner_id, view.kind, view.scope, "publish" if publish else "manage"):
        raise ViewError("Berechtigung fehlt.")
    with db:
        value = "coalesce(public_id, ?)" if publish else "NULL"
        params = (str(uuid4()),) if publish else ()
        result = db.execute(f"""UPDATE classroom_views SET public_id={value}, updated=?, revision=revision+1
            WHERE id=? AND lehrer_id=? AND scope=? AND kind=? AND release_id=? AND revision=?""",
            (*params, _jetzt(), view.id, view.owner_id, view.scope, view.kind, view.release_id, view.revision))
        if not result.rowcount:
            raise ViewError("View wurde inzwischen geändert.")


def public_view(db, kind, public_id):
    view = _view(db.execute(f"SELECT {_FELDER} FROM classroom_views WHERE kind=? AND public_id=?",
                            (kind, public_id)).fetchone())
    if view and permitted(db, view.owner_id, kind, view.scope, "publish"):
        return view
    return None


def save_rules(db, view: ClassroomView, rules: ViewRules) -> bool:
    if view.kind != "material" or not permitted(db, view.owner_id, view.kind, view.scope, "manage"):
        return False
    with db:
        cursor = db.execute("""UPDATE classroom_views SET rules=?, updated=?, revision=revision+1
            WHERE id=? AND lehrer_id=? AND kind='material' AND revision=?""",
            (rules.model_dump_json(), _jetzt(), view.id, view.owner_id, view.revision))
    return cursor.rowcount == 1
