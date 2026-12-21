"""Helpers shared by every module that reads or returns orders."""

from decimal import Decimal

from app.errors import ApiError
from app.security import parse_uuid


def to_float_money(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(round(value, 2))
    return float(value)


def iso_or_none(value):
    if value is None:
        return None
    return value.isoformat()


def order_to_json(row):
    """The public shape of an order. Always includes id, status and total."""
    rider_id = None
    if row["rider_id"] is not None:
        rider_id = str(row["rider_id"])

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "total": to_float_money(row["total"]),
        "customer_id": str(row["customer_id"]),
        "restaurant_id": str(row["restaurant_id"]),
        "rider_id": rider_id,
        "payment_status": row["payment_status"],
        "items": row["items"],
        "delivery": {"lat": row["delivery_lat"], "lng": row["delivery_lng"]},
        "cancel_reason": row["cancel_reason"],
        "created_at": iso_or_none(row["created_at"]),
        "updated_at": iso_or_none(row["updated_at"]),
        "timestamps": {
            "paid_at": iso_or_none(row["paid_at"]),
            "accepted_at": iso_or_none(row["accepted_at"]),
            "ready_at": iso_or_none(row["ready_at"]),
            "assigned_at": iso_or_none(row["assigned_at"]),
            "picked_up_at": iso_or_none(row["picked_up_at"]),
            "delivered_at": iso_or_none(row["delivered_at"]),
            "cancelled_at": iso_or_none(row["cancelled_at"]),
        },
    }


def can_view_order(user, order_row):
    """Who may see an order: its customer, its restaurant, its rider, or an admin."""
    if user.role == "admin":
        return True
    if user.role == "customer":
        return str(order_row["customer_id"]) == user.id
    if user.role == "restaurant":
        return str(order_row["restaurant_id"]) == user.id
    if user.role == "rider":
        if order_row["rider_id"] is None:
            return False
        return str(order_row["rider_id"]) == user.id
    return False


async def fetch_order_for_user(conn, order_id_text, user, lock=False):
    """Load one order and check the user may see it. lock=True adds FOR UPDATE."""
    order_id = parse_uuid(order_id_text, "Order")
    sql = "SELECT * FROM orders WHERE id = $1"
    if lock:
        sql = sql + " FOR UPDATE"
    row = await conn.fetchrow(sql, order_id)
    if row is None:
        raise ApiError(404, "NOT_FOUND", "Order not found")
    if not can_view_order(user, row):
        raise ApiError(403, "FORBIDDEN", "You cannot access this order")
    return row
