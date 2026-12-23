"""The dispatch queue: a Redis sorted set of order ids, scored by "when to look at it".

    dispatch:queue   order_id -> unix time when the worker should process it

One structure covers every case:
  - order just became READY      -> score = now
  - offer sent, 30 s to answer   -> score = the moment the offer expires
  - no free rider right now      -> score = now + a short retry delay

A worker claims a job by pushing its score LEASE_SECONDS into the future. If the
worker crashes, the job becomes due again by itself, so no order is ever lost.
"""

import time

from app.redis_client import get_redis

QUEUE_KEY = "dispatch:queue"
LEASE_SECONDS = 15

# Redis runs a Lua script as one atomic step, so two workers can never claim the same job.
CLAIM_SCRIPT = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, ARGV[3])
for i = 1, #due do
    redis.call('ZADD', KEYS[1], ARGV[2], due[i])
end
return due
"""


async def schedule(order_id, run_at=None):
    """Process this order at run_at (default: now). Replaces any earlier schedule."""
    if run_at is None:
        run_at = time.time()
    await get_redis().zadd(QUEUE_KEY, {str(order_id): run_at})


async def schedule_if_missing(order_id):
    """Add the order only if it is not queued already (NX)."""
    await get_redis().zadd(QUEUE_KEY, {str(order_id): time.time()}, nx=True)


async def claim_due(max_jobs):
    now = time.time()
    return await get_redis().eval(CLAIM_SCRIPT, 1, QUEUE_KEY, now, now + LEASE_SECONDS, max_jobs)


async def remove(order_id):
    await get_redis().zrem(QUEUE_KEY, str(order_id))
