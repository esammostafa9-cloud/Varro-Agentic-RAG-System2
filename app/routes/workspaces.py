"""Workspace endpoints."""

from typing import Annotated

from fastapi import APIRouter, Path, Request, Response, status

from app.limiter import limiter
from app.models.schemas import (
    InfoRequestIn,
    InfoRequestList,
    InfoRequestOut,
    OverviewOut,
    WorkspaceIn,
    WorkspaceList,
    WorkspaceOut,
)
from app.routes.deps import AdminUser, CurrentUser, ManagedWorkspaceId, WorkspaceId
from app.security import ID_PATTERN, check_english_question, clean_query, strip_invisible
from app.services import access, audit, overview, workspaces

router = APIRouter()


@router.get("/workspaces", response_model=WorkspaceList)
def list_workspaces(user: CurrentUser) -> WorkspaceList:
    """The workspaces the signed-in person may open (admins see them all)."""
    return WorkspaceList(
        workspaces=[
            {**ws, "role": access.workspace_role(user, ws["id"])} for ws in workspaces.list_workspaces(user)
        ]
    )


@router.post("/workspaces", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
@limiter.limit("20/minute")
def create_workspace(request: Request, body: WorkspaceIn, user: CurrentUser) -> WorkspaceOut:
    ws = workspaces.create_workspace(body.name, user["id"])
    audit.record(
        "workspace.created",
        user_id=user["id"],
        target_type="workspace",
        target_id=ws["id"],
        detail={"name": ws["name"]},
    )
    return WorkspaceOut(**ws, role=access.workspace_role(user, ws["id"]))


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def rename_workspace(workspace_id: ManagedWorkspaceId, body: WorkspaceIn, user: CurrentUser) -> WorkspaceOut:
    ws = workspaces.rename_workspace(workspace_id, body.name)
    audit.record(
        "workspace.renamed",
        user_id=user["id"],
        target_type="workspace",
        target_id=workspace_id,
        detail={"name": ws["name"]},
    )
    return WorkspaceOut(**ws, role=access.workspace_role(user, workspace_id))


@router.delete("/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workspace(workspace_id: WorkspaceId, user: AdminUser) -> Response:
    """Only admins delete workspaces: it removes everyone's documents and conversations in it."""
    name = workspaces.get_workspace(workspace_id)["name"]
    workspaces.delete_workspace(workspace_id)
    audit.record(
        "workspace.deleted",
        user_id=user["id"],
        target_type="workspace",
        target_id=workspace_id,
        detail={"name": name},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------- What managers see ----------


@router.get("/workspaces/{workspace_id}/overview", response_model=OverviewOut)
def workspace_overview(workspace_id: ManagedWorkspaceId) -> OverviewOut:
    """Each person's load, and the tasks that need attention (managers)."""
    return OverviewOut(**overview.team(workspace_id))


@router.post(
    "/workspaces/{workspace_id}/info-requests",
    response_model=InfoRequestOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("20/minute")
def ask_for_information(
    request: Request, workspace_id: WorkspaceId, body: InfoRequestIn, user: CurrentUser
) -> InfoRequestOut:
    """Send a question the documents didn't answer to the managers (anyone who can ask here)."""
    question = strip_invisible(clean_query(body.question))
    check_english_question(question)
    return InfoRequestOut(**overview.ask_for_information(workspace_id, user, question))


@router.get("/workspaces/{workspace_id}/info-requests", response_model=InfoRequestList)
def information_requests(workspace_id: ManagedWorkspaceId) -> InfoRequestList:
    return InfoRequestList(requests=overview.requests(workspace_id))


RequestIdPath = Annotated[str, Path(pattern=ID_PATTERN, description="Request id")]


@router.post("/info-requests/{request_id}/resolve", response_model=InfoRequestOut)
@limiter.limit("60/minute")
def resolve_request(request: Request, request_id: RequestIdPath, user: CurrentUser) -> InfoRequestOut:
    return InfoRequestOut(**overview.resolve(request_id, user))
