"""Rate limiting with token buckets, kept in Redis so all API servers share the same counts.

Every user has a bucket of tokens. A request takes one token; tokens drip back at a fixed
rate. An empty bucket means 429. Compared with "N requests per minute" counters, a bucket
allows short bursts (an app starting up) but still limits the long-run speed.
"""

import logging
import math
import time

from app.config import settings
from app.errors import ApiError
from app.redis_client import get_redis

logger = logging.getLogger("tomato")

# name -> (bucket size, tokens added back per second)
LIMITS = {
    "user": (300, 50.0),            # every logged-in request; far above what a real app needs
    "support": (30, 30 / 60),       # each question may cost money at the AI provider
    "login": (10, 10 / 60),         # per email address: slows down password guessing
    "register": (100, 100 / 60),    # per IP address
}

# Runs inside Redis as one atomic step, so two parallel requests can never take the same token.
TAKE_TOKEN_SCRIPT = """
local size = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local saved = redis.call('HMGET', KEYS[1], 'tokens', 'time')
local tokens = tonumber(saved[1]) or size
local last = tonumber(saved[2]) or now
tokens = math.min(size, tokens + math.max(0, now - last) * rate)
local allowed = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'time', tostring(now))
redis.call('EXPIRE', KEYS[1], math.ceil(size / rate) + 1)
return {allowed, tostring(tokens)}
"""


async def check_rate_limit(limit_name, who):
    """Take one token from this caller's bucket, or raise 429."""
    if not settings.rate_limit_enabled:
        return
    size, rate = LIMITS[limit_name]
    key = "limit:" + limit_name + ":" + str(who)
    try:
        allowed, tokens = await get_redis().eval(TAKE_TOKEN_SCRIPT, 1, key, size, rate, time.time())
    except Exception:
        # If Redis has a problem, letting requests through is better than blocking everybody.
        logger.exception("Rate limiter unavailable; allowing the request")
        return
    if allowed == 1:
        return

    wait_seconds = math.ceil((1 - float(tokens)) / rate)
    raise ApiError(
        429,
        "RATE_LIMITED",
        "Too many requests. Try again in " + str(wait_seconds) + " s",
        {"limit": size, "retry_after_seconds": wait_seconds},
        headers={"Retry-After": str(wait_seconds)},
    )
