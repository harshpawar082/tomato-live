"""Delivery time estimate (ETA). Simple on purpose, so every number can be explained.

Distance is the straight line (haversine) x 1.3, because roads are never straight.
Speed is a city average of 20 km/h. Each status then adds only the steps still to come.
"""

import math
from datetime import datetime, timezone

ROAD_FACTOR = 1.3
SPEED_KMH = 20.0
PREP_SECONDS = 15 * 60            # normal cooking time
MIN_PREP_LEFT_SECONDS = 2 * 60    # a kitchen running late still needs at least this
GET_RIDER_SECONDS = 10 * 60       # finding a rider and their ride to the restaurant
HANDOVER_SECONDS = 2 * 60         # rider collects the food


def utc_now():
    return datetime.now(timezone.utc)


def haversine_km(lat1, lng1, lat2, lng2):
    """Distance between two points on the globe."""
    earth_radius_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * earth_radius_km * math.asin(math.sqrt(a))


def ride_seconds(lat1, lng1, lat2, lng2):
    return haversine_km(lat1, lng1, lat2, lng2) * ROAD_FACTOR / SPEED_KMH * 3600


def estimate_seconds(order, position):
    """Seconds until delivery, or None if the order is cancelled.

    order:    a row with restaurant_lat / restaurant_lng (see load_tracked_order)
    position: the rider's last known {"lat", "lng", ...}, or None
    """
    status = order["status"]
    if status == "CANCELLED":
        return None
    if status == "DELIVERED":
        return 0

    restaurant_to_customer = ride_seconds(
        order["restaurant_lat"], order["restaurant_lng"], order["delivery_lat"], order["delivery_lng"]
    )

    if status == "PICKED_UP":
        if position is None:
            return int(restaurant_to_customer)
        return int(ride_seconds(position["lat"], position["lng"], order["delivery_lat"], order["delivery_lng"]))

    if status == "READY":
        get_rider = GET_RIDER_SECONDS
        if order["rider_id"] is not None and position is not None:
            get_rider = ride_seconds(
                position["lat"], position["lng"], order["restaurant_lat"], order["restaurant_lng"]
            )
        return int(get_rider + HANDOVER_SECONDS + restaurant_to_customer)

    # PLACED or ACCEPTED: the food still has to be cooked.
    prep_left = PREP_SECONDS
    if status == "ACCEPTED" and order["accepted_at"] is not None:
        cooking_for = (utc_now() - order["accepted_at"]).total_seconds()
        prep_left = max(PREP_SECONDS - cooking_for, MIN_PREP_LEFT_SECONDS)
    return int(prep_left + GET_RIDER_SECONDS + HANDOVER_SECONDS + restaurant_to_customer)
