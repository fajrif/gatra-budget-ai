from fastapi.testclient import TestClient

from tests.auth import USER_ID, bearer, make_token


def test_me_returns_the_token_owner(client: TestClient) -> None:
    response = client.get("/ai/v1/me", headers=bearer(make_token(role="admin")))
    assert response.status_code == 200
    assert response.json() == {
        "user_id": str(USER_ID),
        "email": "budi@example.com",
        "role": "admin",
        "is_admin": True,
    }


def test_me_needs_a_token(client: TestClient) -> None:
    assert client.get("/ai/v1/me").status_code == 401
