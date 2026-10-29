"""Task history, and what each person is told.

The tasks service records what happens to a task (record) and who should hear about it
(notify), inside the same transaction as the change itself. Notifications go to the people a
task concerns (who it is assigned to, who created it and who approved it), never to the person
who acted, and only while they can still open the workspace. Their words are put together when
read, from the task as it is then, so nothing stale or private is stored in them.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta

from app import db
from app.errors import ValidationError

# Notifications about a task's source come from no one (the new version of a document).
# Kept in `task_events.detail`: field names and short values only, never a comment's or a
# task's text (comments live in `body`, which only the people who can open the task read).
_DETAIL_KEYS = frozenset({"status", "from", "assignee", "fields", "count", "origin", "flagged"})
NOTIFICATIONS_SHOWN = 50
MY_TASKS_SHOWN = 200
HISTORY_SHOWN = 200  # the newest events of a task that are shown
NOTIFICATIONS_KEPT_DAYS = 90


def record(
    conn: sqlite3.Connection,
    task_id: str,
    actor_id: str | None,
    kind: str,
    *,
    detail: dict | None = None,
    body: str = "",
) -> int:
    """Write down one event; returns its id."""
    clean = {k: v for k, v in (detail or {}).items() if k in _DETAIL_KEYS}
    cur = conn.execute(
        "INSERT INTO task_events (task_id, user_id, kind, body, detail, at) VALUES (?, ?, ?, ?, ?, ?)",
        (task_id, actor_id, kind, body, json.dumps(clean), db.now()),
    )
    return cur.lastrowid


def concerned(task: dict) -> set[str]:
    """The people a task concerns: who it is assigned to, who created it, who approved it."""
    return {p for p in (task.get("assignee_id"), task.get("created_by"), task.get("approved_by")) if p}


def notify(conn: sqlite3.Connection, task: dict, actor_id: str | None, kind: str, people: set[str]) -> None:
    """Tell these people about the task, except whoever acted, and anyone who can no longer open
    its workspace (or whose account was deactivated)."""
    wanted = sorted(p for p in people if p and p != actor_id)
    if not wanted:
        return
    marks = ",".join("?" for _ in wanted)
    rows = conn.execute(
        f"""SELECT u.id FROM users u
            WHERE u.id IN ({marks}) AND u.active = 1
              AND (u.role = 'admin' OR EXISTS (
                  SELECT 1 FROM workspace_members m WHERE m.user_id = u.id AND m.workspace_id = ?))""",  # noqa: S608
        (*wanted, task["workspace_id"]),
    ).fetchall()
    stamp = db.now()
    conn.executemany(
        "INSERT INTO notifications (user_id, workspace_id, task_id, actor_id, kind, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [(row["id"], task["workspace_id"], task["id"], actor_id, kind, stamp) for row in rows],
    )
    # Old ones go, so nobody's list grows for ever.
    cutoff = (datetime.now(UTC) - timedelta(days=NOTIFICATIONS_KEPT_DAYS)).isoformat()
    conn.execute(
        f"DELETE FROM notifications WHERE user_id IN ({marks}) AND created_at < ?",  # noqa: S608
        (*wanted, cutoff),
    )


# ---------- Reading them ----------


_EVENT = """SELECT e.id, e.kind, e.body, e.detail, e.at, e.user_id, u.name AS user_name
              FROM task_events e LEFT JOIN users u ON u.id = e.user_id"""


def history(task_id: str) -> list[dict]:
    """A task's newest events (HISTORY_SHOWN), oldest first."""
    with db.connect() as conn:
        rows = conn.execute(
            f"{_EVENT} WHERE e.task_id = ? ORDER BY e.id DESC LIMIT {HISTORY_SHOWN}",
            (task_id,),
        ).fetchall()
    return [{**dict(r), "detail": json.loads(r["detail"])} for r in reversed(rows)]


def event(event_id: int) -> dict:
    with db.connect() as conn:
        row = conn.execute(f"{_EVENT} WHERE e.id = ?", (event_id,)).fetchone()
    return {**dict(row), "detail": json.loads(row["detail"])}


def event_count(conn: sqlite3.Connection, task_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM task_events WHERE task_id = ?", (task_id,)).fetchone()[0]


def notifications(user: dict) -> dict:
    """This person's newest notifications, in workspaces they can still open, and how many are
    unread."""
    visible = """(w.id IN (SELECT workspace_id FROM workspace_members WHERE user_id = :me) OR :admin)"""
    params = {"me": user["id"], "admin": 1 if user.get("role") == "admin" else 0}
    with db.connect() as conn:
        rows = conn.execute(
            f"""SELECT n.id, n.kind, n.created_at, n.read_at, n.workspace_id, n.task_id,
                       w.name AS workspace_name, t.title AS task_title, t.status AS task_status,
                       a.name AS actor_name
                FROM notifications n
                JOIN workspaces w ON w.id = n.workspace_id
                LEFT JOIN tasks t ON t.id = n.task_id
                LEFT JOIN users a ON a.id = n.actor_id
                WHERE n.user_id = :me AND {visible}
                ORDER BY n.id DESC LIMIT {NOTIFICATIONS_SHOWN}""",  # noqa: S608
            params,
        ).fetchall()
        unread = conn.execute(
            f"""SELECT COUNT(*) FROM notifications n JOIN workspaces w ON w.id = n.workspace_id
                WHERE n.user_id = :me AND n.read_at IS NULL AND {visible}""",  # noqa: S608
            params,
        ).fetchone()[0]
    return {"notifications": [dict(r) for r in rows], "unread": unread}


def mark_read(user: dict, ids: list[int] | None) -> int:
    """Mark these notifications (or, with None, all of them) read; only the person's own."""
    stamp = db.now()
    with db.connect() as conn:
        if ids is None:
            cur = conn.execute(
                "UPDATE notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL",
                (stamp, user["id"]),
            )
        else:
            if not ids:
                raise ValidationError("Choose notifications to mark as read")
            marks = ",".join("?" for _ in ids)
            cur = conn.execute(
                f"UPDATE notifications SET read_at = ? "  # noqa: S608
                f"WHERE user_id = ? AND read_at IS NULL AND id IN ({marks})",
                (stamp, user["id"], *ids),
            )
    return cur.rowcount


def my_tasks(user: dict) -> list[dict]:
    """Tasks assigned to this person in the workspaces they can open, not drafts, open ones first
    and soonest due first."""
    with db.connect() as conn:
        rows = conn.execute(
            f"""SELECT t.id, t.workspace_id, w.name AS workspace_name, t.title, t.status, t.due_date,
                       t.updated_at, cu.name AS created_by_name, au.name AS approved_by_name
                FROM tasks t
                JOIN workspaces w ON w.id = t.workspace_id
                LEFT JOIN users cu ON cu.id = t.created_by
                LEFT JOIN users au ON au.id = t.approved_by
                WHERE t.assignee_id = :me AND t.status != 'draft'
                  AND (w.id IN (SELECT workspace_id FROM workspace_members WHERE user_id = :me) OR :admin)
                ORDER BY t.status = 'done', t.due_date IS NULL, t.due_date, t.created_at
                LIMIT {MY_TASKS_SHOWN}""",  # noqa: S608
            {"me": user["id"], "admin": 1 if user.get("role") == "admin" else 0},
        ).fetchall()
    return [dict(r) for r in rows]
