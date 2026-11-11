"""Admin endpoints: people, who can open which workspace, and the audit log."""

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app.config import settings
from app.errors import ValidationError
from app.limiter import limiter
from app.models.schemas import (
    AuditList,
    MemberList,
    MemberRoleIn,
    UserCreateIn,
    UserList,
    UserOut,
    UserUpdateIn,
)
from app.routes.auth import export_response
from app.routes.deps import AdminUser, CurrentUser, UserIdPath, WorkspaceId
from app.services import access, accounts, audit

router = APIRouter()


@router.get("/admin/users", response_model=UserList)
def list_users(admin: AdminUser) -> UserList:
    return UserList(users=accounts.list_users())


@router.post("/admin/users", response_model=UserOut, status_code=201)
@limiter.limit("30/minute")
def create_user(request: Request, body: UserCreateIn, admin: AdminUser) -> UserOut:
    if not settings.team_mode:
        # Accounts made in one-person mode would skip the setup screen when team mode starts.
        raise ValidationError("Turn on TEAM_MODE before adding people.")
    user = accounts.create_user(body.email, body.name, body.password, body.role)
    audit.record(
        "user.created",
        user_id=admin["id"],
        target_type="user",
        target_id=user["id"],
        detail={"name": user["name"], "role": user["role"]},
    )
    return UserOut(**user)


@router.patch("/admin/users/{user_id}", response_model=UserOut)
@limiter.limit("60/minute")
def update_user(request: Request, user_id: UserIdPath, body: UserUpdateIn, admin: AdminUser) -> UserOut:
    changes = body.model_dump(exclude_none=True)
    user = accounts.update_user(user_id, changes, acting_user_id=admin["id"])
    # The new password itself is never recorded, only that it was reset.
    fields = sorted("password" if k == "password" else k for k in changes)
    audit.record(
        "user.updated", user_id=admin["id"], target_type="user", target_id=user_id, detail={"fields": fields}
    )
    return UserOut(**user)


@router.get("/admin/users/{user_id}/export")
@limiter.limit("30/minute")
def export_user(request: Request, user_id: UserIdPath, admin: AdminUser) -> Response:
    """Everything the app holds about one person, as a JSON file: for a request to see their data."""
    data = accounts.export_person(user_id, open_only=False)
    audit.record("user.exported", user_id=admin["id"], target_type="user", target_id=user_id)
    return export_response(data, f"varro-person-{user_id[:6]}.json")


@router.delete("/admin/users/{user_id}", status_code=204)
@limiter.limit("30/minute")
def delete_user(request: Request, user_id: UserIdPath, admin: AdminUser) -> Response:
    """Erase a deactivated person (accounts.delete_person says what goes and what stays)."""
    accounts.delete_person(user_id, acting_user_id=admin["id"])
    # The name is gone from the log too: only the account's id is recorded.
    audit.record("user.deleted", user_id=admin["id"], target_type="user", target_id=user_id)
    return Response(status_code=204)


@router.get("/workspaces/{workspace_id}/people", response_model=MemberList)
def workspace_people(workspace_id: WorkspaceId, user: CurrentUser) -> MemberList:
    """Everyone who can open this workspace: who tasks can be assigned to. Emails are for
    managers (and admins); everyone else sees names and roles."""
    people = access.members(workspace_id)
    if not access.has_role(user, workspace_id, "manager"):
        people = [{**p, "email": ""} for p in people]
    return MemberList(members=people)


@router.put("/admin/workspaces/{workspace_id}/members/{user_id}", response_model=MemberList)
def add_member(
    workspace_id: WorkspaceId, user_id: UserIdPath, admin: AdminUser, body: MemberRoleIn | None = None
) -> MemberList:
    """Add someone to a workspace with a role (member by default), or change their role there."""
    person = accounts.get_user(user_id)
    if person["role"] == "admin":
        raise ValidationError("Admins can already open every workspace, as managers.")
    role = body.role if body else "member"
    access.add_member(workspace_id, user_id, role)
    audit.record(
        "workspace.member_added",
        user_id=admin["id"],
        target_type="workspace",
        target_id=workspace_id,
        detail={"user": person["name"], "role": role},
    )
    return MemberList(members=access.members(workspace_id))


@router.delete("/admin/workspaces/{workspace_id}/members/{user_id}", response_model=MemberList)
def remove_member(workspace_id: WorkspaceId, user_id: UserIdPath, admin: AdminUser) -> MemberList:
    person = accounts.get_user(user_id)
    access.remove_member(workspace_id, user_id)
    audit.record(
        "workspace.member_removed",
        user_id=admin["id"],
        target_type="workspace",
        target_id=workspace_id,
        detail={"user": person["name"]},
    )
    return MemberList(members=access.members(workspace_id))


@router.get("/admin/audit", response_model=AuditList)
def audit_log(
    admin: AdminUser,
    limit: Annotated[int, Query(ge=1, le=audit.PAGE_MAX)] = 100,
    before: Annotated[int | None, Query(ge=1)] = None,
    action: Annotated[str | None, Query(max_length=60, pattern=r"^[a-z_.]+$")] = None,
) -> AuditList:
    """Newest first; `before` (an entry id) pages back."""
    return AuditList(entries=audit.entries(limit=limit, before=before, action=action))
