"""FastAPI application factory, middleware and error handling."""

import base64
import binascii
import hmac
import logging
import mimetypes
import time
import traceback
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import anyio
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import __version__, db
from app.config import settings
from app.errors import AppError
from app.limiter import limiter
from app.routes import admin, auth, conversations, documents, health, tasks, workspaces

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
# At INFO these log every request URL (web pages, Groq, Ollama), and signed links carry tokens;
# the OpenAI SDK logs whole requests, prompts and passages included, at DEBUG.
for _name in ("httpx", "httpcore", "groq"):
    logging.getLogger(_name).setLevel(logging.WARNING)

# Windows can map .js to text/plain in the registry, which breaks ES modules under nosniff.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "font-src 'self'; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


API_DOCS_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Varro RAG API</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/vendor/swagger-ui/swagger-ui.css">
</head>
<body>
<div id="swagger-ui"></div>
<script src="/static/vendor/swagger-ui/swagger-ui-bundle.js"></script>
<script src="/static/js/api-docs.js"></script>
</body>
</html>
"""


class SecurityHeadersMiddleware:
    """Adds security headers to every response. Pure ASGI, so streaming isn't buffered."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.headers = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
            "Cross-Origin-Opener-Policy": "same-origin",
            "Content-Security-Policy": CONTENT_SECURITY_POLICY,
        }
        if settings.is_production:
            self.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in self.headers.items():
                    headers[key] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


