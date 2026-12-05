# Copyright (c) 2026 Hans Valerie
"""Local browser request boundaries; native local clients use the explicit header."""

from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class LocalRequests:
    """Enforce local browser trust before dispatching protected requests."""

    def __init__(self, app: ASGIApp) -> None:
        """Install the downstream ASGI app without taking ownership of its resources.

        Args:
            app: Downstream ASGI application.
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the loopback browser request boundary before invoking the downstream app.

        Args:
            scope: ASGI connection scope, including request method and headers for HTTP.
            receive: ASGI callable that receives messages from the server.
            send: ASGI callable that sends response messages.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        coordinator = scope.get("state", {}).get("coordinator")
        if coordinator is None:
            await self.app(scope, receive, send)
            return
        settings = coordinator.settings
        try:
            authority = urlsplit("//" + request.headers.get("host", ""))
            host = authority.hostname
            if (
                len(request.headers.getlist("host")) != 1
                or authority.username is not None
                or authority.password is not None
                or authority.path
                or authority.query
                or authority.fragment
                or authority.port == 0
            ):
                host = None
        except ValueError:
            host = None
        code = ""
        if host not in settings.allowed_hosts:
            code = "invalid_host"
        elif scope["path"].startswith("/api/") and (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            or scope["path"] == "/api/operations"
            or scope["path"].startswith("/api/operations/")
            or scope["path"].startswith("/api/distributed/")
        ):
            origin = request.headers.get("origin")
            if (
                request.headers.get("x-tachyron-request") != "1"
                or len(request.headers.getlist("x-tachyron-request")) != 1
                or len(request.headers.getlist("origin")) > 1
                or (origin is not None and origin not in settings.allowed_origins)
                or request.headers.get("sec-fetch-site") == "cross-site"
            ):
                code = "request_forbidden"
        if code:
            response = JSONResponse(
                {"detail": code}, status_code=403, headers={"Cache-Control": "no-store"}
            )
            await response(scope, receive, send)
        else:
            await self.app(scope, receive, send)
