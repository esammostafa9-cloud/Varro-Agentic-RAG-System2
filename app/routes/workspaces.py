"""Workspace endpoints."""

from fastapi import APIRouter, Response, status

from app.models.schemas import WorkspaceIn, WorkspaceList, WorkspaceOut
from app.routes.deps import WorkspaceId
from app.services import workspaces

router = APIRouter()


@router.get("/workspaces", response_model=WorkspaceList)
def list_workspaces() -> WorkspaceList:
    return WorkspaceList(workspaces=workspaces.list_workspaces())


@router.post("/workspaces", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
def create_workspace(body: WorkspaceIn) -> WorkspaceOut:
    return WorkspaceOut(**workspaces.create_workspace(body.name))


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def rename_workspace(workspace_id: WorkspaceId, body: WorkspaceIn) -> WorkspaceOut:
    return WorkspaceOut(**workspaces.rename_workspace(workspace_id, body.name))


@router.delete("/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workspace(workspace_id: WorkspaceId) -> Response:
    workspaces.delete_workspace(workspace_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
