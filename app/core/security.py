"""Authentication: the frontend sends the backend's JWT and it is validated here.

The backend signs it with HS256 and JWT_SECRET; it carries user_id, email, role and exp.
The raw token stays on CurrentUser so calls to the backend can pass it on (the backend then
applies its own RBAC). Never log or store it.
"""

import uuid
from dataclasses import dataclass, field
from typing import Annotated, Literal

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings

ALGORITHM = "HS256"

Role = Literal["admin", "user"]

# auto_error=False: no header gives None, so we send the 401 ourselves (backend wording).
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    user_id: uuid.UUID
    email: str
    role: Role
    token: str = field(repr=False)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class InvalidTokenError(Exception):
    pass


def decode_token(token: str, secret: str) -> CurrentUser:
    """Validate a backend JWT and return the user it names. Raises InvalidTokenError."""
    try:
        claims = jwt.decode(token, secret, algorithms=[ALGORITHM], options={"require": ["exp"]})
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(str(exc)) from exc

    try:
        user_id = uuid.UUID(str(claims.get("user_id")))
        email = str(claims.get("email", ""))
    except ValueError as exc:
        raise InvalidTokenError("invalid user_id claim") from exc
    role = claims.get("role")
    if role not in ("admin", "user"):
        raise InvalidTokenError("invalid role claim")
    return CurrentUser(user_id=user_id, email=email, role=role, token=token)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail=detail, headers={"WWW-Authenticate": "Bearer"}
    )


def _unauthorized_user(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail=detail)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> CurrentUser:
    if credentials is None:
        raise _unauthorized("Missing authorization header")
    try:
        return decode_token(credentials.credentials, settings.jwt_secret.get_secret_value())
    except InvalidTokenError as exc:
        raise _unauthorized("Invalid or expired token") from exc


async def require_admin(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
    if not user.is_admin:
        raise _unauthorized_user("Admin access required")
    return user


UserDep = Annotated[CurrentUser, Depends(get_current_user)]
AdminDep = Annotated[CurrentUser, Depends(require_admin)]
