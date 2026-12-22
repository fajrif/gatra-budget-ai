"""HTTP client for the Go backend. Every call carries the requesting user's own JWT,
so the backend's RBAC decides what the user may see or change. No service account.
"""

from typing import Any

import httpx

# Import template kind -> backend import endpoint.
IMPORT_PATHS: dict[str, str] = {
    "projects": "/api/projects/import",
    "transactions": "/api/transactions/import",
    "cost_operations": "/api/cost-operations/import",
    "invoices": "/api/invoices/import",
}


class BackendError(Exception):
    """A non-2xx answer (or no answer) from the backend."""

    def __init__(self, status_code: int, message: str, payload: Any = None) -> None:
        super().__init__(f"{status_code}: {message}")
        self.status_code = status_code
        self.message = message
        self.payload = payload


class BackendUnavailable(BackendError):
    """Network error or timeout: the request may or may not have been processed."""


class BackendUnauthorized(BackendError):
    pass


class BackendForbidden(BackendError):
    pass


class BackendNotFound(BackendError):
    pass


class BackendValidationError(BackendError):
    """422 from an import: `errors` is the list of {row, field, message}."""

    @property
    def errors(self) -> list[dict[str, Any]]:
        if isinstance(self.payload, dict):
            return list(self.payload.get("errors") or [])
        return []


_ERRORS: dict[int, type[BackendError]] = {
    401: BackendUnauthorized,
    403: BackendForbidden,
    404: BackendNotFound,
    422: BackendValidationError,
}


class BackendClient:
    def __init__(self, base_url: str, timeout: float = 30, *, transport: Any = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def request(
        self,
        method: str,
        path: str,
        token: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        try:
            response = await self._http.request(
                method,
                path,
                params=_clean_params(params),
                json=json,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise BackendUnavailable(0, f"backend unreachable: {type(exc).__name__}") from exc

        payload: Any
        try:
            payload = response.json() if response.content else None
        except ValueError:
            payload = response.text

        if response.is_success:
            return payload
        message = payload.get("error") if isinstance(payload, dict) else None
        error_cls = _ERRORS.get(response.status_code, BackendError)
        raise error_cls(response.status_code, message or response.reason_phrase, payload)

    async def get(self, path: str, token: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, token, params=params)

    async def import_rows(
        self, kind: str, rows: list[dict[str, Any]], token: str, *, dry_run: bool = False
    ) -> dict[str, Any]:
        """POST rows to the backend import endpoint (all-or-nothing on the backend side)."""
        path = IMPORT_PATHS[kind]
        params = {"dry_run": "true"} if dry_run else None
        return await self.request("POST", path, token, params=params, json={"rows": rows})


def _clean_params(params: dict[str, Any] | None) -> dict[str, Any] | None:
    if not params:
        return None
    return {k: v for k, v in params.items() if v is not None and v != ""}
