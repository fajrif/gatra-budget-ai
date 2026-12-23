from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.security import decode_token, require_admin
from tests.auth import SECRET, USER_ID, bearer, make_token


def test_valid_token_returns_the_user(client: TestClient) -> None:
    response = client.get("/ai/v1/me", headers=bearer(make_token()))
    assert response.status_code == 200
    assert response.json() == {
        "user_id": str(USER_ID),
        "email": "budi@example.com",
        "role": "user",
        "is_admin": False,
    }


def test_missing_header_is_401(client: TestClient) -> None:
    response = client.get("/ai/v1/me")
    assert response.status_code == 401
    assert response.json() == {"detail": "Missing authorization header"}
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(make_token(secret="another-secret-of-at-least-32-bytes"), id="wrong-secret"),
        pytest.param(make_token(exp=datetime.now(UTC) - timedelta(minutes=1)), id="expired"),
        pytest.param(make_token(exp=None), id="no-exp"),
        pytest.param(make_token(role="superuser"), id="unknown-role"),
        pytest.param(make_token(user_id="not-a-uuid"), id="bad-user-id"),
        pytest.param(
            jwt.encode({"user_id": str(USER_ID), "role": "admin"}, "", "none"), id="alg-none"
        ),
        pytest.param("not-a-jwt", id="garbage"),
    ],
)
def test_bad_tokens_are_401(token: str, client: TestClient) -> None:
    response = client.get("/ai/v1/me", headers=bearer(token))
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid or expired token"}


async def test_require_admin_rejects_a_user() -> None:
    with pytest.raises(HTTPException) as exc_info:
        await require_admin(decode_token(make_token(role="user"), SECRET))
    assert exc_info.value.status_code == 403


async def test_require_admin_accepts_an_admin() -> None:
    admin = decode_token(make_token(role="admin"), SECRET)
    assert await require_admin(admin) == admin


def test_token_is_not_in_repr() -> None:
    token = make_token()
    assert token not in repr(decode_token(token, SECRET))
