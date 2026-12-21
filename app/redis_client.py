"""Redis connection. Used for rider locations, the dispatch queue and live events."""

import redis.asyncio as redis_lib

from app.config import settings

client = None


async def connect_redis():
    global client
    client = redis_lib.from_url(settings.redis_url, decode_responses=True)
    await client.ping()


async def close_redis():
    global client
    if client is not None:
        await client.aclose()
        client = None


def get_redis():
    return client
