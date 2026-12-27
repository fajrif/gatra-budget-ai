"""A stand-in for the Go backend: canned JSON per path, and a record of every request."""

from collections.abc import Callable
from typing import Any

import httpx2

type Handler = Callable[[httpx2.Request], httpx2.Response]


class FakeBackend:
    def __init__(self) -> None:
        self.replies: dict[str, tuple[int, Any]] = {}
        self.handlers: dict[str, Handler] = {}
        self.requests: list[httpx2.Request] = []

    def reply(self, path: str, payload: Any, status_code: int = 200) -> None:
        """Answer every request to this path (e.g. "/api/projects") with this JSON."""
        self.replies[path] = (status_code, payload)

    def handle(self, path: str, handler: Handler) -> None:
        """Answer requests to this path with handler; it may raise httpx2.RequestError, as
        a request that gets no answer does."""
        self.handlers[path] = handler

    def client(self) -> httpx2.AsyncClient:
        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            if handler := self.handlers.get(request.url.path):
                return handler(request)
            status_code, payload = self.replies.get(request.url.path, (404, {"error": "Not found"}))
            return httpx2.Response(status_code, json=payload)

        return httpx2.AsyncClient(
            base_url="http://backend.test", transport=httpx2.MockTransport(handle)
        )
