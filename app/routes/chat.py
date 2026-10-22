"""Chat endpoint."""
import logging

from fastapi import APIRouter, HTTPException, Request, status
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config import settings
from app.models.schemas import ChatRequest, ChatResponse, SourceSnippet
from app.rag.chain import answer_query, clear_session
from app.rag.vectorstore import list_documents
from app.security import validate_query, validate_session_id

logger = logging.getLogger(__name__)
router = APIRouter()
limiter = Limiter(key_func=get_remote_address)


@router.post("/chat", response_model=ChatResponse)
@limiter.limit(f"{settings.rate_limit_per_minute}/minute")
async def chat(request: Request, body: ChatRequest) -> ChatResponse:
    """Ask a question against the knowledge base."""
    if not list_documents():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No documents in knowledge base. Upload a PDF first.",
        )

    query = validate_query(body.query)
    session_id = validate_session_id(body.session_id)

    try:
        answer, source_docs = answer_query(session_id, query)
    except Exception:
        logger.exception("RAG chain failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not generate an answer",
        )

    sources = []
    seen = set()
    for doc in source_docs[:4]:
        meta = doc.metadata or {}
        key = (meta.get("source"), meta.get("page"))
        if key in seen:
            continue
        seen.add(key)
        snippet = (doc.page_content or "").strip().replace("\n", " ")
        if len(snippet) > 280:
            snippet = snippet[:280] + "…"
        page_val = meta.get("page")
        try:
            page_int = int(page_val) + 1 if page_val is not None else None
        except (TypeError, ValueError):
            page_int = None
        sources.append(
            SourceSnippet(
                document=meta.get("source", "unknown"),
                page=page_int,
                snippet=snippet,
            )
        )

    return ChatResponse(answer=answer, sources=sources, session_id=session_id)


@router.post("/chat/reset")
@limiter.limit("30/minute")
async def reset_chat(request: Request, body: ChatRequest):
    """Clear conversation memory for a session."""
    session_id = validate_session_id(body.session_id)
    clear_session(session_id)
    return {"reset": True, "session_id": session_id}
