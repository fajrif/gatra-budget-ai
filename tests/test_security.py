import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.core.security import AdminDep, UserDep, decode_token

SECRET = "test-secret-with-at-least-32-bytes"  # HS256 keys should be >= 32 bytes
USER_ID = uuid.uuid4()

# A small app just for these tests; the real /ai routes arrive in Segmen 7.
app = FastAPI()


@app.get("/me")
async def me(user: UserDep) -> dict[str, str]:
    return {"user_id": str(user.user_id), "role": user.role}


@app.get("/admin-only")
async def admin_only(user: AdminDep) -> dict[str, str]:
    return {"email": user.email}


app.dependency_overrides[get_settings] = lambda: Settings(jwt_secret=SecretStr(SECRET))
client = TestClient(app)


def make_token(secret: str = SECRET, **changes: Any) -> str:
    """A token like the backend's; a claim set to None is left out."""
    claims: dict[str, Any] = {
        "user_id": str(USER_ID),
        "email": "budi@example.com",
        "role": "user",
        "exp": datetime.now(UTC) + timedelta(hours=1),
    }
    claims.update(changes)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, secret, "HS256")


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_valid_token_returns_the_user() -> None:
    response = client.get("/me", headers=bearer(make_token()))
    assert response.status_code == 200
    assert response.json() == {"user_id": str(USER_ID), "role": "user"}


def test_missing_header_is_401() -> None:
    response = client.get("/me")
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
def test_bad_tokens_are_401(token: str) -> None:
    response = client.get("/me", headers=bearer(token))
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid or expired token"}


def test_admin_route_rejects_a_user_and_accepts_an_admin() -> None:
    assert client.get("/admin-only", headers=bearer(make_token(role="user"))).status_code == 403
    assert client.get("/admin-only", headers=bearer(make_token(role="admin"))).status_code == 200


def test_token_is_not_in_repr() -> None:
    token = make_token()
    assert token not in repr(decode_token(token, SECRET))
