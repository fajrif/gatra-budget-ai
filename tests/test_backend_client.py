import httpx2
import pytest

from app.clients.backend import BackendClient, BackendError, BackendUnavailable

BASE_URL = "http://backend.test"
TOKEN = "the-users-jwt"


async def test_get_sends_the_users_token_and_returns_json() -> None:
    sent: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json={"data": [{"id": 1}]})

    client = BackendClient(
        httpx2.AsyncClient(base_url=BASE_URL, transport=httpx2.MockTransport(handler))
    )

    params = {"page": 1, "project_id": None}
    result = await client.get("/api/projects", TOKEN, params=params)

    assert result == {"data": [{"id": 1}]}
    assert sent[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert str(sent[0].url) == f"{BASE_URL}/api/projects?page=1"  # the None filter is left out


async def test_error_status_carries_the_backends_message() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"error": "Admin access required"})

    client = BackendClient(
        httpx2.AsyncClient(base_url=BASE_URL, transport=httpx2.MockTransport(handler))
    )

    with pytest.raises(BackendError) as exc_info:
        await client.get("/api/reports/monthly", TOKEN)

    assert exc_info.value.status_code == 403
    assert exc_info.value.message == "Admin access required"


async def test_import_422_exposes_the_row_errors() -> None:
    errors = [{"row": 2, "field": "no_sp2k", "message": "No SP2K wajib diisi"}]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(422, json={"error": "Validasi import gagal", "errors": errors})

    client = BackendClient(
        httpx2.AsyncClient(base_url=BASE_URL, transport=httpx2.MockTransport(handler))
    )

    with pytest.raises(BackendError) as exc_info:
        await client.post(
            "/api/projects/import", TOKEN, json={"rows": []}, params={"dry_run": "true"}
        )

    assert exc_info.value.errors == errors


async def test_non_json_error_falls_back_to_the_reason_phrase() -> None:
    def _bad_gateway(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(502, text="<html>Bad Gateway</html>")

    client = BackendClient(
        httpx2.AsyncClient(base_url=BASE_URL, transport=httpx2.MockTransport(_bad_gateway))
    )

    with pytest.raises(BackendError) as exc_info:
        await client.get("/api/projects", TOKEN)

    assert exc_info.value.message == "Bad Gateway"


async def test_no_answer_raises_backend_unavailable() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    client = BackendClient(
        httpx2.AsyncClient(base_url=BASE_URL, transport=httpx2.MockTransport(handler))
    )

    with pytest.raises(BackendUnavailable):
        await client.get("/api/projects", TOKEN)
