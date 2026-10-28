"""Workspace endpoints."""

from fastapi import APIRouter, Response, status

from app.models.schemas import WorkspaceIn, WorkspaceList, WorkspaceOut
from app.routes.deps import AdminUser, CurrentUser, WorkspaceId
from app.services import audit, workspaces

router = APIRouter()


@router.get("/workspaces", response_model=WorkspaceList)
def list_workspaces(user: CurrentUser) -> WorkspaceList:
    """The workspaces the signed-in person may open (admins see them all)."""
    return WorkspaceList(workspaces=workspaces.list_workspaces(user))


@router.post("/workspaces", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
def create_workspace(body: WorkspaceIn, user: CurrentUser) -> WorkspaceOut:
    ws = workspaces.create_workspace(body.name, user["id"])
    audit.record(
        "workspace.created",
        user_id=user["id"],
        target_type="workspace",
        target_id=ws["id"],
        detail={"name": ws["name"]},
    )
    return WorkspaceOut(**ws)


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def rename_workspace(workspace_id: WorkspaceId, body: WorkspaceIn, user: CurrentUser) -> WorkspaceOut:
    ws = workspaces.rename_workspace(workspace_id, body.name)
    audit.record(
        "workspace.renamed",
        user_id=user["id"],
        target_type="workspace",
        target_id=workspace_id,
        detail={"name": ws["name"]},
    )
    return WorkspaceOut(**ws)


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
