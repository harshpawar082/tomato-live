"""Orders: idempotent creation, reading, and status changes through the state machine."""

import hashlib
import json
import logging

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from app import dispatch_queue, events
from app.db import get_pool
from app.errors import ApiError
from app.orders_common import fetch_order_for_user, order_to_json
from app.security import CurrentUser, get_current_user, parse_uuid, require_roles
from app.state_machine import TIMESTAMP_COLUMN, check_transition

logger = logging.getLogger("tomato")

router = APIRouter(prefix="/api/orders", tags=["orders"])


# The brief does not fix the body of POST /api/orders, so common other names are accepted too.
# The first name of each list is the documented one.
OTHER_NAMES = {
    "restaurant_id": ("restaurantId", "restaurant"),
    "delivery": ("delivery_location", "dropoff", "drop", "drop_location", "delivery_address", "address", "location"),
    "total": ("total_amount", "amount"),
    "name": ("item", "title", "item_name"),
    "quantity": ("qty", "count"),
    "price": ("unit_price", "amount"),
    "lat": ("latitude",),
    "lng": ("lon", "long", "longitude"),
}
# There is no menu in this system. An item sent without a price gets this one.
DEFAULT_ITEM_PRICE = 100.0


def use_documented_names(data, fields):
    """Return a copy where e.g. "qty" is renamed to "quantity". Never overwrites a documented name."""
    if not isinstance(data, dict):
        return data
    result = dict(data)
    for field in fields:
        for other in OTHER_NAMES[field]:
            if field not in result and other in result:
                result[field] = result.pop(other)
    return result


class OrderItem(BaseModel):
    name: str = Field(default="Item", min_length=1, max_length=100)
    quantity: int = Field(default=1, ge=1, le=50)
    price: float = Field(default=DEFAULT_ITEM_PRICE, gt=0, le=100000)

    @model_validator(mode="before")
    @classmethod
    def rename(cls, data):
        return use_documented_names(data, ("name", "quantity", "price"))


