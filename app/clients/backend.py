"""HTTP client for the Go backend.

Every call carries the requesting user's own JWT, so the backend's RBAC decides what the
user may see or change. There is no service account.
"""

from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx2
from fastapi import Depends

from app.core.config import Settings, get_settings


class BackendError(Exception):
    """The backend answered with an error status."""

    def __init__(self, status_code: int, message: str, payload: Any = None) -> None:
        super().__init__(f"{status_code}: {message}")
        self.status_code = status_code
        self.message = message
        self.payload = payload

    @property
    def errors(self) -> list[dict[str, Any]]:
        """The row errors of an import's 422 ({row, field, message}); empty otherwise."""
        if isinstance(self.payload, dict):
            return list(self.payload.get("errors") or [])
        return []


class BackendUnavailable(BackendError):
    """No answer (network error or timeout): the backend may or may not have done the work."""


class BackendClient:
    def __init__(self, http: httpx2.AsyncClient) -> None:
        self._http = http

    async def request(
        self,
        method: str,
        path: str,
        token: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """Send one request as the user and return the decoded JSON. Raises BackendError."""
        # Optional filters arrive as None; httpx2 would send them as an empty "?x=". Drop them.
        if params:
            params = {k: v for k, v in params.items() if v is not None}
        try:
            response = await self._http.request(
                method, path, params=params, json=json, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx2.RequestError as exc:
            raise BackendUnavailable(0, f"backend unreachable: {type(exc).__name__}") from exc

        try:
            payload = response.json() if response.content else None
        except ValueError:  # not JSON, e.g. an HTML 502 page from a proxy
            payload = response.text

        if response.is_success:
            return payload
        message = payload.get("error") if isinstance(payload, dict) else None
        raise BackendError(response.status_code, message or response.reason_phrase, payload)

    async def get(self, path: str, token: str, *, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, token, params=params)

    async def post(
        self, path: str, token: str, *, json: Any, params: dict[str, Any] | None = None
    ) -> Any:
        return await self.request("POST", path, token, params=params, json=json)


async def get_backend_client(
    settings: Annotated[Settings, Depends(get_settings, scope="lifespan")],
) -> AsyncIterator[BackendClient]:
    """Lifespan scope: one connection pool to the backend, shared by every request."""
    async with httpx2.AsyncClient(
        base_url=settings.backend_base_url,
        timeout=settings.backend_timeout_seconds,
        headers={"Accept": "application/json"},
    ) as http:
        yield BackendClient(http)


BackendDep = Annotated[BackendClient, Depends(get_backend_client, scope="lifespan")]
