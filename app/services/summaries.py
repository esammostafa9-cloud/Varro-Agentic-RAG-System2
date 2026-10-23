"""Short document summaries and suggested questions, generated after upload."""

import json
import logging

from app import db
from app.errors import NotFoundError
from app.rag import llm, prompts, vectorstore
from app.services import documents

logger = logging.getLogger(__name__)

MAX_CHARS = 6000


def _set(
    document_id: str,
    status: str,
    summary: str | None = None,
    questions: list[str] | None = None,
) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE documents SET summary_status = ?, summary = ?, questions = ? WHERE id = ?",
            (status, summary, json.dumps(questions) if questions is not None else None, document_id),
        )


def summarize_document(document_id: str) -> dict:
    """Generate and store a summary. Never raises: failures are recorded on the document."""
    try:
        documents.get_document(document_id)
    except Exception:
        return {}
    try:
        model = llm.get_chat_model()
        text, used = [], 0
        for chunk in vectorstore.document_chunks(document_id, limit=12):
            if used >= MAX_CHARS:
                break
            piece = chunk.page_content[: MAX_CHARS - used]
            text.append(piece)
            used += len(piece)
        reply = model.invoke(prompts.build_summary_messages("\n\n".join(text)))
        summary, questions = prompts.parse_summary(str(reply.content))
        _set(document_id, "ready", summary, questions)
    except Exception as exc:
        # Log the error type only: messages from the model call could echo document text.
        logger.warning("Summary failed for document %s (%s)", document_id, type(exc).__name__)
        _set(document_id, "failed")
    try:
        return documents.get_document(document_id)
    except NotFoundError:  # deleted while the summary was being written
        return {}
