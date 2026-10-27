"""Add, list, read and remove documents. Originals stay on disk so sources can be shown."""

import json
import logging
import sqlite3
from pathlib import Path

from app import db
from app.config import settings
from app.errors import ConflictError, NotFoundError, ValidationError
from app.rag import ingestion, keyword, llm, ocr, pdf, vectorstore, web
from app.security import detect_kind, sanitize_filename
from app.services import workspaces

logger = logging.getLogger(__name__)

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "url": "text/plain; charset=utf-8",
}
STORAGE_EXT = {"pdf": ".pdf", "docx": ".docx", "txt": ".txt", "md": ".md", "url": ".txt"}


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


def count_documents(workspace_id: str) -> int:
    with db.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM documents WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()[0]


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
    return settings.upload_dir / storage_name


def _existing_name(
    workspace_id: str, *, digest: str | None = None, source_url: str | None = None
) -> str | None:
    """Name of a document in the workspace with the same bytes or the same web address."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT filename FROM documents WHERE workspace_id = ? AND (content_hash = ? OR source_url = ?)",
            (workspace_id, digest, source_url),
        ).fetchone()
    return row["filename"] if row else None


def add_upload(workspace_id: str, filename: str, data: bytes) -> dict:
    workspaces.get_workspace(workspace_id)
    kind = detect_kind(filename, data)
    digest = db.content_hash(data)
    existing = _existing_name(workspace_id, digest=digest)
    if existing:
        raise ConflictError(f"“{existing}” is already in this workspace.")
    return _ingest(
        workspace_id=workspace_id,
        kind=kind,
        display_name=sanitize_filename(filename),
        data=data,
        source_url=None,
        digest=digest,
    )


def add_url(workspace_id: str, url: str) -> dict:
    workspaces.get_workspace(workspace_id)
    # The same address as before: say so without fetching the page again.
    existing = _existing_name(workspace_id, source_url=url)
    if existing:
        raise ConflictError(f"That page is already in this workspace as “{existing}”.")
    page = web.fetch_page(url)
    display = sanitize_filename(page.title) if page.title else url
    text = (f"{page.title}\n\n" if page.title else "") + page.text
    data = text.encode("utf-8")
    digest = db.content_hash(data)
    # A redirect can land on a page that is already here under another address.
    existing = _existing_name(workspace_id, digest=digest, source_url=page.url)
    if existing:
        raise ConflictError(f"That page is already in this workspace as “{existing}”.")
    return _ingest(
        workspace_id=workspace_id,
        kind="url",
        display_name=display[:200],
        data=data,
        source_url=page.url,
        digest=digest,
    )


def _ingest(
    *, workspace_id: str, kind: str, display_name: str, data: bytes, source_url: str | None, digest: str
) -> dict:
    document_id = db.new_id()
    storage_name = f"{document_id}{STORAGE_EXT[kind]}"
    path = _store_path(storage_name)
    path.write_bytes(data)
    try:
        parsed = ingestion.parse(kind, path)
        chunks = ingestion.chunk(parsed)
        if not chunks:
            raise ValidationError("No readable text was found in this file")
        if len(chunks) > settings.max_chunks_per_document:
            raise ValidationError(
                "This document is too long to index "
                f"(over {settings.max_chunks_per_document} chunks). Try splitting it."
            )
        vectorstore.add_chunks(
            workspace_id=workspace_id,
            document_id=document_id,
            filename=display_name,
            kind=kind,
            chunks=chunks,
        )
        ready = settings.auto_summaries and llm.provider_status(llm.active_provider())[0]
        summary_status = "pending" if ready else "skipped"
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO documents (id, workspace_id, filename, kind, source_url, storage_name,
                       page_count, chunk_count, size_bytes, content_hash, ocr_pages, summary_status,
                       created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    document_id,
                    workspace_id,
                    display_name,
                    kind,
                    source_url,
                    storage_name,
                    parsed.page_count,
                    len(chunks),
                    len(data),
                    digest,
                    len(parsed.ocr_pages),
                    summary_status,
                    db.now(),
                ),
            )
            conn.executemany(
                "INSERT INTO ocr_layouts (document_id, page, lines) VALUES (?, ?, ?)",
                [(document_id, page, ocr.dump_lines(lines)) for page, lines in parsed.ocr_lines.items()],
            )
    except BaseException as exc:
        _cleanup(document_id, storage_name)
        # A search during the upload may have cached an index holding the removed chunks.
        keyword.invalidate(workspace_id)
        if isinstance(exc, sqlite3.IntegrityError) and "content_hash" in str(exc):
            # The same file finished uploading first in a parallel request.
            raise ConflictError("This file is already in this workspace.") from exc
        raise
    keyword.invalidate(workspace_id)
    logger.info("Indexed document %s (%s, %d chunks)", document_id, kind, len(chunks))
    return get_document(document_id)


def _cleanup(document_id: str, storage_name: str) -> None:
    try:
        vectorstore.delete_document(document_id)
    except Exception:
        logger.exception("Could not remove chunks for %s", document_id)
    try:
        _store_path(storage_name).unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove stored file for %s", document_id)


def delete_document(document_id: str) -> None:
    row = _get_row(document_id)
    vectorstore.delete_document(document_id)
    keyword.invalidate(row["workspace_id"])
    with db.connect() as conn:
        # Unreviewed drafts go with their document; approved tasks stay, without a source.
        conn.execute("DELETE FROM tasks WHERE document_id = ? AND status = 'draft'", (document_id,))
        conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
    try:
        _store_path(row["storage_name"]).unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove stored file for %s", document_id)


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
