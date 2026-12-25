"""Batching: giving a rider a second order that lies on the route they are about to ride.

A rider who accepted order A but has not collected it yet can also take order B when
  - both restaurants are practically the same place, and
  - delivering both adds only a small detour.
"""

from app.eta import haversine_km

SAME_PLACE_KM = 0.3
MAX_DETOUR_KM = 1.5
MAX_DETOUR_IN_SURGE_KM = 3.0        # when riders are scarce, a longer detour is worth it


def detour_km(shop, first_customer, second_customer):
    """Extra distance of delivering both, compared with riding to the farther customer alone.

    Each argument is a (lat, lng) pair.
    """
    to_first = haversine_km(shop[0], shop[1], first_customer[0], first_customer[1])
    to_second = haversine_km(shop[0], shop[1], second_customer[0], second_customer[1])
    between = haversine_km(first_customer[0], first_customer[1], second_customer[0], second_customer[1])
    # The rider visits the nearer customer first.
    both = min(to_first, to_second) + between
    return both - max(to_first, to_second)


def fits_on_route(order, other, max_detour):
    """Can `order` ride along with `other`? Both have lat/lng (restaurant) and delivery_lat/lng."""
    apart = haversine_km(order["lat"], order["lng"], other["lat"], other["lng"])
    if apart > SAME_PLACE_KM:
        return False
    detour = detour_km(
        (order["lat"], order["lng"]),
        (order["delivery_lat"], order["delivery_lng"]),
        (other["delivery_lat"], other["delivery_lng"]),
    )
    return detour <= max_detour


async def find_batch_partners(conn, order, rider_ids, max_detour):
    """rider_id -> id of the order that `order` can be batched with."""
    rows = await conn.fetch(
        """
        SELECT o.id, o.rider_id, o.status, o.delivery_lat, o.delivery_lng, r.lat, r.lng
        FROM orders o JOIN restaurants r ON r.id = o.restaurant_id
        WHERE o.rider_id = ANY($1::uuid[]) AND o.status IN ('READY', 'PICKED_UP')
        """,
        rider_ids,
    )
    active_orders = {}
    for row in rows:
        rider_id = str(row["rider_id"])
        if rider_id not in active_orders:
            active_orders[rider_id] = []
        active_orders[rider_id].append(row)

    partners = {}
    for rider_id in active_orders:
        carried = active_orders[rider_id]
        # Exactly one order, still at the restaurant: a batch is never more than two.
        if len(carried) != 1 or carried[0]["status"] != "READY":
            continue
        if fits_on_route(order, carried[0], max_detour):
            partners[rider_id] = carried[0]["id"]
    return partners
