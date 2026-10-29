"""Task endpoints: the board, drafting tasks from a document, and reviewing the drafts.

What each person may change is decided by the tasks service (tasks.rights), from their role
in the workspace: these routes only pass the signed-in person along.
"""

from typing import Annotated

from fastapi import APIRouter, Request, Response, status
from fastapi import Path as PathParam

from app.limiter import limiter
from app.models.schemas import (
    BriefOut,
    CommentIn,
    DraftIn,
    DraftOut,
    MyTaskList,
    NotificationList,
    ReadIn,
    ReviewIn,
    RunOut,
    StepList,
    StepsIn,
    StepUpdate,
    TaskActivityOut,
    TaskCreate,
    TaskEventOut,
    TaskList,
    TaskOut,
    TaskUpdate,
)
from app.routes.deps import CurrentUser, DocumentIdPath, TaskId, WorkspaceId
from app.security import ID_PATTERN
from app.services import audit, inbox, task_activity, tasks
from app.services.agent import brief, runner

router = APIRouter()


@router.get("/workspaces/{workspace_id}/tasks", response_model=TaskList)
def list_tasks(workspace_id: WorkspaceId, user: CurrentUser) -> TaskList:
    """Every task in the workspace, drafts included (their status is "draft"). Each says what
    the person asking may change (`can`)."""
    return TaskList(tasks=tasks.list_tasks(workspace_id, user))


