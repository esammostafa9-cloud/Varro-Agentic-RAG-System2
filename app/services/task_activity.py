"""Comments and checklists on tasks.

Anyone who may change things in a workspace (a member or more) may comment on its tasks, and
the people a task concerns are told. A task's checklist is kept by whoever works on the task:
those who may change it, and the person it is assigned to (who adds, rewords, ticks and
removes steps). Viewers read both.
"""

from app import db
from app.errors import ConflictError, ForbiddenError, NotFoundError
from app.services import access, inbox, tasks

MAX_STEPS = 50  # steps on one task


MAX_EVENTS = 500  # comments stop there: a task's history doesn't grow without end


def activity(task_id: str, user: dict) -> dict:
    """A task's history and comments, oldest first, and its checklist. Someone else's draft
    reads as not found, as it does on the board."""
    tasks.get_task(task_id, user)
    return {"events": inbox.history(task_id), "steps": steps(task_id)}


def comment(task_id: str, user: dict, body: str) -> dict:
    task = tasks.get_task(task_id, user)
    access.require_role(user, task["workspace_id"], "member")
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")  # count and write under one lock
        if inbox.event_count(conn, task_id) >= MAX_EVENTS:
            raise ConflictError("This task's thread is full. Start a new task to carry on.")
        event_id = inbox.record(conn, task_id, user["id"], "comment", body=body)
        inbox.notify(conn, task, user["id"], "comment", inbox.concerned(task))
    return inbox.event(event_id)


# ---------- The checklist ----------


def steps(task_id: str) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT s.id, s.text, s.done, s.done_at, u.name AS done_by_name
               FROM task_steps s LEFT JOIN users u ON u.id = s.done_by
               WHERE s.task_id = ? ORDER BY s.position, s.rowid""",
            (task_id,),
        ).fetchall()
    return [{**dict(r), "done": bool(r["done"])} for r in rows]


def _may_work_on(user: dict, task: dict) -> None:
    if tasks.rights(user, task) == "read":
        raise ForbiddenError("Only the person this task is assigned to, or a manager, can change its steps.")


def add_steps(task_id: str, user: dict, texts: list[str]) -> list[dict]:
    task = tasks.get_task(task_id, user)
    _may_work_on(user, task)
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")  # count and add under one write lock
        count, last = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(position), 0) FROM task_steps WHERE task_id = ?", (task_id,)
        ).fetchone()
        if count + len(texts) > MAX_STEPS:
            raise ConflictError(f"A task can have at most {MAX_STEPS} steps.")
        conn.executemany(
            "INSERT INTO task_steps (id, task_id, position, text) VALUES (?, ?, ?, ?)",
            [(db.new_id(), task_id, last + i, text) for i, text in enumerate(texts, 1)],
        )
        inbox.record(conn, task_id, user["id"], "steps", detail={"count": len(texts)})
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (db.now(), task_id))
    return steps(task_id)


def _step(step_id: str, user: dict) -> tuple[dict, dict]:
    """The step and its task, if this person can open the task (404 otherwise)."""
    with db.connect() as conn:
        row = conn.execute("SELECT id, task_id FROM task_steps WHERE id = ?", (step_id,)).fetchone()
    if row is None:
        raise NotFoundError("Step not found")
    try:
        access.check_task(user, row["task_id"])
        task = tasks.get_task(row["task_id"], user)  # someone else's draft is not found either
    except NotFoundError:
        raise NotFoundError("Step not found") from None
    return dict(row), task


def update_step(step_id: str, user: dict, changes: dict) -> list[dict]:
    """Tick or untick a step (`done`), or reword it (`text`)."""
    step, task = _step(step_id, user)
    _may_work_on(user, task)
    stamp = db.now()
    with db.connect() as conn:
        if "text" in changes:
            conn.execute("UPDATE task_steps SET text = ? WHERE id = ?", (changes["text"], step_id))
        if "done" in changes:
            conn.execute(
                "UPDATE task_steps SET done = ?, done_by = ?, done_at = ? WHERE id = ?",
                (
                    1 if changes["done"] else 0,
                    user["id"] if changes["done"] else None,
                    stamp if changes["done"] else None,
                    step_id,
                ),
            )
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (stamp, task["id"]))
    return steps(step["task_id"])


def remove_step(step_id: str, user: dict) -> list[dict]:
    step, task = _step(step_id, user)
    _may_work_on(user, task)
    with db.connect() as conn:
        conn.execute("DELETE FROM task_steps WHERE id = ?", (step_id,))
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (db.now(), task["id"]))
    return steps(step["task_id"])
