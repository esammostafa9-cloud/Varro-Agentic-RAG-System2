"""A new version of a document, and the tasks that cite the old one.

A new version is read like any document. Once it is ready, each task citing the old version is
checked against it: a passage that is still there word for word just moves to the new version;
one that changed is flagged "source changed", with the new wording beside the old (the excerpt
the task kept); one that is gone is flagged too, with no new wording. The people a flagged task
concerns are told. Then the old version is removed, so search finds one copy.
"""

import logging

from langchain_core.documents import Document

from app import db
from app.errors import NotFoundError
from app.rag import prompts
from app.security import addresses_ai
from app.services import documents, inbox, tasks

logger = logging.getLogger(__name__)

MATCH = 0.5  # share of the old excerpt's words a passage must have to count as its new wording


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _overlap(words: frozenset[str], text: str) -> float:
    return len(words & prompts.title_words(text)) / len(words) if words else 0.0


def finish(old_id: str, new_id: str) -> None:
    """The new version is ready: move or flag the old one's tasks, then remove the old one."""
    try:
        documents.get_document(old_id)
    except NotFoundError:
        return  # removed while the new version was read: nothing cites it any more
    chunks = [(c, _norm(c.page_content)) for c in _chunks(new_id)]  # normalised once
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE document_id = ?", (old_id,))]
    for task in rows:
        try:
            _move(task, new_id, chunks)
        except Exception as exc:  # the new version removed meanwhile, say: leave the old one
            logger.warning("Could not move task %s to %s (%s)", task["id"], new_id, type(exc).__name__)
            return
    documents.delete_document(old_id)
    logger.info("Document %s replaced %s; %d tasks checked", new_id, old_id, len(rows))


def _chunks(document_id: str) -> list[Document]:
    from app.rag import vectorstore  # local import: vectorstore loads the embeddings model

    return vectorstore.document_chunks(document_id)


def _place(chunk: Document) -> tuple[int, int | None]:
    return int(chunk.metadata.get("chunk_index", 0)), int(chunk.metadata.get("page") or 0) or None


def _move(task: dict, new_id: str, normalised: list[tuple[Document, str]]) -> None:
    chunks = [c for c, _ in normalised]
    excerpt = task["excerpt"] or ""
    wanted = _norm(excerpt).rstrip("…").strip()  # a long excerpt was shortened with "…"
    same = next((c for c, text in normalised if wanted and wanted in text), None)
    if same is not None or (not wanted and chunks):
        # Still there (or nothing to compare): only the place changes.
        chunk = same if same is not None else chunks[min(task["chunk_index"] or 0, len(chunks) - 1)]
        index, page = _place(chunk)
        with db.connect() as conn:
            conn.execute(
                "UPDATE tasks SET document_id = ?, chunk_index = ?, page = ? WHERE id = ?",
                (new_id, index, page, task["id"]),
            )
        return
    words = prompts.title_words(excerpt)
    best = max(chunks, key=lambda c: _overlap(words, c.page_content), default=None)
    new_excerpt, flagged = "", bool(task["flagged"])
    if best is not None and _overlap(words, best.page_content) >= MATCH:
        sentence = max(tasks.sentences(best.page_content) or [""], key=lambda s: _overlap(words, s))
        new_excerpt = sentence[: tasks.EXCERPT_CHARS]
        flagged = flagged or addresses_ai(new_excerpt)
        index, page = _place(best)
        place = (new_id, index, page)
    else:
        place = (None, None, None)  # the passage is gone from the new version
    with db.connect() as conn:
        conn.execute(
            "UPDATE tasks SET document_id = ?, chunk_index = ?, page = ?, source_changed = 1, "
            "new_excerpt = ?, flagged = ?, updated_at = ? WHERE id = ?",
            (*place, new_excerpt, 1 if flagged else 0, db.now(), task["id"]),
        )
        inbox.record(conn, task["id"], None, "source")
        if task["status"] != "draft":
            inbox.notify(conn, task, None, "source", inbox.concerned(task))
