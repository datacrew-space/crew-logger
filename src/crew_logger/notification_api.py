"""A FastAPI router to see and pause notifications, behind your app's authentication.

Mount it on your own server::

    app.include_router(notification_router(policies, authenticate=current_user))

This module needs ``fastapi`` (the ``fastapi`` extra) and is not imported by ``crew_logger``
itself. The routes are plain functions, which FastAPI runs on a thread, so the SQLite record
never blocks the event loop. See ``docs/notification-policies.md``.
"""

__all__ = ["notification_router"]

from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from .client.exceptions import (
    NotPausableError,
    PauseEndError,
    PolicyConfigError,
    PolicyStoreError,
    UnknownPolicyKeyError,
)
from .logger import get_logger
from .notification_policies import (
    NotificationPause,
    NotificationPolicies,
    NotificationStatus,
)
from .notification_store import MAX_MINUTES


class PauseRequest(BaseModel):
    """How long to pause, as ``minutes`` or ``until``, and why. Who is asking is never read here."""

    minutes: float | None = Field(None, strict=True, gt=0, allow_inf_nan=False)
    until: AwareDatetime | None = None
    reason: str

    @field_validator("until", mode="before")
    @classmethod
    def _iso_8601(cls, value: object) -> datetime | None:
        # Pydantic alone would also read a number as seconds since 1970.
        if value is None:
            return None
        try:
            return datetime.fromisoformat(value)
        except (TypeError, ValueError) as err:
            # Not the parser's message: it repeats the value.
            raise ValueError("until must be an ISO 8601 time with a zone") from err

    @field_validator("reason")
    @classmethod
    def _storable(cls, value: str) -> str:
        # JSON can spell half of a surrogate pair, which the record cannot hold.
        try:
            value.encode()
        except UnicodeEncodeError as err:
            raise ValueError("reason must be valid Unicode text") from err
        return value

    @model_validator(mode="after")
    def _one_end(self) -> "PauseRequest":
        if (self.minutes is None) == (self.until is None):
            raise ValueError("give exactly one of minutes or until")
        return self


class _NoEcho(APIRoute):
    """Says what is wrong with a request without repeating any of it.

    FastAPI's own answer carries the rejected input, which may hold a secret.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def answer(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as error:
                problems = [
                    {"loc": list(problem["loc"]), "msg": problem["msg"]}
                    for problem in error.errors()
                ]
                return JSONResponse({"detail": problems}, status_code=422)

        return answer


@contextmanager
def _answering() -> Iterator[None]:
    """Turn a policy error into its HTTP answer. The messages are already redacted."""
    try:
        yield
    except UnknownPolicyKeyError as error:
        raise HTTPException(404, str(error)) from error
    except NotPausableError as error:
        raise HTTPException(409, str(error)) from error
    except PauseEndError as error:
        raise HTTPException(422, str(error)) from error
    except PolicyStoreError as error:
        get_logger().warning_sync(f"notification router: {error}")
        raise HTTPException(503, str(error)) from error


def notification_router(
    policies: NotificationPolicies, *, authenticate: Callable[..., Any]
) -> APIRouter:
    """The routes ``GET /notifications`` and ``PUT``/``DELETE /notifications/{key}/pause``.

    Args:
        policies: The policies the routes read and change.
        authenticate: A FastAPI dependency that raises for a caller who may not use these
            routes, and otherwise returns that caller's name. It is the only source of the
            name recorded with a pause. A result that is not a non-blank string is refused.

    Returns:
        APIRouter: To mount with ``app.include_router``.

    Raises:
        PolicyConfigError: ``authenticate`` is not callable.

    Example:
        >>> app.include_router(
        ...     notification_router(policies, authenticate=current_user), prefix="/api"
        ... )
    """
    if not callable(authenticate):
        raise PolicyConfigError(
            "notification_router needs an authentication dependency that returns the "
            "caller's name"
        )

    def caller(name: Annotated[Any, Depends(authenticate)]) -> str:
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(401, "authentication gave no caller name")
        return name

    router = APIRouter(route_class=_NoEcho)

    @router.get("/notifications", dependencies=[Depends(caller)])
    def list_notifications() -> list[NotificationStatus]:
        with _answering():
            return list(policies.status(datetime.now(UTC)))

    # ``:path`` so that a key holding a slash still matches.
    @router.put("/notifications/{key:path}/pause")
    def pause(
        key: str, body: PauseRequest, by: Annotated[str, Depends(caller)]
    ) -> NotificationPause:
        now = datetime.now(UTC)
        until = body.until
        if until is None:
            # Cut first: a huge number overflows. The policy cuts to its own longest.
            until = now + timedelta(minutes=min(body.minutes, MAX_MINUTES))
        with _answering():
            return policies.pause(key, until, by, body.reason, now)

    @router.delete("/notifications/{key:path}/pause", status_code=204)
    def resume(key: str, by: Annotated[str, Depends(caller)]) -> None:
        with _answering():
            policies.resume(key, by, datetime.now(UTC))

    return router
