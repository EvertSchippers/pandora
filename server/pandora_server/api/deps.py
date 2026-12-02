"""Dependencies shared by the routers: the wired application and bearer-token auth."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyQuery, HTTPAuthorizationCredentials, HTTPBearer

from pandora_server.app.annotations import AnnotationUseCases
from pandora_server.app.context import AppContext
from pandora_server.app.jobs import JobRunner
from pandora_server.app.solving import SolveUseCases
from pandora_server.app.videos import VideoUseCases


@dataclass
class Container:
    """Everything the API layer needs, wired once at startup."""

    ctx: AppContext
    runner: JobRunner
    videos: VideoUseCases
    annotations: AnnotationUseCases
    solves: SolveUseCases
    api_token: str | None = None
    close: Any = None  # optional callable releasing adapter resources


def get_container(request: Request) -> Container:
    container: Container | None = getattr(request.app.state, "container", None)
    if container is None:
        raise HTTPException(503, "server is starting")
    return container


_bearer = HTTPBearer(auto_error=False, description="`Authorization: Bearer <PANDORA_API_TOKEN>`")
_query_token = APIKeyQuery(
    name="access_token",
    auto_error=False,
    description="Same token as a query parameter (for <img> and EventSource)",
)


def require_auth(
    container: Container = Depends(get_container),
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),
    query_token: str | None = Depends(_query_token),
) -> None:
    expected = container.api_token
    if not expected:
        return
    supplied = bearer.credentials if bearer is not None else query_token
    if supplied is None or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(401, "missing or invalid API token", headers={"WWW-Authenticate": "Bearer"})


def video_uc(container: Container = Depends(get_container)) -> VideoUseCases:
    return container.videos


def annotation_uc(container: Container = Depends(get_container)) -> AnnotationUseCases:
    return container.annotations


def solve_uc(container: Container = Depends(get_container)) -> SolveUseCases:
    return container.solves
