"""Signing in and out, the first admin, changing your own password, and your own data."""

import json

from fastapi import APIRouter, Request, Response

from app.config import settings
from app.errors import ValidationError
from app.limiter import limiter
from app.models.schemas import LoginIn, MeOut, PasswordChangeIn, SetupIn, UserOut
from app.routes.deps import CurrentUser
from app.services import accounts, audit

router = APIRouter()

# Over https the cookie is Secure and uses the __Host- prefix, which browsers only accept from
# the site itself, for the whole site, over https. Plain http works on your own computer.
# Named after the app's earlier name (Sentinel), kept so existing sessions stay signed in.
COOKIE = "sentinel_session"
SECURE_COOKIE = "__Host-sentinel_session"


def session_token(cookies: dict[str, str], secure: bool) -> str | None:
    """The session token. Over https only the __Host- cookie counts: a plain one could have
    been planted by a sibling subdomain or over http, to sign someone into another account."""
    if secure:
        return cookies.get(SECURE_COOKIE)
    return cookies.get(COOKIE)


def uses_secure_cookie(scheme: str) -> bool:
    return settings.is_production or scheme == "https"


def _secure(request: Request) -> bool:
    return uses_secure_cookie(request.url.scheme)


def _start_session(request: Request, response: Response, user: dict) -> None:
    # A new token at every sign-in, and the old one ended, so a planted cookie is never reused.
    accounts.end_session(session_token(request.cookies, _secure(request)))
    token, _ = accounts.create_session(user["id"])
    secure = _secure(request)
    response.set_cookie(
        SECURE_COOKIE if secure else COOKIE,
        token,
        max_age=int(accounts.SESSION_MAX.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/",
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
    response.delete_cookie(SECURE_COOKIE, path="/", httponly=True, samesite="strict", secure=True)


@router.get("/auth/me", response_model=MeOut)
def me(request: Request) -> MeOut:
    """Who is signed in, and whether the first admin still has to be created."""
    user = getattr(request.state, "user", None)
    if user:
        return MeOut(team_mode=settings.team_mode, setup_required=False, user=UserOut(**user))
    return MeOut(team_mode=settings.team_mode, setup_required=accounts.setup_required())


def _needs_team_mode() -> None:
    if not settings.team_mode:
        raise ValidationError(
            "Sign-in is off: this app is set up for one person. Set TEAM_MODE=true to use accounts."
        )


@router.post("/auth/setup", response_model=MeOut)
@limiter.limit("5/minute")
def setup(request: Request, response: Response, body: SetupIn) -> MeOut:
    """Create the first admin. Refused once any account exists."""
    _needs_team_mode()
    user = accounts.create_first_admin(body.email, body.name, body.password, body.setup_code)
    _start_session(request, response, user)
    audit.record("auth.setup", user_id=user["id"], target_type="user", target_id=user["id"])
    return MeOut(team_mode=True, setup_required=False, user=UserOut(**user))


@router.post("/auth/login", response_model=MeOut)
@limiter.limit("10/minute")
def login(request: Request, response: Response, body: LoginIn) -> MeOut:
    _needs_team_mode()
    try:
        user = accounts.authenticate(body.email, body.password, request.client.host if request.client else "")
    except accounts.SignInError:
        audit.record("auth.login_failed", user_id=None)
        raise
    _start_session(request, response, user)
    audit.record("auth.login", user_id=user["id"], target_type="user", target_id=user["id"])
    return MeOut(team_mode=True, setup_required=False, user=UserOut(**user))


@router.post("/auth/logout", status_code=204)
def logout(request: Request) -> Response:
    user = getattr(request.state, "user", None)
    accounts.end_session(session_token(request.cookies, _secure(request)))
    response = Response(status_code=204)
    _clear_cookies(response)
    if user:
        audit.record("auth.logout", user_id=user["id"], target_type="user", target_id=user["id"])
    return response


def export_response(data: dict, filename: str) -> Response:
    """A person's data as a JSON file to save, never cached."""
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


@router.get("/account/export")
@limiter.limit("10/minute")
def export_own_data(request: Request, user: CurrentUser) -> Response:
    """Everything the app holds about you, as a JSON file: your account, conversations, tasks,
    comments, questions sent to managers, notifications and activity."""
    data = accounts.export_person(user["id"])
    audit.record("account.exported", user_id=user["id"], target_type="user", target_id=user["id"])
    return export_response(data, "varro-my-data.json")


@router.post("/auth/password", status_code=204)
@limiter.limit("10/minute")
def change_password(request: Request, body: PasswordChangeIn, user: CurrentUser) -> Response:
    """Change your own password. Your other signed-in browsers are signed out."""
    _needs_team_mode()
    accounts.change_own_password(
        user["id"], body.current_password, body.new_password, getattr(request.state, "session_hash", None)
    )
    audit.record("auth.password_changed", user_id=user["id"], target_type="user", target_id=user["id"])
    return Response(status_code=204)
