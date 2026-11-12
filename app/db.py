"""SQLite storage for accounts, workspaces, documents, conversations, tasks and app settings.

Uses the standard library driver with one short-lived connection per unit of work, which
is safe across FastAPI's threadpool. Vectors live in Chroma; this database holds everything else.
"""

import hashlib
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from app.config import settings

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id              TEXT PRIMARY KEY,
    workspace_id    TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    filename        TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('pdf', 'docx', 'txt', 'md', 'url')),
    source_url      TEXT,
    storage_name    TEXT NOT NULL,
    page_count      INTEGER,
    chunk_count     INTEGER NOT NULL,
    size_bytes      INTEGER NOT NULL,
    content_hash    TEXT,
    ocr_pages       INTEGER NOT NULL DEFAULT 0,
    summary         TEXT,
    questions       TEXT,
    summary_status  TEXT NOT NULL DEFAULT 'pending'
                    CHECK (summary_status IN ('pending', 'ready', 'failed', 'skipped')),
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_workspace ON documents(workspace_id, created_at);

-- Where each OCR'd line sits on a scanned page, so cited passages there can be highlighted.
CREATE TABLE IF NOT EXISTS ocr_layouts (
    document_id  TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page         INTEGER NOT NULL,
    lines        TEXT NOT NULL,
    PRIMARY KEY (document_id, page)
);

-- Tasks for the board. Drafts (from a document, or from the agent) wait for review before
-- they count. A task outlives the document, conversation and people it refers to.
-- `assignee` is the name shown; `assignee_id` is set when that name is a person with an account,
-- who is then notified. `origin` says where the task came from.
CREATE TABLE IF NOT EXISTS tasks (
    id               TEXT PRIMARY KEY,
    workspace_id     TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    document_id      TEXT REFERENCES documents(id) ON DELETE SET NULL,
    chunk_index      INTEGER,
    page             INTEGER,
    title            TEXT NOT NULL,
    details          TEXT NOT NULL DEFAULT '',
    assignee         TEXT NOT NULL DEFAULT '',
    due_date         TEXT,
    status           TEXT NOT NULL DEFAULT 'todo'
                     CHECK (status IN ('draft', 'todo', 'doing', 'blocked', 'review', 'done')),
    excerpt          TEXT NOT NULL DEFAULT '',
    flagged          INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    assignee_id      TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_by       TEXT REFERENCES users(id) ON DELETE SET NULL,
    origin           TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual', 'document', 'agent')),
    conversation_id  TEXT REFERENCES conversations(id) ON DELETE SET NULL,
    message_id       INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    approved_by      TEXT REFERENCES users(id) ON DELETE SET NULL,
    approved_at      TEXT,
    agent_assigned   INTEGER NOT NULL DEFAULT 0,  -- given to the Varro agent, which can run it
    -- A new version of its document no longer says what the excerpt says: shown with the new
    -- wording (new_excerpt, empty when the passage is gone) until someone marks it reviewed.
    source_changed   INTEGER NOT NULL DEFAULT 0,
    new_excerpt      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS conversations (
    id            TEXT PRIMARY KEY,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    title         TEXT NOT NULL,
    title_locked  INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversations_workspace ON conversations(workspace_id, updated_at);

CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content          TEXT NOT NULL,
    sources          TEXT,
    feedback         TEXT CHECK (feedback IN ('up', 'down')),
    usage            TEXT,  -- an answer's model calls and tokens, as JSON: counts only
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);

-- Tokens the models used, per day, provider and model: counts only, never any text.
CREATE TABLE IF NOT EXISTS model_usage (
    day            TEXT NOT NULL,
    provider       TEXT NOT NULL,
    model          TEXT NOT NULL,
    calls          INTEGER NOT NULL DEFAULT 0,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, provider, model)
);

