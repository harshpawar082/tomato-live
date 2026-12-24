"""Live events: how a rider's ping reaches the customers who are watching.

    rider ping  -> Redis PUBLISH live:rider:<id>  \\
    order change -> Redis PUBLISH live:order:<id>  -> Hub (one per server) -> each open /track stream

Why Redis pub/sub in the middle: with several API servers, the rider may ping server A
while the customer is connected to server B. Redis delivers the event to all of them.

The Hub keeps ONE Redis connection per server, not one per customer, so 5,000 customers
watching does not mean 5,000 Redis connections.
"""

import asyncio
import json
import logging

from app.redis_client import get_redis

logger = logging.getLogger("tomato")

MAX_WAITING_EVENTS = 50


def rider_channel(rider_id):
    return "live:rider:" + str(rider_id)


def order_channel(order_id):
    return "live:order:" + str(order_id)


async def publish_order_changed(order_id):
    """Call after the database commit. Trackers then re-read the order from Postgres."""
    try:
        await get_redis().publish(order_channel(order_id), "{}")
    except Exception:
        # The change itself is saved. Trackers also refresh on a timer, so they catch up anyway.
        logger.exception("Could not publish change of order %s", order_id)


class Hub:
    def __init__(self):
        self.listeners = {}          # channel name -> set of queues

    def subscribe(self, channel, queue):
        if channel not in self.listeners:
            self.listeners[channel] = set()
        self.listeners[channel].add(queue)

    def unsubscribe(self, channel, queue):
        if channel not in self.listeners:
            return
        self.listeners[channel].discard(queue)
        if len(self.listeners[channel]) == 0:
            del self.listeners[channel]

    def deliver(self, channel, data):
        if channel not in self.listeners:
            return                   # nobody on this server is watching
        for queue in self.listeners[channel]:
            if queue.full():
                queue.get_nowait()   # slow customer: drop the oldest event, never block others
            queue.put_nowait((channel, data))

    async def run(self):
        """Background loop: read events from Redis and hand them to the open streams."""
        while True:
            pubsub = get_redis().pubsub()
            try:
                await pubsub.psubscribe("live:*")
                async for message in pubsub.listen():
                    if message["type"] == "pmessage":
                        self.deliver(message["channel"], json.loads(message["data"]))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Live event hub lost Redis; reconnecting")
                await asyncio.sleep(1)
            finally:
                await pubsub.aclose()


hub = Hub()


def new_queue():
    return asyncio.Queue(maxsize=MAX_WAITING_EVENTS)
