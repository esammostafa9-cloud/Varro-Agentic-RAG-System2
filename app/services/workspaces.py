"""Workspaces group documents and conversations; questions only search their own workspace."""

from app import db
from app.errors import ConflictError, NotFoundError

DEFAULT_NAME = "My documents"

_SELECT = """
SELECT w.id, w.name, w.created_at,
       (SELECT COUNT(*) FROM documents d WHERE d.workspace_id = w.id) AS document_count
FROM workspaces w
"""


def list_workspaces(user: dict | None = None) -> list[dict]:
    """Every workspace, or only those `user` may open (admins open them all)."""
    with db.connect() as conn:
        if user is None or user.get("role") == "admin":
            rows = conn.execute(_SELECT + " ORDER BY w.created_at").fetchall()
        else:
            rows = conn.execute(
                _SELECT + " JOIN workspace_members m ON m.workspace_id = w.id AND m.user_id = ? "
                "ORDER BY w.created_at",
                (user["id"],),
            ).fetchall()
    return [dict(r) for r in rows]


def get_workspace(workspace_id: str) -> dict:
    with db.connect() as conn:
        row = conn.execute(_SELECT + " WHERE w.id = ?", (workspace_id,)).fetchone()
    if row is None:
        raise NotFoundError("Workspace not found")
    return dict(row)


def create_workspace(name: str, creator_id: str | None = None) -> dict:
    """A new workspace; whoever creates it becomes a member."""
    workspace_id = db.new_id()
    stamp = db.now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
            (workspace_id, name, stamp),
        )
        if creator_id is not None:
            conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, added_at) VALUES (?, ?, ?)",
                (workspace_id, creator_id, stamp),
            )
    return get_workspace(workspace_id)


def rename_workspace(workspace_id: str, name: str) -> dict:
    with db.connect() as conn:
        cur = conn.execute("UPDATE workspaces SET name = ? WHERE id = ?", (name, workspace_id))
    if cur.rowcount == 0:
        raise NotFoundError("Workspace not found")
    return get_workspace(workspace_id)


def delete_workspace(workspace_id: str) -> None:
    from app.services import documents  # local import: documents imports this module

    get_workspace(workspace_id)
    with db.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0]
    if count <= 1:
        raise ConflictError("You can't delete your only workspace")
    for doc in documents.list_documents(workspace_id):
        documents.delete_document(doc["id"])
    with db.connect() as conn:
        conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))


def ensure_default_workspace() -> None:
    with db.connect() as conn:
        exists = conn.execute("SELECT 1 FROM workspaces LIMIT 1").fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
                (db.new_id(), DEFAULT_NAME, db.now()),
            )