class Location(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

    @model_validator(mode="before")
    @classmethod
    def rename(cls, data):
        return use_documented_names(data, ("lat", "lng"))


class CreateOrderRequest(BaseModel):
    restaurant_id: str
    items: list[OrderItem] | None = Field(default=None, min_length=1, max_length=50)
    # Only used when no items are sent. With items, the server computes the total itself.
    total: float | None = Field(default=None, gt=0, le=1000000)
    # Where to deliver. If missing, the customer's saved home location is used.
    delivery: Location | None = None

    @model_validator(mode="before")
    @classmethod
    def rename(cls, data):
        data = use_documented_names(data, ("restaurant_id", "delivery", "total"))
        if isinstance(data, dict) and "delivery" not in data:
            if "delivery_lat" in data and "delivery_lng" in data:
                data["delivery"] = {"lat": data["delivery_lat"], "lng": data["delivery_lng"]}
            elif "lat" in data and "lng" in data:
                data["delivery"] = {"lat": data["lat"], "lng": data["lng"]}
        return data


class StatusChangeRequest(BaseModel):
    status: str = Field(min_length=1, max_length=20)
    reason: str | None = Field(default=None, max_length=300)


def compute_total(body):
    if body.items is not None:
        total = 0.0
        for item in body.items:
            total = total + item.price * item.quantity
        return round(total, 2)
    if body.total is not None:
        return round(body.total, 2)
    raise ApiError(400, "VALIDATION_ERROR", "Send either items or total")


def items_to_list(body):
    result = []
    if body.items is None:
        return result
    for item in body.items:
        result.append({"name": item.name, "quantity": item.quantity, "price": item.price})
    return result


def hash_request(restaurant_id, items, total, lat, lng):
    """Fingerprint of the request, to spot the same Idempotency-Key reused for a different order."""
    canonical = json.dumps(
        {"restaurant_id": restaurant_id, "items": items, "total": total, "lat": lat, "lng": lng},
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@router.post("", status_code=201)
async def create_order(
    body: CreateOrderRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: CurrentUser = Depends(require_roles("customer")),
):
    if idempotency_key is None or idempotency_key.strip() == "":
        raise ApiError(400, "IDEMPOTENCY_KEY_REQUIRED", "Send an Idempotency-Key header")
    idempotency_key = idempotency_key.strip()
    if len(idempotency_key) > 200:
        raise ApiError(400, "VALIDATION_ERROR", "Idempotency-Key is too long (max 200)")

    restaurant_id = parse_uuid(body.restaurant_id, "Restaurant")
    total = compute_total(body)
    items = items_to_list(body)

    pool = get_pool()
    async with pool.acquire() as conn:
        restaurant = await conn.fetchrow("SELECT id FROM restaurants WHERE id = $1", restaurant_id)
        if restaurant is None:
            raise ApiError(404, "NOT_FOUND", "Restaurant not found")

        if body.delivery is not None:
            lat = body.delivery.lat
            lng = body.delivery.lng
        else:
            home = await conn.fetchrow("SELECT home_lat, home_lng FROM users WHERE id = $1", user.id)
            if home is None or home["home_lat"] is None:
                raise ApiError(400, "VALIDATION_ERROR", "Send a delivery location {lat, lng}")
            lat = home["home_lat"]
            lng = home["home_lng"]

        request_hash = hash_request(str(restaurant_id), items, total, lat, lng)

        async with conn.transaction():
            # The UNIQUE (customer_id, idempotency_key) constraint does the real work.
            # If two identical requests race, Postgres makes the second INSERT wait
            # for the first to commit, then "DO NOTHING" makes it insert nothing.
            created = await conn.fetchrow(
                """
                INSERT INTO orders (customer_id, restaurant_id, items, total,
                                    delivery_lat, delivery_lng, idempotency_key, request_hash)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                ON CONFLICT (customer_id, idempotency_key) DO NOTHING
                RETURNING *
                """,
                user.id, restaurant_id, items, total, lat, lng, idempotency_key, request_hash,
            )
            if created is not None:
                await conn.execute(
                    """
                    INSERT INTO order_events (order_id, from_status, to_status, actor_id, actor_role)
                    VALUES ($1, NULL, 'PLACED', $2, 'customer')
                    """,
                    created["id"], user.id,
                )

        if created is not None:
            return order_to_json(created)

        # The key was used before: return the original order instead of making a new one.
        existing = await conn.fetchrow(
            "SELECT * FROM orders WHERE customer_id = $1 AND idempotency_key = $2",
            user.id, idempotency_key,
        )

    if existing["request_hash"] != request_hash:
        raise ApiError(
            422,
            "IDEMPOTENCY_KEY_REUSED",
            "This Idempotency-Key was already used for a different order",
            {"order_id": str(existing["id"])},
        )
    return JSONResponse(
        status_code=200,
        content=order_to_json(existing),
        headers={"Idempotent-Replayed": "true"},
    )


@router.get("")
async def list_my_orders(user: CurrentUser = Depends(get_current_user)):
    """The latest 50 orders this user can see."""
    pool = get_pool()
    if user.role == "admin":
        rows = await pool.fetch("SELECT * FROM orders ORDER BY created_at DESC LIMIT 50")
    elif user.role == "customer":
        rows = await pool.fetch(
            "SELECT * FROM orders WHERE customer_id = $1 ORDER BY created_at DESC LIMIT 50", user.id
        )
    elif user.role == "restaurant":
        rows = await pool.fetch(
            "SELECT * FROM orders WHERE restaurant_id = $1 ORDER BY created_at DESC LIMIT 50", user.id
        )
    else:
        rows = await pool.fetch(
            "SELECT * FROM orders WHERE rider_id = $1 ORDER BY created_at DESC LIMIT 50", user.id
        )

    result = []
    for row in rows:
        result.append(order_to_json(row))
    return {"orders": result}


@router.get("/{order_id}")
async def get_order(order_id: str, user: CurrentUser = Depends(get_current_user)):
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await fetch_order_for_user(conn, order_id, user)
    return order_to_json(row)


@router.post("/{order_id}/status")
async def change_status(
    order_id: str,
    body: StatusChangeRequest,
    user: CurrentUser = Depends(get_current_user),
):
    new_status = body.status.strip().upper()

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # FOR UPDATE locks this order row until we commit, so two status
            # changes on the same order can never interleave.
            order = await fetch_order_for_user(conn, order_id, user, lock=True)
            old_status = order["status"]

            check_transition(old_status, new_status, user.role)

            if new_status == "ACCEPTED" and order["payment_status"] != "PAID":
                raise ApiError(
                    409,
                    "PAYMENT_REQUIRED",
                    "The order can only be accepted after payment succeeds",
                    {"payment_status": order["payment_status"]},
                )
            if new_status == "PICKED_UP" and order["rider_id"] is None:
                raise ApiError(409, "NO_RIDER_ASSIGNED", "No rider is assigned to this order yet")

            # TIMESTAMP_COLUMN is our own fixed dictionary, so building the SQL from it is safe.
            column = TIMESTAMP_COLUMN[new_status]
            updated = await conn.fetchrow(
                "UPDATE orders SET status = $2, updated_at = now(), "
                + column + " = now(), cancel_reason = COALESCE($3, cancel_reason) "
                "WHERE id = $1 RETURNING *",
                order["id"], new_status, body.reason,
            )

            # A delivered or cancelled order frees up space on its rider.
            if new_status in ("DELIVERED", "CANCELLED") and order["rider_id"] is not None:
                await conn.execute(
                    "UPDATE riders SET active_load = active_load - 1 WHERE id = $1 AND active_load > 0",
                    order["rider_id"],
                )

            # A cancelled order must not stay on any rider's offer list.
            if new_status == "CANCELLED":
                await conn.execute(
                    "UPDATE offers SET status = 'CANCELLED' WHERE order_id = $1 AND status = 'PENDING'",
                    order["id"],
                )

            await conn.execute(
                """
                INSERT INTO order_events (order_id, from_status, to_status, actor_id, actor_role, note)
                VALUES ($1, $2, $3, $4, $5, $6)
                """,
                order["id"], old_status, new_status, user.id, user.role, body.reason,
            )

    # Only queue the order here; the background worker finds the rider. This happens after
    # the commit, so the worker is sure to see READY. If Redis is down, the order is safely
    # stored and the dispatch safety net will queue it later.
    if new_status == "READY":
        try:
            await dispatch_queue.schedule(updated["id"])
        except Exception:
            logger.exception("Could not queue order %s for dispatch", updated["id"])
    await events.publish_order_changed(updated["id"])

    return order_to_json(updated)
