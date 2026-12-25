"""Live order tracking with Server-Sent Events (SSE).

SSE is a normal HTTP response that never ends: the server keeps writing small text blocks

    event: location
    data: {"status": "PICKED_UP", "rider_location": {...}, "eta_seconds": 312, ...}

It fits tracking better than WebSocket because data only flows one way, server to customer.
"""

import asyncio
import json
from datetime import timedelta

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app import events, locations
from app.db import get_pool
from app.eta import OTHER_STOP_JOIN, estimate_seconds, utc_now
from app.orders_common import fetch_order_for_user, iso_or_none
from app.security import CurrentUser, get_current_user

router = APIRouter(prefix="/api/orders", tags=["live tracking"])

# Many HTTP clients drop a connection that is silent for 5 seconds, so we stay below that.
REFRESH_SECONDS = 3


async def load_tracked_order(order_id):
    """The order together with its restaurant's position."""
    return await get_pool().fetchrow(
        "SELECT o.*, r.lat AS restaurant_lat, r.lng AS restaurant_lng, other.other_lat, other.other_lng"
        " FROM orders o JOIN restaurants r ON r.id = o.restaurant_id " + OTHER_STOP_JOIN + " WHERE o.id = $1",
        order_id,
    )


async def load_rider_position(order):
    if order["rider_id"] is None:
        return None
    return await locations.get_location(order["rider_id"])


def build_snapshot(order, position):
    """Every event carries the full picture, so a customer who misses one is never wrong for long."""
    eta_seconds = estimate_seconds(order, position)
    eta_at = None
    if eta_seconds is not None:
        eta_at = iso_or_none(utc_now() + timedelta(seconds=eta_seconds))
    rider_id = None
    if order["rider_id"] is not None:
        rider_id = str(order["rider_id"])
    return {
        "order_id": str(order["id"]),
        "status": order["status"],
        "payment_status": order["payment_status"],
        "rider_id": rider_id,
        "rider_location": position,
        "eta_seconds": eta_seconds,
        "eta_at": eta_at,
        "sent_at": iso_or_none(utc_now()),
    }


def format_event(name, data):
    # The empty line at the end is what tells the client the event is complete.
    return "event: " + name + "\ndata: " + json.dumps(data) + "\n\n"


async def track_stream(order_id):
    queue = events.new_queue()
    order_channel = events.order_channel(order_id)
    watched_rider = None
    # Subscribe BEFORE reading the order. The other way round, a change that happens
    # between the read and the subscribe would be lost.
    events.hub.subscribe(order_channel, queue)
    try:
        event_name = "status"                # the first event is the current state
        order = None
        position = None
        while True:
            if event_name != "location":
                order = await load_tracked_order(order_id)
                if order["rider_id"] != watched_rider:
                    if watched_rider is not None:
                        events.hub.unsubscribe(events.rider_channel(watched_rider), queue)
                    watched_rider = order["rider_id"]
                    if watched_rider is not None:
                        events.hub.subscribe(events.rider_channel(watched_rider), queue)
                position = await load_rider_position(order)

            yield format_event(event_name, build_snapshot(order, position))
            if order["status"] in ("DELIVERED", "CANCELLED"):
                return                       # nothing more will happen: close the stream

            try:
                channel, data = await asyncio.wait_for(queue.get(), timeout=REFRESH_SECONDS)
            except asyncio.TimeoutError:
                # Quiet for a while: refresh from the database. This updates the ETA, keeps the
                # connection alive, and repairs the view if a Redis event was ever lost.
                event_name = "eta"
                continue
            if channel == order_channel:
                event_name = "status"
            else:
                event_name = "location"
                position = data
    finally:
        # Runs when the order is finished and also when the customer disconnects.
        events.hub.unsubscribe(order_channel, queue)
        if watched_rider is not None:
            events.hub.unsubscribe(events.rider_channel(watched_rider), queue)


@router.get("/{order_id}/track")
async def track_order(order_id: str, user: CurrentUser = Depends(get_current_user)):
    """SSE stream. Event names: `status` (order changed), `location` (rider moved), `eta` (refresh)."""
    async with get_pool().acquire() as conn:
        order = await fetch_order_for_user(conn, order_id, user)     # 404 or 403 before streaming
    return StreamingResponse(
        track_stream(order["id"]),
        media_type="text/event-stream",
        # no-cache and X-Accel-Buffering stop proxies from holding events back.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
