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
)
from app.routes.deps import ConversationId, CurrentUser, MessageId, WorkspaceId
from app.services import chat, conversations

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
    return MessageList(messages=conversations.get_messages(conversation_id))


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
