"""Passwords, JWT tokens and role checks."""

import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.errors import ApiError
from app.rate_limit import check_rate_limit

ROLES = ("customer", "restaurant", "rider", "admin")

# Accounts made by the eval hook get this marker instead of a real hash, so
# nobody can log in to them with a password; they only use their token.
NO_PASSWORD_MARKER = "!no-password"

# auto_error=False: we raise our own error so it uses the standard error format.
bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password):
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=10))
    return hashed.decode("utf-8")


def verify_password(password, password_hash):
    if password_hash.startswith("!"):
        return False
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


def create_token(user_id, role):
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=settings.jwt_expiry_hours),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


class CurrentUser:
    def __init__(self, user_id, role):
        self.id = user_id      # string form of the UUID
        self.role = role


def decode_token(token):
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "TOKEN_EXPIRED", "Login token has expired")
    except jwt.InvalidTokenError:
        raise ApiError(401, "INVALID_TOKEN", "Login token is invalid")

    user_id = payload.get("sub")
    role = payload.get("role")
    if user_id is None or role not in ROLES:
        raise ApiError(401, "INVALID_TOKEN", "Login token is invalid")
    return CurrentUser(user_id, role)


async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)):
    if credentials is None:
        raise ApiError(401, "UNAUTHORIZED", "Missing Authorization: Bearer <token> header")
    user = decode_token(credentials.credentials)
    await check_rate_limit("user", user.id)
    return user


def require_roles(*allowed_roles):
    """Use as a dependency: Depends(require_roles("customer", "admin"))."""

    async def checker(user: CurrentUser = Depends(get_current_user)):
        if user.role not in allowed_roles:
            raise ApiError(
                403,
                "FORBIDDEN",
                "This action needs one of these roles: " + ", ".join(allowed_roles),
            )
        return user

    return checker


def parse_uuid(value, what="Resource"):
    """Path ids must be valid UUIDs. A bad one simply means 'not found'."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ApiError(404, "NOT_FOUND", what + " not found")
