"""Authentication: the frontend sends the backend's JWT; it is validated locally.

The token is HS256-signed with the backend's JWT_SECRET and carries `user_id`, `email`,
`role` and `exp`. The raw token is kept on the CurrentUser so backend calls can pass it
through (the backend then applies its own RBAC). Never log or store it.
"""

import uuid
from dataclasses import dataclass, field
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ALGORITHM = "HS256"

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    user_id: uuid.UUID
    email: str
    role: str
    token: str = field(repr=False)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class InvalidToken(Exception):
    pass


def decode_token(token: str, secret: str) -> CurrentUser:
    """Validate a backend JWT and return the user it names. Raises InvalidToken."""
    if not secret:
        raise InvalidToken("JWT_SECRET is not configured")
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            options={"require": ["exp"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidToken(str(exc)) from exc

    try:
        user_id = uuid.UUID(str(claims.get("user_id", "")))
    except ValueError as exc:
        raise InvalidToken("invalid user_id claim") from exc
    role = claims.get("role")
    if role not in ("admin", "user"):
        raise InvalidToken("invalid role claim")
    return CurrentUser(user_id=user_id, email=str(claims.get("email", "")), role=role, token=token)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Missing authorization header")
    secret = request.app.state.settings.jwt_secret.get_secret_value()
    try:
        return decode_token(credentials.credentials, secret)
    except InvalidToken as exc:
        raise _unauthorized("Invalid or expired token") from exc


async def require_admin(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


UserDep = Annotated[CurrentUser, Depends(get_current_user)]
AdminDep = Annotated[CurrentUser, Depends(require_admin)]
