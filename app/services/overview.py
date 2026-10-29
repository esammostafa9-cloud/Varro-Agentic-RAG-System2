"""What managers see of a workspace: each person's load, what is stuck, and what information
people found missing.

The overview is counted from the task board (no model calls). Missing-information requests are
questions people chose to send to the managers when an answer said the documents don't cover
them: questions are private, so only those someone sends on purpose are ever shown.
"""

from datetime import date, timedelta

from app import db
from app.errors import ConflictError, NotFoundError
from app.services import access

MAX_OPEN_REQUESTS = 200  # unresolved requests one workspace keeps
MAX_OPEN_PER_PERSON = 10
LISTED = 50
_COUNTS = ("open", "overdue", "waiting", "review", "done_this_week")


def team(workspace_id: str) -> dict:
    today = date.today().isoformat()
    week_ago = (date.today() - timedelta(days=7)).isoformat()
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT CASE WHEN t.agent_assigned = 1 THEN 'Sentinel agent'
                           ELSE COALESCE(u.name, NULLIF(t.assignee, ''), 'Nobody') END AS person,
                      SUM(t.status IN ('todo', 'doing', 'blocked', 'review')) AS open,
                      SUM(t.status IN ('todo', 'doing', 'blocked') AND t.due_date < :today) AS overdue,
                      SUM(t.status = 'blocked') AS waiting,
                      SUM(t.status = 'review') AS review,
                      SUM(t.status = 'done' AND t.updated_at >= :week_ago) AS done_this_week
               FROM tasks t LEFT JOIN users u ON u.id = t.assignee_id
               WHERE t.workspace_id = :ws AND t.status != 'draft'
               GROUP BY person ORDER BY overdue DESC, open DESC, person""",
            {"ws": workspace_id, "today": today, "week_ago": week_ago},
        ).fetchall()
        stuck = conn.execute(
            f"""SELECT t.id, t.title, t.status, t.due_date, t.assignee, t.updated_at
                FROM tasks t
                WHERE t.workspace_id = ? AND (t.status IN ('blocked', 'review')
                      OR (t.status IN ('todo', 'doing') AND t.due_date < ?))
                ORDER BY t.status = 'review', t.due_date IS NULL, t.due_date, t.updated_at
                LIMIT {LISTED}""",  # noqa: S608
            (workspace_id, today),
        ).fetchall()
        totals = conn.execute(
            "SELECT SUM(status != 'done') AS open, SUM(status = 'done') AS done, COUNT(*) AS total "
            "FROM tasks WHERE workspace_id = ? AND status != 'draft'",
            (workspace_id,),
        ).fetchone()
    return {
        "people": [{"person": r["person"], **{k: r[k] or 0 for k in _COUNTS}} for r in rows],
        "attention": [dict(r) for r in stuck],
        "open": totals["open"] or 0,
        "done": totals["done"] or 0,
    }


# ---------- Missing information ----------


def ask_for_information(workspace_id: str, user: dict, question: str) -> dict:
    """Send a question the documents didn't answer to the workspace's managers."""
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        waiting = conn.execute(
            "SELECT COUNT(*) FROM info_requests WHERE workspace_id = ? AND resolved_at IS NULL",
            (workspace_id,),
        ).fetchone()[0]
        mine = conn.execute(
            "SELECT COUNT(*) FROM info_requests "
            "WHERE workspace_id = ? AND user_id = ? AND resolved_at IS NULL",
            (workspace_id, user["id"]),
        ).fetchone()[0]
        if mine >= MAX_OPEN_PER_PERSON:
            raise ConflictError("You have sent several requests that are still open. Wait for the managers.")
        if waiting >= MAX_OPEN_REQUESTS:
            raise ConflictError(
                "Managers already have many requests waiting here. Try again once they catch up."
            )
        request_id = db.new_id()
        conn.execute(
            "INSERT INTO info_requests (id, workspace_id, user_id, question, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (request_id, workspace_id, user["id"], question, db.now()),
        )
    return _one(request_id)


def _one(request_id: str) -> dict:
    with db.connect() as conn:
        row = conn.execute(
            """SELECT r.id, r.workspace_id, r.question, r.created_at, r.resolved_at, u.name AS asked_by
               FROM info_requests r LEFT JOIN users u ON u.id = r.user_id WHERE r.id = ?""",
            (request_id,),
        ).fetchone()
    if row is None:
        raise NotFoundError("Request not found")
    return dict(row)


def requests(workspace_id: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            f"""SELECT r.id, r.workspace_id, r.question, r.created_at, r.resolved_at, u.name AS asked_by
                FROM info_requests r LEFT JOIN users u ON u.id = r.user_id
                WHERE r.workspace_id = ? AND r.resolved_at IS NULL
                ORDER BY r.created_at DESC LIMIT {LISTED}""",  # noqa: S608
            (workspace_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def resolve(request_id: str, user: dict) -> dict:
    """Mark a request handled (a manager of its workspace; 404 for anyone who can't open it)."""
    found = _one(request_id)
    if access.workspace_role(user, found["workspace_id"]) is None:
        raise NotFoundError("Request not found")
    access.require_role(user, found["workspace_id"], "manager")
    with db.connect() as conn:
        conn.execute(
            "UPDATE info_requests SET resolved_at = ?, resolved_by = ? WHERE id = ? AND resolved_at IS NULL",
            (db.now(), user["id"], request_id),
        )
    return _one(request_id)
