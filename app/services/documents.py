"""Add, list, read and remove documents. Originals stay on disk so sources can be shown.

Adding a document checks it at once (its type, size and whether it is already here), stores it
and queues it. One background worker then reads it (OCR included), splits and embeds it, and
marks it ready, or failed with a reason; a failed document can be tried again. Unfinished work
is picked up again when the server restarts.
"""

import json
import logging
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import db
from app.config import settings
from app.errors import ConflictError, NotFoundError, ValidationError
from app.rag import ingestion, keyword, llm, ocr, pdf, vectorstore, web
from app.security import NOT_ENGLISH, detect_kind, mostly_english, sanitize_filename
from app.services import access, workspaces

logger = logging.getLogger(__name__)

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "url": "text/plain; charset=utf-8",
}
STORAGE_EXT = {"pdf": ".pdf", "docx": ".docx", "txt": ".txt", "md": ".md", "url": ".txt"}
# A workspace's reading queue (one reader works through it) and its failed files (each keeps
# its file on disk for Retry): both bounded. A full queue is temporary: the page waits and tries
# again (its words start with QUEUE_FULL).
MAX_QUEUED = 200
MAX_FAILED = 50
QUEUE_FULL = "The reading queue is full. Add more in a moment, once some have been read."
STORED_NAME = re.compile(r"^[0-9a-f]{32}\.(pdf|docx|txt|md)$")


def _row_to_dict(row) -> dict:
    d = dict(row)
    d["questions"] = json.loads(d["questions"]) if d.get("questions") else []
    d.pop("storage_name", None)
    d.pop("content_hash", None)
    return d


