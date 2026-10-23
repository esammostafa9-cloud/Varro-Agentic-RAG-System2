"""Add, list, read and remove documents. Originals stay on disk so sources can be shown."""

import json
import logging
from pathlib import Path

from app import db
from app.config import settings
from app.errors import NotFoundError, ValidationError
from app.rag import ingestion, keyword, llm, pdf, vectorstore, web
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


def add_upload(workspace_id: str, filename: str, data: bytes) -> dict:
    workspaces.get_workspace(workspace_id)
    kind = detect_kind(filename, data)
    return _ingest(
        workspace_id=workspace_id,
        kind=kind,
        display_name=sanitize_filename(filename),
        data=data,
        source_url=None,
    )


def add_url(workspace_id: str, url: str) -> dict:
    workspaces.get_workspace(workspace_id)
    page = web.fetch_page(url)
    display = sanitize_filename(page.title) if page.title else url
    text = (f"{page.title}\n\n" if page.title else "") + page.text
    return _ingest(
        workspace_id=workspace_id,
        kind="url",
        display_name=display[:200],
        data=text.encode("utf-8"),
        source_url=page.url,
    )


def _ingest(*, workspace_id: str, kind: str, display_name: str, data: bytes, source_url: str | None) -> dict:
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
        summary_status = "pending" if llm.provider_status(llm.active_provider())[0] else "skipped"
        with db.connect() as conn:
            conn.execute(
                """INSERT INTO documents (id, workspace_id, filename, kind, source_url, storage_name,
                       page_count, chunk_count, size_bytes, summary_status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
                    summary_status,
                    db.now(),
                ),
            )
    except BaseException:
        _cleanup(document_id, storage_name)
        # A search during the upload may have cached an index holding the removed chunks.
        keyword.invalidate(workspace_id)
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
        rects = pdf.find_highlights(
            _store_path(row["storage_name"]), page, int(meta.get("start", 0)), found.page_content
        )
        highlights = [{"x": r.x, "y": r.y, "w": r.w, "h": r.h} for r in rects]
    return {
        "document_id": document_id,
        "chunk_index": index,
        "page": page,
        "text": found.page_content,
        "highlights": highlights,
    }
