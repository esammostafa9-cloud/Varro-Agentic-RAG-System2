"""Task endpoints: the board, drafting tasks from a document, and reviewing the drafts."""

from fastapi import APIRouter, Request, Response, status

from app.limiter import limiter
from app.models.schemas import DraftIn, DraftOut, ReviewIn, TaskCreate, TaskList, TaskOut, TaskUpdate
from app.routes.deps import DocumentIdPath, TaskId, WorkspaceId
from app.services import tasks

router = APIRouter()


@router.get("/workspaces/{workspace_id}/tasks", response_model=TaskList)
def list_tasks(workspace_id: WorkspaceId) -> TaskList:
    """Every task in the workspace, drafts included (their status is "draft")."""
    return TaskList(tasks=tasks.list_tasks(workspace_id))


@router.post(
    "/workspaces/{workspace_id}/tasks",
    response_model=TaskOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("120/minute")
def create_task(request: Request, workspace_id: WorkspaceId, body: TaskCreate) -> TaskOut:
    return TaskOut(**tasks.create_task(workspace_id, body.model_dump()))


@router.patch("/tasks/{task_id}", response_model=TaskOut)
def update_task(task_id: TaskId, body: TaskUpdate) -> TaskOut:
    """Change only the fields sent. A draft set to an open status counts as approved."""
    return TaskOut(**tasks.update_task(task_id, body.model_dump(exclude_unset=True)))


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(task_id: TaskId) -> Response:
    tasks.delete_task(task_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/workspaces/{workspace_id}/tasks/review", response_model=TaskList)
def review_drafts(workspace_id: WorkspaceId, body: ReviewIn) -> TaskList:
    """Approve drafts (as edited) and discard others in one go. Returns the approved tasks."""
    approved = tasks.review_drafts(workspace_id, [edit.model_dump() for edit in body.approve], body.discard)
    return TaskList(tasks=approved)


@router.post("/documents/{document_id}/task-drafts", response_model=DraftOut)
@limiter.limit("10/minute")
def draft_tasks(request: Request, document_id: DocumentIdPath, body: DraftIn) -> DraftOut:
    """Have the model draft tasks from the document. They wait as drafts until reviewed."""
    return DraftOut(**tasks.draft_tasks(document_id, body.focus or None, body.start))