CREATE TABLE IF NOT EXISTS app_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- People who can sign in. Admins manage people, models and settings and see every workspace;
-- members see the workspaces they belong to. A deleted account's row stays, emptied and renamed
-- "Deleted person ...", so tasks and the audit log still point at someone (deleted_at).
CREATE TABLE IF NOT EXISTS users (
    id             TEXT PRIMARY KEY,
    email          TEXT NOT NULL UNIQUE,
    name           TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    password_hash  TEXT NOT NULL,
    active         INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL,
    last_login_at  TEXT
);

-- Signed-in browsers. Only a hash of the cookie's token is stored.
CREATE TABLE IF NOT EXISTS sessions (
    token_hash    TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    expires_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS workspace_members (
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    added_at      TEXT NOT NULL,
    PRIMARY KEY (workspace_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_members_user ON workspace_members(user_id);

-- Changes the assistant proposed in a conversation. Nothing happens until the person who asked
-- applies one; it is checked again then.
CREATE TABLE IF NOT EXISTS agent_proposals (
    id                  TEXT PRIMARY KEY,
    workspace_id        TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    conversation_id     TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    message_id          INTEGER REFERENCES messages(id) ON DELETE CASCADE,
    user_id             TEXT REFERENCES users(id) ON DELETE SET NULL,
    kind                TEXT NOT NULL
                        CHECK (kind IN ('create_task', 'update_task', 'save_note', 'add_steps', 'comment')),
    task_id             TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    payload             TEXT NOT NULL,
    document_id         TEXT REFERENCES documents(id) ON DELETE SET NULL,
    chunk_index         INTEGER,
    page                INTEGER,
    excerpt             TEXT NOT NULL DEFAULT '',
    flagged             INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'applied', 'dismissed', 'failed')),
    result_task_id      TEXT,
    created_at          TEXT NOT NULL,
    decided_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_proposals_message ON agent_proposals(message_id);

-- What happened to each task, oldest first: created, approved, assigned, moved, edited, and
-- people's comments (body). `detail` holds fixed keys only (status, from, assignee, fields, count).
CREATE TABLE IF NOT EXISTS task_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    user_id   TEXT REFERENCES users(id) ON DELETE SET NULL,
    kind      TEXT NOT NULL
              CHECK (kind IN ('created', 'approved', 'assigned', 'status', 'edited', 'comment', 'steps',
                              'source')),
    body      TEXT NOT NULL DEFAULT '',
    detail    TEXT NOT NULL DEFAULT '{}',
    at        TEXT NOT NULL
);

-- A task's checklist, in order.
CREATE TABLE IF NOT EXISTS task_steps (
    id        TEXT PRIMARY KEY,
    task_id   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL,
    text      TEXT NOT NULL,
    done      INTEGER NOT NULL DEFAULT 0,
    done_by   TEXT REFERENCES users(id) ON DELETE SET NULL,
    done_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_task_steps_task ON task_steps(task_id, position);

-- What each person is told: a task assigned to them, a comment or a change on a task that
-- concerns them. The words are put together when read, from the task as it is then.
CREATE TABLE IF NOT EXISTS notifications (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    task_id       TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    actor_id      TEXT REFERENCES users(id) ON DELETE SET NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('assigned', 'status', 'comment', 'source')),
    created_at    TEXT NOT NULL,
    read_at       TEXT
);

-- Questions the documents didn't answer, which the person who asked chose to send to the
-- workspace's managers (questions are otherwise private to their conversation).
CREATE TABLE IF NOT EXISTS info_requests (
    id            TEXT PRIMARY KEY,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id       TEXT REFERENCES users(id) ON DELETE SET NULL,
    question      TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    resolved_at   TEXT,
    resolved_by   TEXT REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_info_requests_workspace ON info_requests(workspace_id, resolved_at);

-- Who did what, for admins. Ids, names and field names only: never document text, questions,
-- passwords or keys.
CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    user_id      TEXT REFERENCES users(id) ON DELETE SET NULL,
    action       TEXT NOT NULL,
    target_type  TEXT,
    target_id    TEXT,
    detail       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at);
"""


def now() -> str:
    """UTC timestamp with microseconds, so ordering by it is stable."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


def new_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Open a connection inside a transaction: commits on success, rolls back on error."""
    conn = sqlite3.connect(settings.db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    conn = sqlite3.connect(settings.db_path, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        # Rebuilding a table drops it: with foreign keys on, that would cascade into the rows
        # that point at it. Off is SQLite's default, but a build can change that, so say so.
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            # Older rows can point at what is gone; the app still works, so say so and go on.
            logger.warning("The database has %d rows pointing at missing rows", len(broken))
    finally:
        conn.close()


def content_hash(data: bytes) -> str:
    """Fingerprint of a document's stored bytes, used to spot the same file added twice."""
    return hashlib.sha256(data).hexdigest()


# Created after the migrations, since on an old database some columns only exist after them.
_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_tasks_workspace ON tasks(workspace_id, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_document ON tasks(document_id);
CREATE INDEX IF NOT EXISTS idx_tasks_assignee ON tasks(assignee_id, status);
CREATE INDEX IF NOT EXISTS idx_tasks_message ON tasks(message_id);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id, id);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, id);
"""


def _table_sql(conn: sqlite3.Connection, table: str) -> str:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
    return row[0] if row else ""


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _rebuild(conn: sqlite3.Connection, table: str) -> None:
    """Give an existing table its current definition from SCHEMA (SQLite can't change a CHECK
    constraint in place): create it anew, copy the rows across, swap. Foreign keys are off on
    this connection, so dropping the old table cascades to nothing."""
    start = SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {table} (")
    create = SCHEMA[start : SCHEMA.index(");", start) + 2]
    old = _columns(conn, table)
    # All or nothing: a crash part-way leaves the old table as it was (DDL is transactional in
    # SQLite), and a copy left by an older, interrupted attempt is cleared first.
    conn.execute("SAVEPOINT rebuild")
    try:
        conn.execute(f"DROP TABLE IF EXISTS {table}__new")
        conn.execute(create.replace(f"CREATE TABLE IF NOT EXISTS {table} (", f"CREATE TABLE {table}__new ("))
        shared = ", ".join(c for c in _columns(conn, f"{table}__new") if c in old)
        conn.execute(f"INSERT INTO {table}__new ({shared}) SELECT {shared} FROM {table}")  # noqa: S608
        conn.execute(f"DROP TABLE {table}")
        conn.execute(f"ALTER TABLE {table}__new RENAME TO {table}")
    except BaseException:
        conn.execute("ROLLBACK TO rebuild")
        conn.execute("RELEASE rebuild")
        raise
    conn.execute("RELEASE rebuild")


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring databases created by earlier versions up to the current schema."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
    if "feedback" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN feedback TEXT CHECK (feedback IN ('up', 'down'))")
    if "usage" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN usage TEXT")
    doc_columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
    if "content_hash" not in doc_columns:
        conn.execute("ALTER TABLE documents ADD COLUMN content_hash TEXT")
        _backfill_content_hashes(conn)
    if "ocr_pages" not in doc_columns:
        conn.execute("ALTER TABLE documents ADD COLUMN ocr_pages INTEGER NOT NULL DEFAULT 0")
    if "status" not in doc_columns:
        # Documents are read in the background: queued, processing, then ready or failed.
        # Those added by earlier versions were read before they were saved, so they are ready.
        conn.execute("ALTER TABLE documents ADD COLUMN status TEXT NOT NULL DEFAULT 'ready'")
        conn.execute("ALTER TABLE documents ADD COLUMN progress TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE documents ADD COLUMN error TEXT")
    user_columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    if "must_change_password" not in user_columns:
        # A password an admin set (a first password, or a reset) is changed at the next sign-in.
        conn.execute("ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0")
    conv_columns = {row[1] for row in conn.execute("PRAGMA table_info(conversations)")}
    if "user_id" not in conv_columns:
        # Conversations are private to the person who started them. Older ones have no owner
        # until the first admin is created, who then takes them over.
        conn.execute(
            "ALTER TABLE conversations ADD COLUMN user_id TEXT REFERENCES users(id) ON DELETE SET NULL"
        )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id, workspace_id)")
    if "'blocked'" not in _table_sql(conn, "tasks"):
        # Owners with accounts, who created a task and where it came from, two more statuses.
        _rebuild(conn, "tasks")
        conn.execute("UPDATE tasks SET origin = 'document' WHERE document_id IS NOT NULL")
    if "agent_assigned" not in _columns(conn, "tasks"):
        conn.execute("ALTER TABLE tasks ADD COLUMN agent_assigned INTEGER NOT NULL DEFAULT 0")
    # The app was called Sentinel: tasks given to its agent keep working under the new name.
    conn.execute(
        "UPDATE tasks SET assignee = 'Varro agent' WHERE agent_assigned = 1 AND assignee = 'Sentinel agent'"
    )
    if "source_changed" not in _columns(conn, "tasks"):
        conn.execute("ALTER TABLE tasks ADD COLUMN source_changed INTEGER NOT NULL DEFAULT 0")
    if "new_excerpt" not in _columns(conn, "tasks"):
        conn.execute("ALTER TABLE tasks ADD COLUMN new_excerpt TEXT NOT NULL DEFAULT ''")
    for table in ("task_events", "notifications"):
        if "'source'" not in _table_sql(conn, table):
            _rebuild(conn, table)
    if "'add_steps'" not in _table_sql(conn, "agent_proposals"):
        _rebuild(conn, "agent_proposals")
    member_columns = _columns(conn, "workspace_members")
    if "role" not in member_columns:
        # What each person may do in a workspace. Admins are managers everywhere.
        conn.execute(
            "ALTER TABLE workspace_members ADD COLUMN role TEXT NOT NULL DEFAULT 'member' "
            "CHECK (role IN ('viewer', 'member', 'manager'))"
        )
    if "preferences" not in user_columns:
        # Each person's own choices, such as the model that answers them.
        conn.execute("ALTER TABLE users ADD COLUMN preferences TEXT NOT NULL DEFAULT '{}'")
    if "deleted_at" not in user_columns:
        # A deleted person: the row stays, emptied, so tasks and the activity log still point at
        # someone (accounts.delete_person).
        conn.execute("ALTER TABLE users ADD COLUMN deleted_at TEXT")
    if "origin" not in doc_columns:
        # Notes the agent wrote (and a person saved) are documents too; they say so.
        conn.execute(
            "ALTER TABLE documents ADD COLUMN origin TEXT NOT NULL DEFAULT 'upload' "
            "CHECK (origin IN ('upload', 'note'))"
        )
        conn.execute(
            "ALTER TABLE documents ADD COLUMN created_by TEXT REFERENCES users(id) ON DELETE SET NULL"
        )
    if "replaces" not in doc_columns:
        # A new version of a document, while it is being read: the one it will replace.
        conn.execute("ALTER TABLE documents ADD COLUMN replaces TEXT")
    if "flagged" not in doc_columns:
        # A note saved from a turn that read text speaking to an AI: its passages say so.
        conn.execute("ALTER TABLE documents ADD COLUMN flagged INTEGER NOT NULL DEFAULT 0")
    for statement in _INDEXES.split(";"):
        if statement.strip():
            conn.execute(statement)
    # Here rather than in SCHEMA: on an old database the column only exists after the ALTER above.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_content "
        "ON documents(workspace_id, content_hash) WHERE content_hash IS NOT NULL"
    )


def _backfill_content_hashes(conn: sqlite3.Connection) -> None:
    """Fingerprint documents stored before duplicate detection existed."""
    seen: set[tuple[str, str]] = set()
    rows = conn.execute("SELECT id, workspace_id, storage_name FROM documents ORDER BY created_at, id")
    for doc_id, workspace_id, storage_name in rows.fetchall():
        path = settings.upload_dir / storage_name
        if not path.is_file():
            continue
        digest = content_hash(path.read_bytes())
        if (workspace_id, digest) in seen:
            continue  # a copy an older version let in keeps no fingerprint; the first one does
        seen.add((workspace_id, digest))
        conn.execute("UPDATE documents SET content_hash = ? WHERE id = ?", (digest, doc_id))


def get_setting(key: str) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
