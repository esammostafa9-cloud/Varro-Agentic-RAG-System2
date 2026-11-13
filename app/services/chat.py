"""Answer a question: plan the search, retrieve passages, stream a cited answer, save it.

`prepare` does all the checks and the retrieval before any bytes are sent, so input errors come
back as normal HTTP errors. `stream` then yields Server-Sent Events:

    sources -> token* -> done        (or)        sources -> token* -> error
"""

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field

import groq
import httpx
from langchain_core.language_models.chat_models import BaseChatModel

from app.config import settings
from app.errors import ValidationError
from app.rag import llm, prompts, retrieval
from app.security import addresses_ai, check_english_question, clean_query
from app.services import conversations, documents, usage

logger = logging.getLogger(__name__)

SNIPPET_CHARS = 280
RESEARCH_EXTRA = 2  # passages a research round may always add, even when the budget is full


@dataclass(frozen=True)
class Passage:
    n: int
    document_id: str
    filename: str
    kind: str
    page: int | None
    chunk_index: int
    text: str
    marked: bool = False  # from a note saved after reading text that spoke to an AI

    def public(self) -> dict:
        snippet = " ".join(self.text.split())
        if len(snippet) > SNIPPET_CHARS:
            snippet = snippet[:SNIPPET_CHARS].rsplit(" ", 1)[0] + "…"
        return {
            "n": self.n,
            "document_id": self.document_id,
            "filename": self.filename,
            "kind": self.kind,
            "page": self.page,
            "chunk_index": self.chunk_index,
            "snippet": snippet,
            # Text aimed at an AI inside a document is how prompt injections arrive: say so.
            "flagged": self.marked or addresses_ai(self.text),
        }


@dataclass(frozen=True)
class PreparedTurn:
    conversation_id: str
    question: str
    passages: list[Passage]
    history: list[tuple[str, str]]
    model: BaseChatModel
    # What a research round needs to search again.
    workspace_id: str = ""
    document_ids: list[str] | None = None
    queries: tuple[str, ...] = ()
    style: str = "balanced"
    meter: usage.Meter = field(default_factory=usage.Meter)  # this answer's model calls


def _to_passages(hits, first: int = 1) -> list[Passage]:
    passages = []
    for doc in hits:
        meta = doc.metadata
        passages.append(
            Passage(
                n=first + len(passages),
                document_id=meta["document_id"],
                filename=meta.get("filename", "document"),
                kind=meta.get("kind", "txt"),
                page=int(meta.get("page") or 0) or None,
                chunk_index=int(meta.get("chunk_index", 0)),
                text=doc.page_content,
                marked=bool(meta.get("marked")),
            )
        )
    return passages


def prepare(
    conversation_id: str,
    query: str,
    document_ids: list[str] | None,
    *,
    style: str = "balanced",
    provider: str | None = None,
) -> PreparedTurn:
    """`provider` answers this turn (the person's own choice); None uses the default."""
    conversation = conversations.get_conversation(conversation_id)
    question = clean_query(query)
    check_english_question(question)
    workspace_id = conversation["workspace_id"]

    if documents.count_documents(workspace_id) == 0:
        raise ValidationError("This workspace has no documents yet. Upload a file first.")
    if document_ids and not documents.ids_in_workspace(workspace_id, document_ids):
        raise ValidationError("Some selected documents are not in this workspace")

    model = llm.get_chat_model(provider)
    meter = usage.Meter()
    history = conversations.recent_history(conversation_id, settings.history_turns)

    # Plan the search: make follow-ups standalone, and split multi-part questions so each part
    # gets its own search. One short model call, made only when it can help.
    queries = [question]
    if history or (settings.query_planning and prompts.may_have_parts(question)):
        try:
            reply = model.invoke(
                prompts.build_plan_messages(history, question), config={"callbacks": [meter]}
            )
            queries = prompts.parse_plan(str(reply.content), fallback=question)
        except Exception as exc:
            # Retrieval still works with the raw question; the answer call will surface real errors.
            logger.warning("Could not plan the search (%s)", type(exc).__name__)
        if not settings.query_planning:
            queries = queries[:1]  # follow-ups are still made standalone, but never split

    hits = retrieval.retrieve_many(queries, workspace_id, document_ids or None, settings.retrieval_k)
    return PreparedTurn(
        conversation_id,
        question,
        _to_passages(hits),
        history,
        model,
        workspace_id=workspace_id,
        document_ids=document_ids or None,
        queries=tuple(queries),
        style=style,
        meter=meter,
    )


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def friendly_error(exc: Exception, fallback: str = "Could not generate an answer. Please try again.") -> str:
    """What to tell the person when a model call fails; `fallback` for errors with no better advice."""
    if isinstance(exc, groq.AuthenticationError):
        return "The Groq API key was rejected. Check it in Settings."
    if isinstance(exc, groq.RateLimitError):
        return "Groq's rate limit was reached. Wait a minute and try again."
    # Timeouts first: the SDKs' timeout errors are kinds of connection error.
    if isinstance(exc, groq.APITimeoutError | httpx.TimeoutException):
        return "The model took too long to answer. Please try again."
    if isinstance(exc, groq.APIConnectionError):
        return "Could not reach Groq. Check your internet connection."
    if isinstance(exc, groq.NotFoundError):
        return "Groq doesn't offer the chosen model. Choose another in Settings."
    if isinstance(exc, httpx.ConnectError | ConnectionError):
        return f"Could not reach Ollama at {llm.config('ollama').base_url}. Is it running?"
    return fallback


