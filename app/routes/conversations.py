"""Conversation endpoints, including the streaming chat endpoint."""

import re
from urllib.parse import quote

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import StreamingResponse

from app.config import settings
from app.limiter import limiter
from app.models.schemas import (
    ConversationIn,
    ConversationList,
    ConversationOut,
    ConversationRename,
    FeedbackIn,
    FeedbackOut,
    MessageIn,
    MessageList,
    ProposalOut,
    TaskOut,
)
from app.routes.deps import ConversationId, CurrentUser, MessageId, ProposalIdPath, WorkspaceId
from app.services import agent, audit, chat, conversations

router = APIRouter()


@router.get("/workspaces/{workspace_id}/conversations", response_model=ConversationList)
def list_conversations(workspace_id: WorkspaceId, user: CurrentUser) -> ConversationList:
    """The signed-in person's conversations: each one is private to whoever started it."""
    return ConversationList(conversations=conversations.list_conversations(workspace_id, user["id"]))


@router.post(
    "/workspaces/{workspace_id}/conversations",
    response_model=ConversationOut,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation(
    workspace_id: WorkspaceId, body: ConversationIn, user: CurrentUser
) -> ConversationOut:
    return ConversationOut(**conversations.create_conversation(workspace_id, body.title, user["id"]))


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
def rename_conversation(conversation_id: ConversationId, body: ConversationRename) -> ConversationOut:
    return ConversationOut(**conversations.rename_conversation(conversation_id, body.title))


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(conversation_id: ConversationId) -> Response:
    conversations.delete_conversation(conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/conversations/{conversation_id}/messages", response_model=MessageList)
def get_messages(conversation_id: ConversationId) -> MessageList:
    messages = conversations.get_messages(conversation_id)
    by_message: dict[int, list[dict]] = {}
    for proposal in agent.proposals_for([m["id"] for m in messages if m["role"] == "assistant"]):
        by_message.setdefault(proposal["message_id"], []).append(proposal)
    for m in messages:
        m["proposals"] = by_message.get(m["id"], [])
    return MessageList(messages=messages)


@router.post("/conversations/{conversation_id}/messages")
@limiter.limit(f"{settings.rate_limit_per_minute}/minute")
def send_message(request: Request, conversation_id: ConversationId, body: MessageIn) -> StreamingResponse:
    """Ask a question. Responds with a text/event-stream of sources, tokens and a final event."""
    turn = chat.prepare(
        conversation_id, body.query, body.document_ids, style=body.style, language=body.language
    )
    return StreamingResponse(
        chat.stream(turn),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/conversations/{conversation_id}/agent")
@limiter.limit("6/minute")  # each turn is several model calls
def ask_assistant(
    request: Request, conversation_id: ConversationId, body: MessageIn, user: CurrentUser
) -> StreamingResponse:
    """Ask the assistant, which can also look at the task board and propose task changes.
    Responds with a text/event-stream: step*, sources, token*, proposals, then done or error."""
    turn = agent.prepare(conversation_id, body.query, body.document_ids, user)
    return StreamingResponse(
        agent.stream(turn),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/proposals/{proposal_id}/apply", response_model=ProposalOut)
@limiter.limit("60/minute")
def apply_proposal(request: Request, proposal_id: ProposalIdPath, user: CurrentUser) -> ProposalOut:
    """Do what the assistant proposed, checked again now. Only the person who asked can."""
    result = agent.apply_proposal(proposal_id, user)
    proposal, task = result["proposal"], TaskOut(**result["task"])
    audit.record(
        "agent.applied",
        user_id=user["id"],
        target_type="task",
        target_id=task.id,
        detail={"tool": proposal["kind"], "fields": sorted(proposal["changes"])},
    )
    return ProposalOut(**proposal)


@router.post("/proposals/{proposal_id}/dismiss", response_model=ProposalOut)
@limiter.limit("60/minute")
def dismiss_proposal(request: Request, proposal_id: ProposalIdPath, user: CurrentUser) -> ProposalOut:
    proposal = agent.dismiss_proposal(proposal_id, user)
    audit.record(
        "agent.dismissed",
        user_id=user["id"],
        target_type="proposal",
        target_id=proposal_id,
        detail={"tool": proposal["kind"]},
    )
    return ProposalOut(**proposal)


@router.put("/messages/{message_id}/feedback", response_model=FeedbackOut)
@limiter.limit("60/minute")
def rate_answer(request: Request, message_id: MessageId, body: FeedbackIn) -> FeedbackOut:
    """Thumbs up or down on an answer; null clears it."""
    return FeedbackOut(**conversations.set_feedback(message_id, body.rating))


@router.get("/conversations/{conversation_id}/export")
def export_conversation(conversation_id: ConversationId) -> Response:
    text, filename = conversations.export_markdown(conversation_id)
    # HTTP headers are Latin-1, so send an ASCII name plus the real one (RFC 6266), which
    # keeps Arabic, Chinese or accented titles intact in every current browser.
    stem = filename.removesuffix(".md")
    fallback = " ".join(re.sub(r"[^A-Za-z0-9_\- ]", "", stem).split()) or "conversation"
    return Response(
        content=text,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{fallback}.md\"; filename*=UTF-8''{quote(filename)}"
            )
        },
    )
