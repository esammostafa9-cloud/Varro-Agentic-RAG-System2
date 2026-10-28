"""Domain errors. Services raise these; app/main.py turns them into JSON responses."""


class AppError(Exception):
    """Base class. `detail` is safe to show to the user."""

    status_code = 500

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class ValidationError(AppError):
    status_code = 400


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class PayloadTooLargeError(AppError):
    status_code = 413


class UpstreamError(AppError):
    """The language model answered, but not with something the app can use."""

    status_code = 502


class UnavailableError(AppError):
    """A required service (such as the language model) is not set up or reachable."""

    status_code = 503


class AuthRequiredError(AppError):
    """No one is signed in (or the session ended). The browser shows the sign-in screen."""

    status_code = 401
    code = "auth_required"


class ForbiddenError(AppError):
    """Signed in, but this needs an admin."""

    status_code = 403
