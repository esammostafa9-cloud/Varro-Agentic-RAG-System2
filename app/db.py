"""SQLite storage for accounts, workspaces, documents, conversations, tasks and app settings.

Uses the standard library driver with one short-lived connection per unit of work, which
is safe across FastAPI's threadpool. Vectors live in Chroma; this database holds everything else.
"""

import hashlib
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from app.config import settings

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

-- Tasks for the board. Drafts come from a document and wait for review before they count.
-- A task outlives the document it came from (document_id becomes NULL).
CREATE TABLE IF NOT EXISTS tasks (
    id            TEXT PRIMARY KEY,
    workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    document_id   TEXT REFERENCES documents(id) ON DELETE SET NULL,
    chunk_index   INTEGER,
    page          INTEGER,
    title         TEXT NOT NULL,
    details       TEXT NOT NULL DEFAULT '',
    assignee      TEXT NOT NULL DEFAULT '',
    due_date      TEXT,
    status        TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('draft', 'todo', 'doing', 'done')),
    excerpt       TEXT NOT NULL DEFAULT '',
    flagged       INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_workspace ON tasks(workspace_id, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_document ON tasks(document_id);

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
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS app_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- People who can sign in. Admins manage people, models and settings and see every workspace;
-- members see the workspaces they belong to. Accounts are deactivated, never deleted, so the
-- audit log keeps naming who did what.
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
    kind                TEXT NOT NULL CHECK (kind IN ('create_task', 'update_task')),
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
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()


def content_hash(data: bytes) -> str:
    """Fingerprint of a document's stored bytes, used to spot the same file added twice."""
    return hashlib.sha256(data).hexdigest()


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring databases created by earlier versions up to the current schema."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
    if "feedback" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN feedback TEXT CHECK (feedback IN ('up', 'down'))")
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
