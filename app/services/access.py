"""Who may see what, and who may do what.

Admins see every workspace. Everyone else sees the workspaces they belong to, and within them
the documents and tasks; conversations are private to the person who started them. Anything a
person may not see is reported as not found, so ids can't be probed.

Within a workspace each person has a role, and each role can do what the one below it can:

- viewer: read and ask (the agent included, with its reading tools only)
- member: also add documents, and keep their own tasks (create, update, approve their drafts)
- manager: also assign tasks to anyone, approve any draft, edit or delete any task
- admin (an account role): a manager in every workspace, plus people, models and settings

What the agent may do follows the role of the person it works for, never more.
"""

from app import db
from app.errors import ForbiddenError, NotFoundError
from app.services.accounts import LOCAL_OWNER_EMAIL

WORKSPACE_ROLES = ("viewer", "member", "manager")
_RANK = {"viewer": 0, "member": 1, "manager": 2, "admin": 3}
_NEEDS = {
    "member": "Viewers can read and ask, but not change anything here.",
    "manager": "Only a manager of this workspace can do this.",
    "admin": "Only an admin can do this.",
}


def is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


def workspace_role(user: dict, workspace_id: str) -> str | None:
    """'admin', 'manager', 'member' or 'viewer'; None when they can't open the workspace."""
    with db.connect() as conn:
        if is_admin(user):
            exists = conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
            return "admin" if exists else None
        row = conn.execute(
            "SELECT role FROM workspace_members WHERE workspace_id = ? AND user_id = ?",
            (workspace_id, user["id"]),
        ).fetchone()
    return row["role"] if row else None


def has_role(user: dict, workspace_id: str, at_least: str) -> bool:
    role = workspace_role(user, workspace_id)
    return role is not None and _RANK[role] >= _RANK[at_least]


def require_role(user: dict, workspace_id: str, at_least: str) -> None:
    """403 for someone who can open the workspace but not do this; 404 for anyone else."""
    role = workspace_role(user, workspace_id)
    if role is None:
        raise NotFoundError("Workspace not found")
    if _RANK[role] < _RANK[at_least]:
        raise ForbiddenError(_NEEDS[at_least])


def can_see_workspace(user: dict, workspace_id: str) -> bool:
    with db.connect() as conn:
        if is_admin(user):
            return (
                conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is not None
            )
        row = conn.execute(
            "SELECT 1 FROM workspace_members WHERE workspace_id = ? AND user_id = ?",
            (workspace_id, user["id"]),
        ).fetchone()
    return row is not None


def check_workspace(user: dict, workspace_id: str) -> None:
    if not can_see_workspace(user, workspace_id):
        raise NotFoundError("Workspace not found")


def workspace_of(table: str, item_id: str) -> str | None:
    with db.connect() as conn:
        row = conn.execute(f"SELECT workspace_id FROM {table} WHERE id = ?", (item_id,)).fetchone()  # noqa: S608
    return row["workspace_id"] if row else None


def check_document(user: dict, document_id: str) -> None:
    workspace_id = workspace_of("documents", document_id)
    if workspace_id is None or not can_see_workspace(user, workspace_id):
        raise NotFoundError("Document not found")


def check_task(user: dict, task_id: str) -> None:
    workspace_id = workspace_of("tasks", task_id)
    if workspace_id is None or not can_see_workspace(user, workspace_id):
        raise NotFoundError("Task not found")


def _owns(user: dict, owner_id: str | None) -> bool:
    # Conversations from before accounts have no owner until the first admin takes them over.
    return owner_id == user["id"] or (owner_id is None and is_admin(user))


def check_conversation(user: dict, conversation_id: str) -> None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT workspace_id, user_id FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
    if row is None or not _owns(user, row["user_id"]) or not can_see_workspace(user, row["workspace_id"]):
        raise NotFoundError("Conversation not found")


def check_message(user: dict, message_id: int) -> None:
    with db.connect() as conn:
        row = conn.execute("SELECT conversation_id FROM messages WHERE id = ?", (message_id,)).fetchone()
    if row is None:
        raise NotFoundError("Message not found")
    try:
        check_conversation(user, row["conversation_id"])
    except NotFoundError:
        raise NotFoundError("Message not found") from None


# ---------- Membership ----------


def add_member(workspace_id: str, user_id: str, role: str = "member") -> None:
    """Add someone to a workspace, or change their role there."""
    if role not in WORKSPACE_ROLES:
        raise ValueError(role)
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO workspace_members (workspace_id, user_id, added_at, role) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(workspace_id, user_id) DO UPDATE SET role = excluded.role",
            (workspace_id, user_id, db.now(), role),
        )


def remove_member(workspace_id: str, user_id: str) -> None:
    with db.connect() as conn:
        conn.execute(
            "DELETE FROM workspace_members WHERE workspace_id = ? AND user_id = ?", (workspace_id, user_id)
        )


def members(workspace_id: str) -> list[dict]:
    """Everyone who can open the workspace: its members, and every active admin.
    `workspace_role` is what they may do here (an admin's is 'admin')."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT u.id, u.name, u.email, u.role, (m.user_id IS NOT NULL) AS member, "
            "CASE WHEN u.role = 'admin' THEN 'admin' ELSE m.role END AS workspace_role "
            "FROM users u LEFT JOIN workspace_members m ON m.user_id = u.id AND m.workspace_id = ? "
            "WHERE u.active = 1 AND (m.user_id IS NOT NULL OR u.role = 'admin') AND u.email != ? "
            "ORDER BY u.name COLLATE NOCASE",
            (workspace_id, LOCAL_OWNER_EMAIL),
        ).fetchall()
    return [{**dict(r), "member": bool(r["member"])} for r in rows]


def find_member(workspace_id: str, name: str) -> dict | None:
    """The person in this workspace with exactly this name or email (case and spacing aside)."""
    wanted = " ".join(name.split()).casefold()
    if not wanted:
        return None
    for person in members(workspace_id):
        if wanted in (" ".join(person["name"].split()).casefold(), person["email"].casefold()):
            return person
    return None


def workspace_ids_of(user_id: str) -> list[str]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT workspace_id FROM workspace_members WHERE user_id = ?", (user_id,)
        ).fetchall()
    return [r["workspace_id"] for r in rows]