def _get_row(document_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if row is None:
        raise NotFoundError("Document not found")
    return row


def get_document(document_id: str) -> dict:
    return _row_to_dict(_get_row(document_id))


def list_documents(workspace_id: str) -> list[dict]:
    workspaces.get_workspace(workspace_id)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM documents WHERE workspace_id = ? ORDER BY created_at",
            (workspace_id,),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


PROGRESS_SHOWN = 500


def progress(workspace_id: str) -> list[dict]:
    """The documents still being read or summarised: what the page polls while that goes on,
    instead of the whole list."""
    with db.connect() as conn:
        rows = conn.execute(
            f"""SELECT id, status, progress, error, summary_status FROM documents
                WHERE workspace_id = ? AND (status IN ('queued', 'processing') OR summary_status = 'pending')
                ORDER BY created_at LIMIT {PROGRESS_SHOWN}""",  # noqa: S608
            (workspace_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def count_documents(workspace_id: str) -> int:
    """Documents that can be searched: read and indexed."""
    with db.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM documents WHERE workspace_id = ? AND status = 'ready'", (workspace_id,)
        ).fetchone()[0]


def ensure_ready(document_id: str) -> dict:
    doc = get_document(document_id)
    if doc["status"] != "ready":
        raise ConflictError("This document is still being read. Try again when it is ready.")
    return doc


def ids_in_workspace(workspace_id: str, document_ids: list[str]) -> bool:
    unique = set(document_ids)
    if not unique:
        return True
    placeholders = ",".join("?" for _ in unique)
    with db.connect() as conn:
        found = conn.execute(
            f"SELECT COUNT(*) FROM documents WHERE workspace_id = ? AND id IN ({placeholders})",  # noqa: S608
            (workspace_id, *unique),
        ).fetchone()[0]
    return found == len(unique)


def _store_path(storage_name: str) -> Path:
    # Always a name the app made: a database restored from a tampered backup can't point outside.
    if not STORED_NAME.match(storage_name):
        raise ValueError("not a stored file name")
    return settings.upload_dir / storage_name


def _existing(workspace_id: str, *, digest: str | None = None, source_url: str | None = None):
    """A document in the workspace with the same bytes or the same web address."""
    with db.connect() as conn:
        return conn.execute(
            "SELECT filename, status FROM documents "
            "WHERE workspace_id = ? AND (content_hash = ? OR source_url = ?)",
            (workspace_id, digest, source_url),
        ).fetchone()


def _already_here(row, message: str) -> ConflictError:
    # One that could not be read is tried again or removed, not added a second time.
    if row["status"] == "failed":
        message += " It could not be read: try it again from the library, or remove it."
    return ConflictError(message)


def _check_room(workspace_id: str) -> None:
    """Room in the reading queue, and not too many failed files kept (each keeps its file)."""
    with db.connect() as conn:
        queued, failed = conn.execute(
            "SELECT COALESCE(SUM(status IN ('queued', 'processing')), 0), "
            "COALESCE(SUM(status = 'failed'), 0) FROM documents WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchone()
    if failed >= MAX_FAILED:
        raise ConflictError(
            f"{failed} documents in this workspace could not be read. Remove them, or try them again, "
            "before adding more."
        )
    if queued >= MAX_QUEUED:
        raise ConflictError(QUEUE_FULL)


def may_remove(user: dict, doc: dict, *, manager: bool | None = None) -> bool:
    """Managers remove any document; anyone else only what they added themselves. A list of
    documents passes `manager`, looked up once, rather than asking the database per document."""
    if manager is None:
        manager = access.has_role(user, doc["workspace_id"], "manager")
    return manager or (doc.get("created_by") is not None and doc["created_by"] == user["id"])


def add_upload(workspace_id: str, filename: str, data: bytes, created_by: str | None = None) -> dict:
    workspaces.get_workspace(workspace_id)
    _check_room(workspace_id)
    kind = detect_kind(filename, data)
    digest = db.content_hash(data)
    existing = _existing(workspace_id, digest=digest)
    if existing:
        raise _already_here(existing, f"“{existing['filename']}” is already in this workspace.")
    return _ingest(
        workspace_id=workspace_id,
        kind=kind,
        display_name=sanitize_filename(filename),
        data=data,
        source_url=None,
        digest=digest,
        created_by=created_by,
    )


NOTE_MAX_CHARS = 20_000
NOTE_PREFIX = "Note - "


def add_note(workspace_id: str, title: str, content: str, user: dict, *, flagged: bool = False) -> dict:
    """A note the agent wrote and a person chose to keep: stored as a Markdown document and read
    like any other. It can't pass for an upload: its name starts with "Note - ", it is marked as
    a note wherever documents are listed, and a note from a flagged turn flags its passages."""
    workspaces.get_workspace(workspace_id)
    _check_room(workspace_id)
    filename = sanitize_filename(f"{NOTE_PREFIX}{title}.md")
    with db.connect() as conn:
        taken = conn.execute(
            "SELECT 1 FROM documents WHERE workspace_id = ? AND lower(filename) = lower(?)",
            (workspace_id, filename),
        ).fetchone()
    if taken:
        raise ConflictError(f"“{filename}” is already in this workspace. Give the note another title.")
    data = f"# {title}\n\n{content.strip()}\n".encode()
    digest = db.content_hash(data)
    existing = _existing(workspace_id, digest=digest)
    if existing:
        raise _already_here(existing, f"“{existing['filename']}” already holds this note.")
    return _ingest(
        workspace_id=workspace_id,
        kind="md",
        display_name=filename,
        data=data,
        source_url=None,
        digest=digest,
        origin="note",
        created_by=user["id"],
        flagged=flagged,
    )


def add_version(document_id: str, filename: str, data: bytes, user: dict) -> dict:
    """A new version of a document: read like any other, then it takes the old one's place
    (versions.finish), and the tasks citing the old one are checked against it."""
    old = ensure_ready(document_id)
    if old["kind"] == "url" or old.get("origin") == "note":
        raise ValidationError("Only uploaded files have versions. Add the page or note again instead.")
    _check_room(old["workspace_id"])
    with db.connect() as conn:
        pending = conn.execute("SELECT status FROM documents WHERE replaces = ?", (document_id,)).fetchone()
    if pending:
        raise ConflictError(
            "A new version of this document could not be read. Try it again or remove it first."
            if pending["status"] == "failed"
            else "A new version of this document is already being read."
        )
    kind = detect_kind(filename, data)
    digest = db.content_hash(data)
    existing = _existing(old["workspace_id"], digest=digest)
    if existing:
        raise _already_here(existing, f"“{existing['filename']}” already has exactly this content.")
    return _ingest(
        workspace_id=old["workspace_id"],
        kind=kind,
        display_name=sanitize_filename(filename),
        data=data,
        source_url=None,
        digest=digest,
        created_by=user["id"],
        replaces=document_id,
    )


def add_url(workspace_id: str, url: str, created_by: str | None = None) -> dict:
    workspaces.get_workspace(workspace_id)
    _check_room(workspace_id)
    # The same address as before: say so without fetching the page again.
    existing = _existing(workspace_id, source_url=url)
    if existing:
        raise _already_here(existing, f"That page is already in this workspace as “{existing['filename']}”.")
    page = web.fetch_page(url)
    display = sanitize_filename(page.title) if page.title else url
    text = (f"{page.title}\n\n" if page.title else "") + page.text
    data = text.encode("utf-8")
    digest = db.content_hash(data)
    # A redirect can land on a page that is already here under another address.
    existing = _existing(workspace_id, digest=digest, source_url=page.url)
    if existing:
        raise _already_here(existing, f"That page is already in this workspace as “{existing['filename']}”.")
    return _ingest(
        workspace_id=workspace_id,
        kind="url",
        display_name=display[:200],
        data=data,
        source_url=page.url,
        digest=digest,
        created_by=created_by,
    )


def _ingest(
    *,
    workspace_id: str,
    kind: str,
    display_name: str,
    data: bytes,
    source_url: str | None,
    digest: str,
    origin: str = "upload",
    created_by: str | None = None,
    flagged: bool = False,
    replaces: str | None = None,
) -> dict:
    """Store the file, record the document as queued, and hand it to the background worker."""
    document_id = db.new_id()
    storage_name = f"{document_id}{STORAGE_EXT[kind]}"
    _store_path(storage_name).write_bytes(data)
    try:
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO documents (id, workspace_id, filename, kind, source_url, storage_name,
                       page_count, chunk_count, size_bytes, content_hash, ocr_pages, summary_status,
                       status, progress, origin, created_by, flagged, replaces, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, 0, 'skipped', 'queued',
                           'Waiting to be read', ?, ?, ?, ?, ?)""",
                (
                    document_id,
                    workspace_id,
                    display_name,
                    kind,
                    source_url,
                    storage_name,
                    len(data),
                    digest,
                    origin,
                    created_by,
                    1 if flagged else 0,
                    replaces,
                    db.now(),
                ),
            )
    except BaseException as exc:
        _store_path(storage_name).unlink(missing_ok=True)
        if isinstance(exc, sqlite3.IntegrityError) and "content_hash" in str(exc):
            # The same file was added a moment ago in a parallel request.
            raise ConflictError("This file is already in this workspace.") from exc
        raise
    try:
        _submit(process, document_id)
    except RuntimeError:  # the server is shutting down: it stays queued and resumes at the next start
        logger.warning("Document %s queued while the server was stopping", document_id)
    return get_document(document_id)


# ---------- The background worker ----------


# One document at a time: reading, OCR and embedding are CPU-heavy, and the rest of the app
# needs the machine too. Summaries (a model call each) run on their own worker.
def _new_workers() -> tuple[ThreadPoolExecutor, ThreadPoolExecutor]:
    return (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="sentinel-reader"),
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="sentinel-summary"),
    )


_reader, _summarizer = _new_workers()
# Held while a document's chunks and row are written, and while one is deleted, so a document
# removed mid-way never leaves chunks behind.
_commit_lock = threading.Lock()


def _submit(fn, *args) -> None:
    """Run in the background (tests replace this to run at once)."""
    _reader.submit(_guarded, fn, *args)


def _submit_summary(document_id: str) -> None:
    from app.services import summaries

    _summarizer.submit(_guarded, summaries.summarize_document, document_id)


def stop_workers() -> None:
    """At shutdown: drop queued jobs (they resume at the next start) without waiting for
    them. Fresh workers take their place, for an app started again in the same process."""
    global _reader, _summarizer
    _reader.shutdown(wait=False, cancel_futures=True)
    _summarizer.shutdown(wait=False, cancel_futures=True)
    _reader, _summarizer = _new_workers()


def _guarded(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as exc:  # a worker must never die quietly with a document stuck
        logger.error("Background job %s failed (%s)", getattr(fn, "__name__", "job"), type(exc).__name__)


def _set_status(document_id: str, status: str, progress: str = "", error: str | None = None) -> bool:
    """Update a document's state; False when it was deleted meanwhile."""
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE documents SET status = ?, progress = ?, error = ? WHERE id = ?",
            (status, progress, error, document_id),
        )
    return cur.rowcount == 1


def _write_index(conn, row, parsed, chunks, vectors) -> None:
    """Put a document's passages in the search index and its OCR line boxes in `conn` (the
    caller holds _commit_lock)."""
    document_id = row["id"]
    vectorstore.delete_document(document_id)  # a retry starts clean
    vectorstore.add_chunks(
        workspace_id=row["workspace_id"],
        document_id=document_id,
        filename=row["filename"],
        kind=row["kind"],
        chunks=chunks,
        vectors=vectors,
        marked=bool(row["flagged"]),
    )
    conn.execute("DELETE FROM ocr_layouts WHERE document_id = ?", (document_id,))
    conn.executemany(
        "INSERT INTO ocr_layouts (document_id, page, lines) VALUES (?, ?, ?)",
        [(document_id, page, ocr.dump_lines(lines)) for page, lines in parsed.ocr_lines.items()],
    )


def reindex(document_id: str) -> int:
    """Rebuild a document's passages from its original file, leaving everything else about it
    (summary, tasks, versions, status) as it is, and calling no model: a restored backup has no
    search index (app/backup.py). Returns how many passages it has."""
    row = _get_row(document_id)
    parsed = ingestion.parse(row["kind"], _store_path(row["storage_name"]))
    chunks = ingestion.chunk(parsed)
    if not chunks:
        raise ValidationError("No readable text was found in this file")
    vectors = vectorstore.embed_chunks(chunks)
    with _commit_lock, db.connect() as conn:
        _write_index(conn, row, parsed, chunks, vectors)
        conn.execute("UPDATE documents SET chunk_count = ? WHERE id = ?", (len(chunks), document_id))
    keyword.document_changed(row["workspace_id"], document_id)
    return len(chunks)


def process(document_id: str) -> None:
    """Read, split and index one queued document. Never raises: failures are recorded on it."""
    try:
        row = _get_row(document_id)
    except NotFoundError:
        return  # removed before its turn came
    if row["status"] not in ("queued", "processing"):
        return
    workspace_id, kind = row["workspace_id"], row["kind"]
    if not _set_status(document_id, "processing", "Reading the file"):
        return
    try:
        parsed = ingestion.parse(kind, _store_path(row["storage_name"]))
        chunks = ingestion.chunk(parsed)
        if not chunks:
            raise ValidationError("No readable text was found in this file")
        if not mostly_english(" ".join(page.text for page in parsed.pages)):
            raise ValidationError(NOT_ENGLISH)  # English only (docs/DECISIONS.md)
        if len(chunks) > settings.max_chunks_per_document:
            raise ValidationError(
                "This document is too long to index "
                f"(over {settings.max_chunks_per_document} chunks). Try splitting it."
            )
        if not _set_status(document_id, "processing", f"Indexing {len(chunks)} passages"):
            return
        vectors = vectorstore.embed_chunks(chunks)  # the slow part, before the lock is taken
        summarize = settings.auto_summaries and llm.provider_status(llm.active_provider())[0]
        with _commit_lock:
            try:
                _get_row(document_id)
            except NotFoundError:
                return  # deleted while it was being read
            with db.connect() as conn:
                _write_index(conn, row, parsed, chunks, vectors)
                conn.execute(
                    "UPDATE documents SET page_count = ?, chunk_count = ?, ocr_pages = ?, "
                    "summary_status = ?, status = 'ready', progress = '', error = NULL WHERE id = ?",
                    (
                        parsed.page_count,
                        len(chunks),
                        len(parsed.ocr_pages),
                        "pending" if summarize else "skipped",
                        document_id,
                    ),
                )
    except Exception as exc:
        # The reason is shown to the person: only our own messages, never an exception's text.
        reason = exc.detail if isinstance(exc, ValidationError) else "This file could not be read."
        logger.warning("Could not index document %s (%s)", document_id, type(exc).__name__)
        try:
            vectorstore.delete_document(document_id)
        except Exception as cleanup:
            logger.warning("Could not remove chunks for %s (%s)", document_id, type(cleanup).__name__)
        keyword.document_changed(workspace_id, document_id)
        _set_status(document_id, "failed", "", reason)
        return
    # The document is ready from here on: nothing below may undo that.
    keyword.document_changed(workspace_id, document_id)
    logger.info("Indexed document %s (%s, %d chunks)", document_id, kind, len(chunks))
    if row["replaces"]:
        from app.services import versions  # local import: versions builds on this module

        try:
            versions.finish(row["replaces"], document_id)
            with db.connect() as conn:
                conn.execute("UPDATE documents SET replaces = NULL WHERE id = ?", (document_id,))
        except Exception as exc:
            logger.warning("Could not finish the new version %s (%s)", document_id, type(exc).__name__)
    if summarize:
        try:
            _submit_summary(document_id)
        except RuntimeError:  # shutting down
            with db.connect() as conn:
                conn.execute("UPDATE documents SET summary_status = 'failed' WHERE id = ?", (document_id,))


def retry(document_id: str) -> dict:
    """Read a failed document again (its file was kept)."""
    get_document(document_id)
    with db.connect() as conn:
        # One step, so two clicks can't both queue it, nor one turn a document read meanwhile
        # back into a queued one.
        cur = conn.execute(
            "UPDATE documents SET status = 'queued', progress = 'Waiting to be read', error = NULL "
            "WHERE id = ? AND status = 'failed'",
            (document_id,),
        )
    if cur.rowcount != 1:
        raise ConflictError("Only a document that failed can be tried again.")
    _submit(process, document_id)
    return get_document(document_id)


def resume_unfinished() -> int:
    """At startup: queue again the documents a stopped server didn't finish reading."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id FROM documents WHERE status IN ('queued', 'processing') ORDER BY created_at"
        ).fetchall()
    for row in rows:
        _set_status(row["id"], "queued", "Waiting to be read")
        _submit(process, row["id"])
    _remove_stray_files()
    return len(rows)


def _remove_stray_files() -> None:
    """Stored files no document refers to: left when a file was still open as its document was
    deleted (Windows refuses to remove it then), or by a crash between storing and recording."""
    with db.connect() as conn:
        known = {r["storage_name"] for r in conn.execute("SELECT storage_name FROM documents")}
    removed = 0
    for path in settings.upload_dir.iterdir():
        if STORED_NAME.match(path.name) and path.name not in known:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        logger.info("Removed %d stored files no document refers to", removed)


def _cleanup(document_id: str, storage_name: str) -> None:
    try:
        vectorstore.delete_document(document_id)
    except Exception as exc:
        logger.warning("Could not remove chunks for %s (%s)", document_id, type(exc).__name__)
    try:
        _store_path(storage_name).unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove stored file for %s", document_id)


def delete_document(document_id: str) -> None:
    row = _get_row(document_id)
    with _commit_lock:  # not while the worker is writing this document's chunks
        vectorstore.delete_document(document_id)
        keyword.document_changed(row["workspace_id"], document_id)
        with db.connect() as conn:
            # Unreviewed drafts go with their document; approved tasks stay, without a source.
            conn.execute("DELETE FROM tasks WHERE document_id = ? AND status = 'draft'", (document_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
    try:
        _store_path(row["storage_name"]).unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove stored file for %s", document_id)


def remove_workspace(workspace_id: str) -> None:
    """Delete a workspace and everything its documents stored. In one step under the lock, so a
    document added or being read meanwhile can't leave chunks behind (a file added meanwhile is
    removed at the next start)."""
    with _commit_lock:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id, storage_name FROM documents WHERE workspace_id = ?", (workspace_id,)
            ).fetchall()
        for row in rows:
            vectorstore.delete_document(row["id"])
        keyword.invalidate(workspace_id)
        with db.connect() as conn:
            conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
    for row in rows:
        try:
            _store_path(row["storage_name"]).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove stored file for %s", row["id"])


def file_for_download(document_id: str) -> tuple[Path, str, str]:
    """(path, media type, download filename) for the stored original."""
    row = _get_row(document_id)
    path = _store_path(row["storage_name"])
    if not path.is_file():
        raise NotFoundError("The original file is missing")
    name = row["filename"]
    ext = STORAGE_EXT[row["kind"]]
    if not name.lower().endswith(ext):
        name = f"{name}{ext}"
    return path, MEDIA_TYPES[row["kind"]], name


def page_image(document_id: str, page: int) -> bytes:
    row = _get_row(document_id)
    if row["kind"] != "pdf":
        raise ValidationError("Only PDF documents have page images")
    return pdf.render_page_png(_store_path(row["storage_name"]), page)


def chunk_detail(document_id: str, index: int) -> dict:
    row = _get_row(document_id)
    found = vectorstore.get_chunk(document_id, index)
    if found is None:
        raise NotFoundError("Passage not found")
    meta = found.metadata
    page = int(meta.get("page") or 0) or None
    highlights = []
    if row["kind"] == "pdf" and page:
        start = int(meta.get("start", 0))
        lines = _ocr_lines(document_id, page) if row["ocr_pages"] else None
        if lines is not None:
            rects = ocr.find_highlights(lines, start, found.page_content)
        else:
            rects = pdf.find_highlights(_store_path(row["storage_name"]), page, start, found.page_content)
        highlights = [{"x": r.x, "y": r.y, "w": r.w, "h": r.h} for r in rects]
    return {
        "document_id": document_id,
        "chunk_index": index,
        "page": page,
        "text": found.page_content,
        "highlights": highlights,
    }


def _ocr_lines(document_id: str, page: int) -> tuple[ocr.OcrLine, ...] | None:
    """The OCR line layout of a scanned page; None for pages with a text layer."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT lines FROM ocr_layouts WHERE document_id = ? AND page = ?", (document_id, page)
        ).fetchone()
    return ocr.load_lines(row["lines"]) if row else None


