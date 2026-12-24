"""Rider location store, kept entirely in Redis.

Why Redis and not Postgres: riders ping every 5 seconds. 1,000 riders means 200
writes per second, all day, of data that is only useful for a minute. Redis keeps
it in memory, so each ping costs microseconds and never touches the database disk.

Three Redis structures:
  riders:geo        GEO set (a sorted set underneath). GEOADD stores each rider's
                    position, GEOSEARCH finds the nearest riders to a point.
  riders:lastseen   sorted set: rider id -> unix time of their last ping.
                    A rider whose last ping is older than 60 s counts as offline.
  rider:<id>:pos    hash with the last known lat, lng and time, kept for a day so
                    tracking can still show where an offline rider was last seen.
"""

import asyncio
import json
import logging
import time

from app.events import rider_channel
from app.redis_client import get_redis

logger = logging.getLogger("tomato")

GEO_KEY = "riders:geo"
LAST_SEEN_KEY = "riders:lastseen"
OFFLINE_AFTER_SECONDS = 60
# Pings come every 5 s. After two missed pings the phone is probably gone, so dispatch
# prefers other riders, although this one officially stays online until 60 s.
QUIET_AFTER_SECONDS = 12
POSITION_KEEP_SECONDS = 24 * 60 * 60
SWEEP_EVERY_SECONDS = 5


def now_seconds():
    return time.time()


def position_key(rider_id):
    return "rider:" + str(rider_id) + ":pos"


async def save_location(rider_id, lat, lng):
    """Store one ping. All commands go to Redis in a single round trip (a pipeline)."""
    rider_id = str(rider_id)
    now = now_seconds()
    redis = get_redis()
    pipe = redis.pipeline(transaction=False)
    pipe.geoadd(GEO_KEY, [lng, lat, rider_id])          # Redis wants longitude first
    pipe.zadd(LAST_SEEN_KEY, {rider_id: now})
    pipe.hset(position_key(rider_id), mapping={"lat": lat, "lng": lng, "ts": now})
    pipe.expire(position_key(rider_id), POSITION_KEEP_SECONDS)
    # Tell anyone tracking this rider's orders. Same round trip, so tracking adds no extra cost.
    position = {"lat": lat, "lng": lng, "updated_at": now, "online": True}
    pipe.publish(rider_channel(rider_id), json.dumps(position))
    await pipe.execute()
    return now


async def save_many_locations(points):
    """points: list of (rider_id, lat, lng). Used when the eval hook creates riders.

    These riders have not sent a real ping yet, so they start as "quiet": usable, but
    a rider who really pings is preferred.
    """
    if len(points) == 0:
        return
    now = now_seconds() - QUIET_AFTER_SECONDS
    redis = get_redis()
    pipe = redis.pipeline(transaction=False)
    for point in points:
        rider_id = str(point[0])
        lat = point[1]
        lng = point[2]
        pipe.geoadd(GEO_KEY, [lng, lat, rider_id])
        pipe.zadd(LAST_SEEN_KEY, {rider_id: now})
        pipe.hset(position_key(rider_id), mapping={"lat": lat, "lng": lng, "ts": now})
        pipe.expire(position_key(rider_id), POSITION_KEEP_SECONDS)
    await pipe.execute()


async def get_location(rider_id):
    """Last known position, or None if we never heard from this rider (or it was over a day ago)."""
    redis = get_redis()
    data = await redis.hgetall(position_key(rider_id))
    if not data:
        return None
    ts = float(data["ts"])
    online = (now_seconds() - ts) <= OFFLINE_AFTER_SECONDS
    return {"lat": float(data["lat"]), "lng": float(data["lng"]), "updated_at": ts, "online": online}


async def find_nearby_online_riders(lat, lng, radius_km, limit=20):
    """Online riders within radius_km of (lat, lng), nearest first.

    Returns a list of (rider_id, distance_km, is_quiet).
    """
    redis = get_redis()
    # GEOSEARCH uses a geohash index, so it only looks at riders in nearby cells
    # instead of computing the distance to every rider in the city.
    # We ask for extra results because some of them may turn out to be offline.
    candidates = await redis.geosearch(
        GEO_KEY,
        longitude=lng,
        latitude=lat,
        radius=radius_km,
        unit="km",
        sort="ASC",
        count=limit * 3,
        withdist=True,
    )
    if len(candidates) == 0:
        return []

    rider_ids = []
    for candidate in candidates:
        rider_ids.append(candidate[0])
    # One command fetches every candidate's last-seen time.
    last_seen_times = await redis.zmscore(LAST_SEEN_KEY, rider_ids)

    now = now_seconds()
    cutoff = now - OFFLINE_AFTER_SECONDS
    result = []
    for i in range(len(candidates)):
        seen = last_seen_times[i]
        if seen is None or seen < cutoff:
            continue                      # offline: skip
        is_quiet = now - seen >= QUIET_AFTER_SECONDS
        result.append((candidates[i][0], float(candidates[i][1]), is_quiet))
        if len(result) >= limit:
            break
    return result


async def sweep_offline_riders():
    """Remove riders silent for 60 s from the GEO set, so searches stay small. Returns how many."""
    redis = get_redis()
    cutoff = now_seconds() - OFFLINE_AFTER_SECONDS
    # Sorted set range query: only the stale riders are read, not everyone.
    stale = await redis.zrangebyscore(LAST_SEEN_KEY, "-inf", cutoff)
    if len(stale) == 0:
        return 0
    pipe = redis.pipeline(transaction=False)
    pipe.zrem(GEO_KEY, *stale)
    pipe.zrem(LAST_SEEN_KEY, *stale)
    await pipe.execute()
    return len(stale)


async def run_offline_sweeper():
    """Background loop started with the app."""
    while True:
        try:
            removed = await sweep_offline_riders()
            if removed > 0:
                logger.info("Marked %d riders offline", removed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Offline sweeper failed; will retry")
        await asyncio.sleep(SWEEP_EVERY_SECONDS)
