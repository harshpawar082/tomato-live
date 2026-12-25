"""Surge: how many orders are waiting per free rider around a restaurant.

    level 0.2  quiet: five free riders for one waiting order
    level 1.5+ surge: more food than riders

During a surge dispatch
  - looks for riders 50% farther away when nobody nearby is free,
  - accepts longer detours for batching, so each rider moves more food,
  - retries orders that have waited long more often than fresh ones.
The 30 seconds to answer an offer and the capacity limit never change.
"""

import math

from app.config import settings

SURGE_LEVEL = 1.5
WIDER_RADIUS_FACTOR = 1.5
KM_PER_DEGREE = 111.32


def is_surge(level):
    return level >= SURGE_LEVEL


async def count_waiting_orders(conn, lat, lng):
    """READY orders near this point that have neither a rider nor an open offer."""
    radius = settings.dispatch_radius_km
    d_lat = radius / KM_PER_DEGREE
    d_lng = radius / (KM_PER_DEGREE * math.cos(math.radians(lat)))
    return await conn.fetchval(
        """
        SELECT count(*) FROM orders o JOIN restaurants r ON r.id = o.restaurant_id
        WHERE o.status = 'READY' AND o.rider_id IS NULL
          AND o.ready_at > clock_timestamp() - make_interval(secs => $5)
          AND r.lat BETWEEN $1 AND $2 AND r.lng BETWEEN $3 AND $4
          AND NOT EXISTS (SELECT 1 FROM offers f WHERE f.order_id = o.id AND f.status = 'PENDING'
                            AND f.expires_at > clock_timestamp())
        """,
        lat - d_lat, lat + d_lat, lng - d_lng, lng + d_lng, settings.dispatch_give_up_minutes * 60,
    )


def surge_level(waiting_orders, free_riders):
    return round(waiting_orders / max(free_riders, 1), 2)


def retry_delay(waited_seconds, level):
    """Seconds until we look again for an order that found no free rider."""
    if is_surge(level) and waited_seconds > 30:
        return 1
    return 2
