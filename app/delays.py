"""Works out if an order is late and which step caused it. Plain rules, no AI.

Each step of an order has a normal duration. The step that overran the most is the
delay reason. Both the AI support answers and the ops page use this same result.
"""

from app import locations
from app.db import get_pool
from app.eta import OTHER_STOP_JOIN, HANDOVER_SECONDS, PREP_SECONDS, estimate_seconds, ride_seconds, utc_now
from app.orders_common import iso_or_none

ACCEPT_LIMIT = 3 * 60
ASSIGN_LIMIT = 2 * 60
PICKUP_LIMIT = 10 * 60
RIDE_GRACE = 5 * 60
LATE_GRACE = 2 * 60

EXPLANATIONS = {
    "ON_TIME": "Every step is within its normal time.",
    "WAITING_FOR_PAYMENT": "The payment has not been confirmed yet, so the restaurant cannot start.",
    "ORDER_CANCELLED": "The order was cancelled.",
    "RESTAURANT_SLOW_TO_ACCEPT": "The restaurant is taking longer than usual to accept the order.",
    "KITCHEN_SLOW": "The restaurant is taking longer than usual to prepare the food.",
    "NO_RIDER_AVAILABLE": "The food is ready but no delivery rider nearby has been free.",
    "RIDERS_NOT_RESPONDING": "The food is ready but nearby riders did not accept the delivery.",
    "RIDER_SLOW_TO_PICK_UP": "The rider is taking longer than usual to collect the food.",
    "RIDER_OFFLINE": "The rider's phone has stopped sending its location.",
    "RIDER_SLOW_TO_DELIVER": "The ride to the customer is taking longer than usual.",
    "RIDER_FAR_AWAY": "The assigned rider had to come from farther away than usual.",
}

FACTS_SQL = """
    SELECT o.*, other.other_lat, other.other_lng, r.name AS restaurant_name, r.lat AS restaurant_lat, r.lng AS restaurant_lng,
           (SELECT count(*) FROM offers f
             WHERE f.order_id = o.id AND f.status IN ('EXPIRED', 'DECLINED')) AS missed_offers
    FROM orders o JOIN restaurants r ON r.id = o.restaurant_id
""" + OTHER_STOP_JOIN


def overrun_seconds(start, end, limit, now):
    """How far a step went over its limit. An unfinished step is measured up to now."""
    if start is None:
        return 0
    if end is None:
        end = now
    return (end - start).total_seconds() - limit


def find_reason(order, position, late, now):
    if order["status"] == "CANCELLED":
        return "ORDER_CANCELLED"
    if order["paid_at"] is None:
        return "WAITING_FOR_PAYMENT"

    assign_reason = "NO_RIDER_AVAILABLE"
    if order["missed_offers"] > 0:
        assign_reason = "RIDERS_NOT_RESPONDING"

    ride_reason = "RIDER_SLOW_TO_DELIVER"
    if order["status"] == "PICKED_UP" and (position is None or not position["online"]):
        ride_reason = "RIDER_OFFLINE"
    ride_limit = RIDE_GRACE + ride_seconds(
        order["restaurant_lat"], order["restaurant_lng"], order["delivery_lat"], order["delivery_lng"]
    )

    steps = [
        ("RESTAURANT_SLOW_TO_ACCEPT", order["paid_at"], order["accepted_at"], ACCEPT_LIMIT),
        ("KITCHEN_SLOW", order["accepted_at"], order["ready_at"], PREP_SECONDS),
        (assign_reason, order["ready_at"], order["assigned_at"], ASSIGN_LIMIT),
        ("RIDER_SLOW_TO_PICK_UP", order["assigned_at"], order["picked_up_at"], PICKUP_LIMIT + HANDOVER_SECONDS),
        (ride_reason, order["picked_up_at"], order["delivered_at"], ride_limit),
    ]
    worst_reason = None
    worst_overrun = 0
    for step in steps:
        overrun = overrun_seconds(step[1], step[2], step[3], now)
        if overrun > worst_overrun:
            worst_overrun = overrun
            worst_reason = step[0]

    if worst_reason is not None:
        return worst_reason
    if late:
        return "RIDER_FAR_AWAY"
    return "ON_TIME"


async def describe_order(order):
    """Turn one FACTS_SQL row into the facts that support and ops may state."""
    now = utc_now()
    position = None
    if order["rider_id"] is not None:
        position = await locations.get_location(order["rider_id"])

    eta_seconds = estimate_seconds(order, position)
    eta_minutes = None
    if eta_seconds is not None:
        eta_minutes = (eta_seconds + 59) // 60            # round up to whole minutes

    late_by = 0
    if order["promised_at"] is not None and eta_seconds is not None:
        if order["status"] == "DELIVERED":
            late_by = (order["delivered_at"] - order["promised_at"]).total_seconds()
        else:
            late_by = (now - order["promised_at"]).total_seconds() + eta_seconds
    late = late_by > LATE_GRACE
    late_minutes = 0
    if late:
        late_minutes = int(late_by // 60)

    reason = find_reason(order, position, late, now)
    rider_online = None
    if position is not None:
        rider_online = position["online"]
    return {
        "order_id": str(order["id"]),
        "status": order["status"],
        "payment_status": order["payment_status"],
        "restaurant": order["restaurant_name"],
        "rider_assigned": order["rider_id"] is not None,
        "rider_online": rider_online,
        "eta_minutes": eta_minutes,
        "promised_at": iso_or_none(order["promised_at"]),
        "is_late": late,
        "late_by_minutes": late_minutes,
        "delay_reason": reason,
        "delay_explanation": EXPLANATIONS[reason],
        "cancel_reason": order["cancel_reason"],
    }


async def order_facts(order_id):
    order = await get_pool().fetchrow(FACTS_SQL + " WHERE o.id = $1", order_id)
    return await describe_order(order)


async def delayed_orders(limit=200):
    """Active orders where some step is running over, oldest first."""
    rows = await get_pool().fetch(
        FACTS_SQL
        + " WHERE o.status IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP') AND o.paid_at IS NOT NULL"
        + " ORDER BY o.paid_at LIMIT $1",
        limit,
    )
    result = []
    for row in rows:
        facts = await describe_order(row)
        if facts["delay_reason"] != "ON_TIME":
            result.append(facts)
    return result