class UnhandledErrorMiddleware:
    """Turn unexpected exceptions into a generic 500 inside the security-header layer.

    Starlette's own handler sits outside every middleware, so its 500s would miss the security
    headers, and the server would then log the exception message, which can quote document
    text. This logs the exception type and the stack frames only.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            # Locations only: even source lines can carry text (a literal in a raise, for example).
            stack = reversed(traceback.extract_tb(exc.__traceback__))
            frames = " <- ".join(f"{f.filename}:{f.lineno} in {f.name}" for f in stack)
            logger.error(
                "Unhandled %s on %s %s\n%s", type(exc).__name__, scope["method"], scope["path"], frames
            )
            if not started:
                response = JSONResponse({"detail": "Internal server error"}, status_code=500)
                await response(scope, receive, send)


class PasswordMiddleware:
    """Ask for APP_PASSWORD (HTTP Basic, any user name) before every page and API call.

    Only installed when a password is set, which production requires. Browsers remember the
    password for the site and send it with the app's own requests, so the frontend needs no
    changes. /api/health stays open for the host's health check; it reveals no content.
    """

    OPEN_PATHS = frozenset({"/api/health"})
    CHALLENGE = 'Basic realm="Varro RAG", charset="UTF-8"'
    # Wrong passwords from one address: after MAX_FAILURES in WINDOW seconds it is refused for
    # the rest of the window, so the password can't be guessed by brute force.
    MAX_FAILURES = 10
    WINDOW = 15 * 60
    MAX_TRACKED = 10_000  # addresses remembered at once, so the record itself stays small

    def __init__(self, app: ASGIApp, password: str) -> None:
        self.app = app
        self.password = password.encode("utf-8")
        self.failures: dict[str, list[float]] = {}

    def _recent(self, address: str, now: float) -> list[float]:
        times = [t for t in self.failures.get(address, ()) if now - t < self.WINDOW]
        if times:
            self.failures[address] = times
        else:
            self.failures.pop(address, None)
        return times

    def _authorized(self, header: str | None) -> bool:
        scheme, _, encoded = (header or "").partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return False
        _, sep, password = decoded.partition(b":")
        return bool(sep) and hmac.compare_digest(password, self.password)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        needs_password = scope["type"] == "http" and scope["path"] not in self.OPEN_PATHS
        if not needs_password:
            await self.app(scope, receive, send)
            return
        address = (scope.get("client") or ("unknown", 0))[0]
        now = time.monotonic()
        if len(self._recent(address, now)) >= self.MAX_FAILURES:
            headers = {"Retry-After": str(self.WINDOW)}
            response = JSONResponse(
                {"detail": "Too many wrong passwords. Try again in 15 minutes."},
                status_code=429,
                headers=headers,
            )
            await response(scope, receive, send)
            return
        header = Headers(scope=scope).get("authorization")
        if not self._authorized(header):
            if header:  # a wrong password, not a browser's first request asking for the prompt
                if len(self.failures) >= self.MAX_TRACKED and address not in self.failures:
                    self.failures.pop(next(iter(self.failures)))
                self.failures.setdefault(address, []).append(now)
            headers = {"WWW-Authenticate": self.CHALLENGE}
            response = JSONResponse({"detail": "Password required"}, status_code=401, headers=headers)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class SessionMiddleware:
    """Find who is signed in (from the session cookie) and refuse the API to everyone else.

    The page, its scripts and styles load without a session, so the sign-in screen can show;
    every /api route needs one except health, and the sign-in endpoints themselves. Routes read
    the person from request.state.user, and admin-only routes check its role.
    """

    OPEN_PATHS = frozenset(
        {"/api/health", "/api/auth/me", "/api/auth/login", "/api/auth/setup", "/api/auth/logout"}
    )
    # While an admin-set password is still in use, only these work: choosing a new one first.
    PASSWORD_PATHS = OPEN_PATHS | {"/api/auth/password"}

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from app.routes.auth import session_token, uses_secure_cookie
        from app.services import accounts

        if settings.team_mode:
            cookies = cookie_parser(Headers(scope=scope).get("cookie", ""))
            token = session_token(cookies, uses_secure_cookie(scope.get("scheme", "http")))
            found = await anyio.to_thread.run_sync(accounts.session_user, token) if token else None
        else:
            # One person uses this app: they are its owner and admin, with no sign-in.
            found = (await anyio.to_thread.run_sync(accounts.local_owner), None)
        state = scope.setdefault("state", {})
        state["user"], state["session_hash"] = found if found else (None, None)
        path = scope["path"]
        api = path.startswith("/api/") and scope["method"] != "OPTIONS"
        if found is None and api and path not in self.OPEN_PATHS:
            body = {"detail": "Sign in to continue.", "code": "auth_required"}
            await JSONResponse(body, status_code=401)(scope, receive, send)
            return
        if found and found[0].get("must_change_password") and api and path not in self.PASSWORD_PATHS:
            body = {"detail": "Choose a new password to continue.", "code": "password_change_required"}
            await JSONResponse(body, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class RequestSizeLimitMiddleware:
    """Rejects bodies larger than the upload limit before they are parsed or spooled.

    Content-Length is checked up front. Chunked bodies have none, so their bytes are also
    counted as they arrive.
    """

    OVERHEAD = 1024 * 1024  # room for multipart boundaries and form fields

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _message() -> str:
        return f"File exceeds the {settings.max_upload_size_mb} MB limit"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = settings.max_upload_bytes + self.OVERHEAD
        length = Headers(scope=scope).get("content-length")
        if length and length.isdigit() and int(length) > limit:
            await JSONResponse({"detail": self._message()}, status_code=413)(scope, receive, send)
            return

        received = 0

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # FastAPI re-raises HTTPExceptions from body parsing instead of turning them into 400s.
                    raise HTTPException(status_code=413, detail=self._message())
            return message

        await self.app(scope, counting_receive, send)


class RevalidatingStaticFiles(StaticFiles):
    """Static files that browsers must revalidate (cheap via ETag), so updates are never stale."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


class SameOriginWriteMiddleware:
    """Refuse state-changing requests sent by other websites.

    The app has no login, so CORS alone is not enough: a form or multipart POST from another
    site is a "simple" request that runs without a preflight. Browsers always attach an Origin
    header to such requests; tools like curl send none and are allowed.
    """

    SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in self.SAFE_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not self._allowed(origin, headers.get("host", "")):
                response = JSONResponse({"detail": "Cross-site request blocked"}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    @staticmethod
    def _allowed(origin: str, host: str) -> bool:
        if origin in settings.cors_origins:
            return True
        # Same origin on any port (Host is already checked by TrustedHostMiddleware).
        parts = urlsplit(origin)
        return parts.scheme in ("http", "https") and bool(host) and parts.netloc == host


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})


