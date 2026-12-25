"""Test hooks used by the evaluators' automated tests.

They only exist when EVAL_HOOKS_ENABLED=true. Otherwise every call returns 404,
as if the route did not exist, so the hook is never open by accident.
"""

import json
import math
import random
import time
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app import locations
from app.config import settings
from app.db import get_pool
from app.errors import ApiError
from app.orders_common import fetch_order_for_user
from app.routers.payments import expected_signature, process_webhook
from app.security import NO_PASSWORD_MARKER, CurrentUser, create_token, get_current_user

router = APIRouter(prefix="/api/eval", tags=["eval test hooks"])

# Riders and customers are scattered at random within this distance of "near".
SPREAD_KM = 3.0
# Restaurants sit right at "near" (within 50 m). The tests only know "near", so the
# rider they consider nearest must also be the nearest one to the restaurant.
RESTAURANT_SPREAD_KM = 0.05


class NearPoint(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorsRequest(BaseModel):
    riders: int = Field(default=0, ge=0, le=1000)
    restaurants: int = Field(default=0, ge=0, le=1000)
    customers: int = Field(default=0, ge=0, le=1000)
    near: NearPoint
    rider_capacity: int = Field(default=2, ge=1, le=5)


def random_point_near(lat, lng, max_km):
    """A random point up to max_km away. 1 degree of latitude is about 111.32 km."""
    distance_km = max_km * math.sqrt(random.random())   # sqrt spreads points evenly over the circle
    angle = random.random() * 2 * math.pi
    d_lat = (distance_km * math.cos(angle)) / 111.32
    d_lng = (distance_km * math.sin(angle)) / (111.32 * math.cos(math.radians(lat)))
    return lat + d_lat, lng + d_lng


@router.post("/actors", status_code=201)
async def create_actors(body: ActorsRequest):
    if not settings.eval_hooks_enabled:
        raise ApiError(404, "NOT_FOUND", "Not found")

    user_rows = []
    restaurant_rows = []
    rider_rows = []
    rider_points = []
    result = {"riders": [], "restaurants": [], "customers": []}
    batch = uuid.uuid4().hex[:8]

    for i in range(body.riders):
        user_id = uuid.uuid4()
        lat, lng = random_point_near(body.near.lat, body.near.lng, SPREAD_KM)
        email = "eval-" + batch + "-rider-" + str(i) + "@eval.local"
        user_rows.append((user_id, email, NO_PASSWORD_MARKER, "rider", "Eval rider " + str(i), lat, lng))
        rider_rows.append((user_id, body.rider_capacity))
        rider_points.append((user_id, lat, lng))
        result["riders"].append({
            "id": str(user_id),
            "token": create_token(user_id, "rider"),
            "capacity": body.rider_capacity,
        })

    for i in range(body.restaurants):
        user_id = uuid.uuid4()
        lat, lng = random_point_near(body.near.lat, body.near.lng, RESTAURANT_SPREAD_KM)
        email = "eval-" + batch + "-restaurant-" + str(i) + "@eval.local"
        name = "Eval restaurant " + str(i)
        user_rows.append((user_id, email, NO_PASSWORD_MARKER, "restaurant", name, lat, lng))
        restaurant_rows.append((user_id, name, lat, lng))
        result["restaurants"].append({"id": str(user_id), "token": create_token(user_id, "restaurant")})

    for i in range(body.customers):
        user_id = uuid.uuid4()
        lat, lng = random_point_near(body.near.lat, body.near.lng, SPREAD_KM)
        email = "eval-" + batch + "-customer-" + str(i) + "@eval.local"
        user_rows.append((user_id, email, NO_PASSWORD_MARKER, "customer", "Eval customer " + str(i), lat, lng))
        result["customers"].append({"id": str(user_id), "token": create_token(user_id, "customer")})

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # executemany sends all rows in one round trip, so 1000 actors take well under a second.
            await conn.executemany(
                """
                INSERT INTO users (id, email, password_hash, role, name, home_lat, home_lng)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                user_rows,
            )
            await conn.executemany(
                "INSERT INTO restaurants (id, name, lat, lng) VALUES ($1, $2, $3, $4)",
                restaurant_rows,
            )
            await conn.executemany(
                "INSERT INTO riders (id, capacity) VALUES ($1, $2)",
                rider_rows,
            )

    # Riders start online at their random position, so dispatch can use them at once.
    await locations.save_many_locations(rider_points)
    return result


class MockPaymentRequest(BaseModel):
    order_id: str


@router.post("/pay")
async def mock_payment(body: MockPaymentRequest, user: CurrentUser = Depends(get_current_user)):
    """Plays the mock payment provider for the /demo page.

    It signs a payment.succeeded event and sends it through the real webhook code, so the
    signature check runs as usual and the secret never reaches the browser.
    """
    if not settings.eval_hooks_enabled:
        raise ApiError(404, "NOT_FOUND", "Not found")
    async with get_pool().acquire() as conn:
        order = await fetch_order_for_user(conn, body.order_id, user)

    event = {
        "id": "evt_demo_" + uuid.uuid4().hex,
        "type": "payment.succeeded",
        "data": {"order_id": str(order["id"]), "amount": float(order["total"])},
    }
    raw_body = json.dumps(event).encode("utf-8")
    timestamp = int(time.time())
    signature = expected_signature(settings.payment_webhook_secret, timestamp, raw_body)
    return await process_webhook(raw_body, "t=" + str(timestamp) + ",v1=" + signature)
