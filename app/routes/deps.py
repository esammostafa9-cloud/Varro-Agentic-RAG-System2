"""Shared route parameter types.

Every id in a path is checked against the signed-in person here, so a route that takes a
`WorkspaceId`, `DocumentIdPath`, `ConversationId`, `TaskId` or `MessageId` can only reach what
that person may see. Ids they may not see are reported as not found. The `Writable...` and
`Managed...` kinds also need that role in the workspace (403 otherwise).
"""

from typing import Annotated

from fastapi import Depends, Path, Request

from app.errors import AuthRequiredError, ForbiddenError
from app.security import ID_PATTERN
from app.services import access


def current_user(request: Request) -> dict:
    """The signed-in person (set by the session middleware), or 401."""
    user = getattr(request.state, "user", None)
    if not user:
        raise AuthRequiredError("Sign in to continue.")
    return user


CurrentUser = Annotated[dict, Depends(current_user)]


def admin_user(user: CurrentUser) -> dict:
    if not access.is_admin(user):
        raise ForbiddenError("Only an admin can do this.")
    return user


AdminUser = Annotated[dict, Depends(admin_user)]


def _workspace(
    workspace_id: Annotated[str, Path(pattern=ID_PATTERN, description="Workspace id")], user: CurrentUser
) -> str:
    access.check_workspace(user, workspace_id)
    return workspace_id


def _document(
    document_id: Annotated[str, Path(pattern=ID_PATTERN, description="Document id")], user: CurrentUser
) -> str:
    access.check_document(user, document_id)
    return document_id


def _conversation(
    conversation_id: Annotated[str, Path(pattern=ID_PATTERN, description="Conversation id")],
    user: CurrentUser,
) -> str:
    access.check_conversation(user, conversation_id)
    return conversation_id


def _task(task_id: Annotated[str, Path(pattern=ID_PATTERN, description="Task id")], user: CurrentUser) -> str:
    access.check_task(user, task_id)
    return task_id


def _message(
    message_id: Annotated[int, Path(ge=1, le=2**53, description="Message id")], user: CurrentUser
) -> int:
    access.check_message(user, message_id)
    return message_id


WorkspaceId = Annotated[str, Depends(_workspace)]
DocumentIdPath = Annotated[str, Depends(_document)]
ConversationId = Annotated[str, Depends(_conversation)]
TaskId = Annotated[str, Depends(_task)]
MessageId = Annotated[int, Depends(_message)]


# Changing things needs a role in the workspace too (see access): 403 for a viewer.
def _writable_workspace(workspace_id: WorkspaceId, user: CurrentUser) -> str:
    access.require_role(user, workspace_id, "member")
    return workspace_id


def _managed_workspace(workspace_id: WorkspaceId, user: CurrentUser) -> str:
    access.require_role(user, workspace_id, "manager")
    return workspace_id


def _writable_document(document_id: DocumentIdPath, user: CurrentUser) -> str:
    access.require_role(user, access.workspace_of("documents", document_id) or "", "member")
    return document_id


WritableWorkspaceId = Annotated[str, Depends(_writable_workspace)]
ManagedWorkspaceId = Annotated[str, Depends(_managed_workspace)]
WritableDocumentId = Annotated[str, Depends(_writable_document)]
UserIdPath = Annotated[str, Path(pattern=ID_PATTERN, description="Person id")]
# Checked by the service: a proposal belongs to the person who asked for it.
ProposalIdPath = Annotated[str, Path(pattern=ID_PATTERN, description="Proposal id")]
