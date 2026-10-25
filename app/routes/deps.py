"""Shared route parameter types."""

from typing import Annotated

from fastapi import Path

from app.security import ID_PATTERN

WorkspaceId = Annotated[str, Path(pattern=ID_PATTERN, description="Workspace id")]
DocumentIdPath = Annotated[str, Path(pattern=ID_PATTERN, description="Document id")]
ConversationId = Annotated[str, Path(pattern=ID_PATTERN, description="Conversation id")]
TaskId = Annotated[str, Path(pattern=ID_PATTERN, description="Task id")]