TOP_PASSAGES = 3  # most-cited passages listed per document


def usage(workspace_id: str) -> list[dict]:
    """How each document in a workspace has been used: citations in answers, and its tasks.

    Read from the saved answers' sources, so it needs no model call and changes as soon as an
    answer is saved. Only passages an answer actually cited count, not every one retrieved.
    """
    workspaces.get_workspace(workspace_id)
    with db.connect() as conn:
        doc_ids = [
            r["id"] for r in conn.execute("SELECT id FROM documents WHERE workspace_id = ?", (workspace_id,))
        ]
        task_rows = conn.execute(
            "SELECT document_id, "
            "SUM(status IN ('todo', 'doing')) AS open_tasks, SUM(status = 'draft') AS drafts "
            "FROM tasks WHERE workspace_id = ? AND document_id IS NOT NULL GROUP BY document_id",
            (workspace_id,),
        ).fetchall()
        # Streamed row by row: a workspace can hold thousands of saved answers.
        answers = conn.execute(
            "SELECT m.sources, m.created_at FROM messages m "
            "JOIN conversations c ON c.id = m.conversation_id "
            "WHERE c.workspace_id = ? AND m.role = 'assistant' AND m.sources IS NOT NULL "
            "ORDER BY m.id",
            (workspace_id,),
        )
        return _tally(doc_ids, task_rows, answers)


