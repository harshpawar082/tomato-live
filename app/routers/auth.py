"""Register, log in, and see who you are."""

import asyncpg
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.db import get_pool
from app.errors import ApiError
from app.rate_limit import check_rate_limit
from app.security import CurrentUser, create_token, get_current_user, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    # bcrypt only looks at the first 72 bytes, so we cap the length.
    password: str = Field(min_length=8, max_length=72)
    name: str = Field(min_length=1, max_length=100)
    # Admins cannot sign themselves up; an admin is created from env settings.
    role: str = Field(pattern=r"^(customer|restaurant|rider)$")
    # Restaurant location (required when role is restaurant).
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    # Rider capacity (how many orders they can carry at once).
    capacity: int = Field(default=2, ge=1, le=5)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=72)


def user_to_json(row):
    return {
        "id": str(row["id"]),
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
    }


@router.post("/register", status_code=201)
async def register(body: RegisterRequest, request: Request):
    # Behind the hosting proxy, X-Real-IP holds the visitor's address.
    address = request.headers.get("X-Real-IP")
    if address is None and request.client is not None:
        address = request.client.host
    await check_rate_limit("register", address)
    if body.role == "restaurant":
        if body.lat is None or body.lng is None:
            raise ApiError(400, "VALIDATION_ERROR", "A restaurant needs lat and lng")

    email = body.email.strip().lower()
    password_hash = hash_password(body.password)

    pool = get_pool()
    async with pool.acquire() as conn:
        # One transaction: the user row and its restaurant/rider row are created together or not at all.
        async with conn.transaction():
            try:
                user = await conn.fetchrow(
                    """
                    INSERT INTO users (email, password_hash, role, name, home_lat, home_lng)
                    VALUES ($1, $2, $3, $4, $5, $6)
                    RETURNING id, email, name, role
                    """,
                    email, password_hash, body.role, body.name, body.lat, body.lng,
                )
            except asyncpg.UniqueViolationError:
                raise ApiError(409, "EMAIL_TAKEN", "An account with this email already exists")

            if body.role == "restaurant":
                await conn.execute(
                    "INSERT INTO restaurants (id, name, lat, lng) VALUES ($1, $2, $3, $4)",
                    user["id"], body.name, body.lat, body.lng,
                )
            if body.role == "rider":
                await conn.execute(
                    "INSERT INTO riders (id, capacity) VALUES ($1, $2)",
                    user["id"], body.capacity,
                )

    token = create_token(user["id"], user["role"])
    return {"access_token": token, "token_type": "bearer", "user": user_to_json(user)}


@router.post("/login")
async def login(body: LoginRequest):
    email = body.email.strip().lower()
    await check_rate_limit("login", email)
    pool = get_pool()
    user = await pool.fetchrow(
        "SELECT id, email, name, role, password_hash FROM users WHERE email = $1", email
    )
    # Same message for "no such user" and "wrong password", so attackers can't probe emails.
    if user is None or not verify_password(body.password, user["password_hash"]):
        raise ApiError(401, "INVALID_CREDENTIALS", "Email or password is wrong")

    token = create_token(user["id"], user["role"])
    return {"access_token": token, "token_type": "bearer", "user": user_to_json(user)}


@router.get("/me")
async def me(user: CurrentUser = Depends(get_current_user)):
    pool = get_pool()
    row = await pool.fetchrow("SELECT id, email, name, role FROM users WHERE id = $1", user.id)
    if row is None:
        raise ApiError(404, "NOT_FOUND", "User not found")
    return user_to_json(row)