def _answer(turn: PreparedTurn, passages: list[Passage], parts: list[str]):
    """Stream one answer over `passages`, collecting its text in `parts`. Returns True when the
    model stopped at its length limit."""
    if not passages:
        return False
    cut = False
    messages = prompts.build_answer_messages(
        [(p.n, p.filename, p.page, p.text) for p in passages],
        turn.history,
        turn.question,
        style=turn.style,
    )
    for chunk in turn.model.stream(messages, config={"callbacks": [turn.meter]}):
        text = chunk.content if isinstance(chunk.content, str) else ""
        if text:
            parts.append(text)
            yield _sse("token", {"text": text})
        meta = getattr(chunk, "response_metadata", None) or {}
        cut = cut or (meta.get("finish_reason") or meta.get("done_reason")) == "length"
    return cut


def _research(turn: PreparedTurn, passages: list[Passage], answer: str) -> list[Passage] | None:
    """One more search when the answer refused or named a missing part; None if nothing new.

    It searches for the missing part (if named) and the planned queries again, ranked by the
    hybrid order without the reranker: a different view from the first search, which already
    gave the reranker's best.
    """
    gap = prompts.missing_part(answer)
    if not (gap or prompts.is_refusal(answer)):
        return None
    queries = list(dict.fromkeys(([gap] if gap else []) + list(turn.queries or (turn.question,))))
    try:
        hits = retrieval.retrieve_many(
            queries[: prompts.MAX_PLAN_QUERIES],
            turn.workspace_id,
            turn.document_ids,
            settings.retrieval_k,
            rerank=False,
        )
    except Exception as exc:
        logger.warning("Research search failed (%s)", type(exc).__name__)
        return None
    known = {(p.document_id, p.chunk_index) for p in passages}
    new = [h for h in hits if (h.metadata["document_id"], int(h.metadata.get("chunk_index", 0))) not in known]
    if not new:
        return None
    new = new[: max(RESEARCH_EXTRA, retrieval.MAX_PASSAGES - len(passages))]
    kept = passages[: retrieval.MAX_PASSAGES - len(new)]
    return kept + _to_passages(new, first=len(kept) + 1)


def stream(turn: PreparedTurn) -> Iterator[str]:
    passages = turn.passages
    yield _sse("sources", {"sources": [p.public() for p in passages]})

    parts: list[str] = []
    try:
        cut = yield from _answer(turn, passages, parts)
        wider = _research(turn, passages, "".join(parts).strip()) if settings.research else None
        if wider:
            # The first answer fell short: show a second, wider search and answer again (once).
            passages, parts = wider, []
            yield _sse("research", {"detail": "Searching further"})
            yield _sse("sources", {"sources": [p.public() for p in passages]})
            cut = yield from _answer(turn, passages, parts)
    except Exception as exc:
        logger.warning("Answer generation failed (%s)", type(exc).__name__)
        yield _sse("error", {"detail": friendly_error(exc)})
        return
    if cut and not "".join(parts).strip():
        yield _sse("error", {"detail": prompts.OUT_OF_ROOM})
        return
    if cut:
        note = f"\n\n{prompts.CUT_SHORT}"
        parts.append(note)
        yield _sse("token", {"text": note})
    elif not "".join(parts).strip():
        # No passages, or the model sent nothing: say so rather than show an empty answer.
        parts = [prompts.NOT_FOUND]
        yield _sse("token", {"text": prompts.NOT_FOUND})
    elif prompts.claims_action("".join(parts)):
        note = f"\n\n{prompts.ANSWERS_ONLY_READ}"
        parts.append(note)
        yield _sse("token", {"text": note})

    # The tokens are out, so from here a failure must still end the stream with an event.
    try:
        # Store citations in one plain form, whatever bracket style the model used.
        answer = prompts.normalize_citations("".join(parts).strip())
        cited = prompts.extract_citations(answer, len(passages))
        sources = [{**p.public(), "cited": p.n in cited} for p in passages]
        spent = turn.meter.summary()
        saved = conversations.add_exchange(turn.conversation_id, turn.question, answer, sources, spent)
    except Exception as exc:
        logger.warning("Could not save answer for %s (%s)", turn.conversation_id, type(exc).__name__)
        yield _sse("error", {"detail": "The answer could not be saved. Please try again."})
        return
    done = {"message_id": saved["message_id"], "title": saved["title"], "cited": cited, "usage": spent}
    yield _sse("done", done)