def _tally(doc_ids: list[str], task_rows, answers) -> list[dict]:
    """Per document: its task counts, and the cited passages of every answer, in saved order."""
    stats = {
        doc_id: {
            "document_id": doc_id,
            "citations": 0,
            "answers": 0,
            "last_cited_at": None,
            "open_tasks": 0,
            "drafts": 0,
            "passages": {},
        }
        for doc_id in doc_ids
    }
    for row in task_rows:
        if row["document_id"] in stats:
            stats[row["document_id"]]["open_tasks"] = row["open_tasks"] or 0
            stats[row["document_id"]]["drafts"] = row["drafts"] or 0
    for row in answers:
        cited_here: set[str] = set()
        for source in _cited_sources(row["sources"]):
            doc = stats.get(source["document_id"])
            if doc is None:
                continue  # a document removed since the answer was saved
            doc["citations"] += 1
            cited_here.add(source["document_id"])
            passage = doc["passages"].setdefault(
                source["chunk_index"], {"chunk_index": source["chunk_index"], "count": 0}
            )
            passage["count"] += 1
            # The latest answer's copy wins, so a re-indexed document shows its current text.
            passage["page"] = source["page"]
            passage["snippet"] = source["snippet"]
        for doc_id in cited_here:
            stats[doc_id]["answers"] += 1
            stats[doc_id]["last_cited_at"] = row["created_at"]

    result = []
    for doc in stats.values():
        ranked = sorted(doc.pop("passages").values(), key=lambda p: (-p["count"], p["chunk_index"]))
        result.append({**doc, "top_passages": ranked[:TOP_PASSAGES]})
    return result


def _cited_sources(raw: str) -> list[dict]:
    """The cited sources saved with one answer, keeping only well-formed entries."""
    try:
        sources = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(sources, list):
        return []
    kept = []
    for s in sources:
        if not isinstance(s, dict) or s.get("cited") is not True:
            continue
        doc_id, index, page, snippet = (
            s.get("document_id"),
            s.get("chunk_index"),
            s.get("page"),
            s.get("snippet"),
        )
        if not isinstance(doc_id, str) or not isinstance(index, int) or isinstance(index, bool) or index < 0:
            continue
        kept.append(
            {
                "document_id": doc_id,
                "chunk_index": index,
                "page": page if isinstance(page, int) and not isinstance(page, bool) and page > 0 else None,
                "snippet": snippet if isinstance(snippet, str) else "",
            }
        )
    return kept
