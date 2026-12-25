"""Tokens like the backend's, for tests of authenticated routes."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

SECRET = "test-secret-with-at-least-32-bytes"  # HS256 keys should be >= 32 bytes
USER_ID = uuid.uuid4()


def make_token(secret: str = SECRET, **changes: Any) -> str:
    """A claim set to None is left out."""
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