@router.post(
    "/workspaces/{workspace_id}/tasks",
    response_model=TaskOut,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("120/minute")
def create_task(request: Request, workspace_id: WorkspaceId, body: TaskCreate, user: CurrentUser) -> TaskOut:
    return TaskOut(**tasks.create_task(workspace_id, body.model_dump(exclude_unset=True), user))


@router.patch("/tasks/{task_id}", response_model=TaskOut)
@limiter.limit("240/minute")
def update_task(request: Request, task_id: TaskId, body: TaskUpdate, user: CurrentUser) -> TaskOut:
    """Change only the fields sent. A draft set to an open status counts as approved."""
    changes = body.model_dump(exclude_unset=True)
    task = tasks.update_task(task_id, changes, user)
    if "assignee" in changes or "assignee_id" in changes:
        audit.record(
            "task.assigned",
            user_id=user["id"],
            target_type="task",
            target_id=task_id,
            detail={"user": task["assignee"]},
        )
    else:
        audit.record(
            "task.updated",
            user_id=user["id"],
            target_type="task",
            target_id=task_id,
            detail={"fields": sorted(changes)},
        )
    return TaskOut(**task)


@router.post("/tasks/{task_id}/source-reviewed", response_model=TaskOut)
@limiter.limit("60/minute")
def source_reviewed(request: Request, task_id: TaskId, user: CurrentUser) -> TaskOut:
    """The task was checked against its source's new wording: clear the flag."""
    return TaskOut(**tasks.source_reviewed(task_id, user))


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("120/minute")
def delete_task(request: Request, task_id: TaskId, user: CurrentUser) -> Response:
    tasks.delete_task(task_id, user)
    audit.record("task.deleted", user_id=user["id"], target_type="task", target_id=task_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/workspaces/{workspace_id}/tasks/review", response_model=TaskList)
@limiter.limit("60/minute")
def review_drafts(request: Request, workspace_id: WorkspaceId, body: ReviewIn, user: CurrentUser) -> TaskList:
    """Approve drafts (as edited) and discard others in one go. Returns the approved tasks."""
    approved = tasks.review_drafts(
        workspace_id, [edit.model_dump() for edit in body.approve], body.discard, user
    )
    if approved or body.discard:
        audit.record(
            "task.reviewed",
            user_id=user["id"],
            target_type="workspace",
            target_id=workspace_id,
            detail={"count": len(approved), "status": f"{len(body.discard)} discarded"},
        )
    return TaskList(tasks=approved)


@router.post("/documents/{document_id}/task-drafts", response_model=DraftOut)
@limiter.limit("10/minute")
def draft_tasks(request: Request, document_id: DocumentIdPath, body: DraftIn, user: CurrentUser) -> DraftOut:
    """Have the model draft tasks from the document. They wait as drafts until reviewed."""
    return DraftOut(**tasks.draft_tasks(document_id, user, body.focus or None, body.start))


# ---------- A task's history, comments and checklist ----------

# Checked by the service: a step is reached through its task, which the person must see.
StepIdPath = Annotated[str, PathParam(pattern=ID_PATTERN, description="Step id")]


@router.get("/tasks/{task_id}/activity", response_model=TaskActivityOut)
def task_activity_log(task_id: TaskId, user: CurrentUser) -> TaskActivityOut:
    """What happened to the task, its comments (oldest first) and its checklist."""
    return TaskActivityOut(**task_activity.activity(task_id, user))


@router.post("/tasks/{task_id}/comments", response_model=TaskEventOut, status_code=status.HTTP_201_CREATED)
@limiter.limit("60/minute")
def comment_on_task(request: Request, task_id: TaskId, body: CommentIn, user: CurrentUser) -> TaskEventOut:
    return TaskEventOut(**task_activity.comment(task_id, user, body.body))


@router.post("/tasks/{task_id}/steps", response_model=StepList, status_code=status.HTTP_201_CREATED)
@limiter.limit("60/minute")
def add_steps(request: Request, task_id: TaskId, body: StepsIn, user: CurrentUser) -> StepList:
    return StepList(steps=task_activity.add_steps(task_id, user, body.steps))


@router.patch("/steps/{step_id}", response_model=StepList)
@limiter.limit("240/minute")
def update_step(request: Request, step_id: StepIdPath, body: StepUpdate, user: CurrentUser) -> StepList:
    return StepList(steps=task_activity.update_step(step_id, user, body.model_dump(exclude_unset=True)))


@router.delete("/steps/{step_id}", response_model=StepList)
@limiter.limit("120/minute")
def remove_step(request: Request, step_id: StepIdPath, user: CurrentUser) -> StepList:
    return StepList(steps=task_activity.remove_step(step_id, user))


# ---------- The signed-in person's tasks and notifications ----------


@router.get("/me/tasks", response_model=MyTaskList)
def my_tasks(user: CurrentUser) -> MyTaskList:
    """Tasks assigned to you, in every workspace you can open: open ones first, soonest due first."""
    return MyTaskList(tasks=inbox.my_tasks(user))


@router.get("/notifications", response_model=NotificationList)
def notifications(user: CurrentUser) -> NotificationList:
    return NotificationList(**inbox.notifications(user))


@router.post("/notifications/read", response_model=NotificationList)
@limiter.limit("120/minute")
def read_notifications(request: Request, body: ReadIn, user: CurrentUser) -> NotificationList:
    inbox.mark_read(user, body.ids)
    return NotificationList(**inbox.notifications(user))


# ---------- The agent's own work ----------


@router.post("/tasks/{task_id}/run", response_model=RunOut)
@limiter.limit("6/minute")  # each run is several model calls
def run_task(request: Request, task_id: TaskId, user: CurrentUser) -> RunOut:
    """Have the agent do a task given to it. Its result is posted on the task, which moves to
    Needs review (or Waiting, when the documents didn't have what it needed)."""
    done = runner.run_task(task_id, user)
    audit.record(
        "task.run",
        user_id=user["id"],
        target_type="task",
        target_id=task_id,
        detail={"status": done["task"]["status"]},
    )
    return RunOut(**done)


@router.get("/me/brief", response_model=BriefOut)
def todays_brief(user: CurrentUser) -> BriefOut:
    return BriefOut(**brief.current(user))


@router.post("/me/brief", response_model=BriefOut)
@limiter.limit("3/minute")
def write_brief(request: Request, user: CurrentUser) -> BriefOut:
    """Write today's brief from your open tasks (one model call), or return the one written today."""
    return BriefOut(**brief.write(user))