def refuse_unlocked_team_data() -> None:
    """Team mode is off on a database that has team accounts. Off, every visitor is the admin,
    which is fine on this computer alone; reachable from other machines with no password, it
    would hand the team's data to anyone, so the app won't start."""
    if settings.app_password is None and not set(settings.trusted_hosts) <= LOCAL_HOSTS:
        raise RuntimeError(
            "This database has team accounts, but TEAM_MODE is off and APP_PASSWORD is not set, "
            "while ALLOWED_HOSTS lets other machines in: anyone reaching the app would be its "
            "admin. Set TEAM_MODE=true (or APP_PASSWORD) and start again."
        )
    logger.warning(
        "Team mode is off: the accounts here are not used, and whoever uses this app is its admin."
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.rag import embeddings
    from app.services import preferences
    from app.services import workspaces as workspace_service

    db.init_db()
    workspace_service.ensure_default_workspace()
    preferences.apply_saved()
    from app.services import accounts

    if settings.team_mode:
        if accounts.setup_required():
            # Printed for whoever runs the server: the setup screen asks for it.
            logger.warning("Team mode needs a first admin. Setup code: %s", accounts.setup_code())
    elif accounts.count_users():
        refuse_unlocked_team_data()
    logger.info("Loading embeddings model (first run downloads it)...")
    try:
        await anyio.to_thread.run_sync(embeddings.get_embeddings)
        logger.info("Embeddings model ready")
    except Exception:
        logger.exception("Could not load the embeddings model; it will be retried on first use")
    if settings.rerank:
        # Load now so the first question isn't slow; failures are logged and retried later.
        from app.rag import reranker

        if await anyio.to_thread.run_sync(reranker.get_model) is not None:
            logger.info("Reranking model ready")
    # After the models load, so the worker doesn't load them a second time alongside.
    from app.services import documents as document_service

    resumed = document_service.resume_unfinished()
    if resumed:
        logger.info("Reading %d documents a restart interrupted", resumed)
    yield
    document_service.stop_workers()


async def _app_error(request: Request, exc: AppError) -> JSONResponse:
    body = {"detail": exc.detail}
    code = getattr(exc, "code", None)
    if code:
        body["code"] = code
    return JSONResponse(body, status_code=exc.status_code)


async def _rate_limited(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        {"detail": "Too many requests. Wait a minute and try again."},
        status_code=429,
        headers={"Retry-After": "60"},
    )


def create_app() -> FastAPI:
    app = FastAPI(
        title="Varro RAG",
        description="Local-first, citation-grounded question answering over your documents",
        version=__version__,
        docs_url=None,  # FastAPI's page loads Swagger UI from a CDN with an inline script; see below
        redoc_url=None,
        openapi_url=None if settings.is_production else "/api/openapi.json",
        lifespan=lifespan,
    )

    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limited)
    app.add_exception_handler(AppError, _app_error)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(SessionMiddleware)
    app.add_middleware(SameOriginWriteMiddleware)
    app.add_middleware(RequestSizeLimitMiddleware)
    if settings.app_password is not None:
        # Before the size limit, so strangers can't even start an upload.
        app.add_middleware(PasswordMiddleware, password=settings.app_password.get_secret_value())
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)

    routers = (
        auth.router,
        admin.router,
        health.router,
        workspaces.router,
        documents.router,
        conversations.router,
    )
    for router in (*routers, tasks.router):
        app.include_router(router, prefix="/api")

    static_dir = settings.static_dir
    if static_dir.exists():
        app.mount("/static", RevalidatingStaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})

        if not settings.is_production:
            # Swagger UI served by the app itself, so it works under the strict CSP.
            @app.get("/api/docs", include_in_schema=False)
            def api_docs() -> HTMLResponse:
                return HTMLResponse(API_DOCS_PAGE, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
