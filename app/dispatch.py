"""Dispatch: offering READY orders to the nearest free rider.

Flow
  1. The restaurant marks an order READY. The API only puts the order id on the queue.
  2. A background worker picks it up, finds the nearest free rider and creates an
     offer that is valid for 30 seconds.
  3. The rider accepts (accept_offer), or declines, or stays silent. In the last two
     cases the worker offers the order to the next rider.

Why two riders can never get one order
  Everything that touches an order's assignment first locks that order's row
  (SELECT ... FOR UPDATE). The lock works like a mutex per order. On top of that,
  accepting uses conditional UPDATEs that change 0 rows if anything is wrong,
  and unique indexes in Postgres refuse a second open or accepted offer.

Lock order is always: order row first, then ONE rider row. Because everybody takes
locks in the same order, two transactions can never deadlock.
"""

import asyncio
import logging
import time

from app import batching, dispatch_queue, surge
from app.config import settings
from app.db import get_pool
from app.errors import ApiError
from app.locations import find_nearby_online_riders

logger = logging.getLogger("tomato")

JOBS_AT_ONCE = 10                 # orders one worker handles in parallel
IDLE_SLEEP_SECONDS = 0.1          # pause when the queue has nothing due
DECLINE_COOLDOWN_SECONDS = 60     # do not offer the same order again right after "no"
SAFETY_NET_EVERY_SECONDS = 10


# ---------- Finding a rider ----------

class Choice:
    """The rider picked for an order, and why."""

    def __init__(self, rider_id, distance_km, batched_with):
        self.rider_id = rider_id
        self.distance_km = distance_km
        self.batched_with = batched_with      # id of the order they already collect, or None


async def load_free_riders(conn, order, rider_ids):
    """Which of these riders have room? Free = orders being carried + open offers < capacity."""
    return await conn.fetch(
        """
        SELECT r.id,
               (SELECT count(*) FROM offers o
                 WHERE o.order_id = $2 AND o.rider_id = r.id) AS times_offered
        FROM riders r
        WHERE r.id = ANY($1::uuid[])
          AND r.active_load + (SELECT count(*) FROM offers p
                                WHERE p.rider_id = r.id AND p.status = 'PENDING'
                                  AND p.expires_at > clock_timestamp()) < r.capacity
          AND NOT EXISTS (SELECT 1 FROM offers d
                           WHERE d.order_id = $2 AND d.rider_id = r.id AND d.status = 'DECLINED'
                             AND d.responded_at > clock_timestamp() - make_interval(secs => $3))
        """,
        rider_ids, order["id"], float(DECLINE_COOLDOWN_SECONDS),
    )


async def find_best_rider(conn, order):
    """Returns (Choice or None, surge level).

    Free riders are ranked by, in this order:
      1. how often they were already offered this order, so after a timeout the next
         rider gets a chance;
      2. riders heard from in the last 12 s before quiet ones, whose phone may be gone;
      3. riders already collecting an order on the same route (batching);
      4. distance.
    """
    radius = settings.dispatch_radius_km
    waiting = await surge.count_waiting_orders(conn, order["lat"], order["lng"])
    level = surge.surge_level(waiting, 0)

    # Usually one of the 50 nearest riders is free. If not, look at many more, and in a
    # surge also farther away.
    searches = [(50, radius), (500, radius), (500, radius * surge.WIDER_RADIUS_FACTOR)]
    for i in range(len(searches)):
        limit, search_radius = searches[i]
        if search_radius > radius and not surge.is_surge(level):
            return None, level

        nearby = await find_nearby_online_riders(order["lat"], order["lng"], search_radius, limit)
        rider_ids = []
        distance_of = {}
        is_quiet = {}
        for item in nearby:
            rider_ids.append(item[0])
            distance_of[item[0]] = item[1]
            is_quiet[item[0]] = item[2]

        rows = await load_free_riders(conn, order, rider_ids)
        level = surge.surge_level(waiting, len(rows))
        max_detour = batching.MAX_DETOUR_KM
        if surge.is_surge(level):
            max_detour = batching.MAX_DETOUR_IN_SURGE_KM
        partners = await batching.find_batch_partners(conn, order, rider_ids, max_detour)

        best = None
        best_rank = None
        for row in rows:
            rider_id = str(row["id"])
            partner = partners.get(rider_id)
            # Tuples are compared left to right, and False sorts before True.
            rank = (row["times_offered"], is_quiet[rider_id], partner is None, distance_of[rider_id])
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best = Choice(row["id"], distance_of[rider_id], partner)

        if best is None:
            continue
        looked_at_everyone = len(nearby) < limit
        found_new_active_rider = best_rank[0] == 0 and not best_rank[1]
        if looked_at_everyone or found_new_active_rider or limit == 500:
            return best, level
    return None, level


async def lock_rider_if_free(conn, rider_id):
    """Lock the rider row, then check again. Another order may have taken the last slot meanwhile."""
    rider = await conn.fetchrow(
        "SELECT active_load, capacity FROM riders WHERE id = $1 FOR NO KEY UPDATE", rider_id
    )
    open_offers = await conn.fetchval(
        """
        SELECT count(*) FROM offers
        WHERE rider_id = $1 AND status = 'PENDING' AND expires_at > clock_timestamp()
        """,
        rider_id,
    )
    return rider["active_load"] + open_offers < rider["capacity"]


# ---------- The worker's job for one order ----------

async def process_order(order_id):
    """Look at one order and do the next right thing. Safe to run any number of times."""
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            order = await conn.fetchrow(
                """
                SELECT o.id, o.status, o.rider_id, o.delivery_lat, o.delivery_lng, r.lat, r.lng,
                       extract(epoch FROM clock_timestamp() - o.ready_at)::float AS waited_seconds,
                       o.ready_at < clock_timestamp() - make_interval(secs => $2) AS too_old
                FROM orders o JOIN restaurants r ON r.id = o.restaurant_id
                WHERE o.id = $1
                FOR UPDATE OF o
                """,
                order_id, settings.dispatch_give_up_minutes * 60,
            )
            if order is None or order["status"] != "READY" or order["rider_id"] is not None:
                await dispatch_queue.remove(order_id)       # nothing left to dispatch
                return

            # Is a rider still thinking about it?
            seconds_left = await conn.fetchval(
                """
                SELECT extract(epoch FROM expires_at - clock_timestamp())::float
                FROM offers WHERE order_id = $1 AND status = 'PENDING'
                """,
                order["id"],
            )
            if seconds_left is not None:
                if seconds_left > 0:
                    await dispatch_queue.schedule(order_id, time.time() + seconds_left)
                    return
                await conn.execute(
                    "UPDATE offers SET status = 'EXPIRED' WHERE order_id = $1 AND status = 'PENDING'",
                    order["id"],
                )

            if order["too_old"]:
                logger.warning("No rider found for order %s in time; giving up", order_id)
                await dispatch_queue.remove(order_id)
                return

            choice, level = await find_best_rider(conn, order)
            if choice is None:
                delay = surge.retry_delay(order["waited_seconds"], level)
                await dispatch_queue.schedule(order_id, time.time() + delay)
                return
            if not await lock_rider_if_free(conn, choice.rider_id):
                await dispatch_queue.schedule(order_id)     # lost the race: try again at once
                return

            await conn.execute(
                """
                INSERT INTO offers (order_id, rider_id, distance_km, batched_with, surge, expires_at)
                VALUES ($1, $2, $3, $4, $5, clock_timestamp() + make_interval(secs => $6))
                """,
                order["id"], choice.rider_id, choice.distance_km, choice.batched_with, level,
                float(settings.offer_timeout_seconds),
            )
            # Come back when the offer runs out. This is done BEFORE the commit, so a
            # fast "decline" (which reschedules to now) can never be overwritten by us.
            await dispatch_queue.schedule(order_id, time.time() + settings.offer_timeout_seconds)


async def run_job(order_id):
    try:
        await process_order(order_id)
    except Exception:
        logger.exception("Dispatch failed for order %s; will retry", order_id)
        await dispatch_queue.schedule(order_id, time.time() + 1)


async def run_worker():
    """Background loop: take due orders from the queue and process them in parallel."""
    while True:
        try:
            order_ids = await dispatch_queue.claim_due(JOBS_AT_ONCE)
            if len(order_ids) == 0:
                await asyncio.sleep(IDLE_SLEEP_SECONDS)
                continue
            jobs = []
            for order_id in order_ids:
                jobs.append(run_job(order_id))
            await asyncio.gather(*jobs)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Dispatch worker error; will retry")
            await asyncio.sleep(1)


async def requeue_forgotten_orders():
    """Safety net. Postgres is the truth: any READY order without a rider must be in the queue.

    Covers a crash between "order saved as READY" and "order queued", or Redis losing its data.
    """
    rows = await get_pool().fetch(
        """
        SELECT id FROM orders
        WHERE status = 'READY' AND rider_id IS NULL
          AND ready_at > clock_timestamp() - make_interval(secs => $1)
        ORDER BY ready_at LIMIT 1000
        """,
        settings.dispatch_give_up_minutes * 60,
    )
    for row in rows:
        await dispatch_queue.schedule_if_missing(row["id"])


async def run_safety_net():
    while True:
        try:
            await requeue_forgotten_orders()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Dispatch safety net failed; will retry")
        await asyncio.sleep(SAFETY_NET_EVERY_SECONDS)


# ---------- The rider's answer ----------

async def accept_offer(rider_id, offer_id):
    """Assign the order to this rider, or raise. All steps happen in one transaction."""
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            offer = await conn.fetchrow(
                "SELECT order_id FROM offers WHERE id = $1 AND rider_id = $2", offer_id, rider_id
            )
            if offer is None:
                raise ApiError(404, "NOT_FOUND", "Offer not found")

            # Take the order's lock. The worker needs the same lock to expire an offer
            # or create a new one, so it cannot interfere until we finish.
            order = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", offer["order_id"])

            # Step 1: the offer must still be open AND in time. clock_timestamp() is the
            # real current time; now() would be frozen at the start of the transaction.
            accepted = await conn.fetchval(
                """
                UPDATE offers SET status = 'ACCEPTED', responded_at = clock_timestamp()
                WHERE id = $1 AND status = 'PENDING' AND expires_at > clock_timestamp()
                RETURNING id
                """,
                offer_id,
            )
            if accepted is None:
                status = await conn.fetchval("SELECT status FROM offers WHERE id = $1", offer_id)
                if status == "ACCEPTED":
                    return order             # the same rider retried: same answer, no second effect
                if status in ("PENDING", "EXPIRED"):
                    raise ApiError(409, "OFFER_EXPIRED", "This offer has expired")
                raise ApiError(409, "OFFER_NOT_AVAILABLE", "This offer is no longer available", {"status": status})

            # Step 2: the rider must have room for one more order.
            has_room = await conn.fetchval(
                """
                UPDATE riders SET active_load = active_load + 1
                WHERE id = $1 AND active_load < capacity
                RETURNING id
                """,
                rider_id,
            )
            if has_room is None:
                raise ApiError(409, "RIDER_AT_CAPACITY", "You are already carrying your maximum")

            # Step 3: the order must still be waiting for a rider.
            updated = await conn.fetchrow(
                """
                UPDATE orders SET rider_id = $2, assigned_at = clock_timestamp(), updated_at = clock_timestamp()
                WHERE id = $1 AND status = 'READY' AND rider_id IS NULL
                RETURNING *
                """,
                offer["order_id"], rider_id,
            )
            if updated is None:
                raise ApiError(409, "ORDER_NOT_AVAILABLE", "This order no longer needs a rider")
            return updated
    # Raising inside the transaction block undoes every step above.


async def decline_offer(rider_id, offer_id):
    async with get_pool().acquire() as conn:
        order_id = await conn.fetchval(
            """
            UPDATE offers SET status = 'DECLINED', responded_at = clock_timestamp()
            WHERE id = $1 AND rider_id = $2 AND status = 'PENDING' AND expires_at > clock_timestamp()
            RETURNING order_id
            """,
            offer_id, rider_id,
        )
    if order_id is None:
        raise ApiError(409, "OFFER_NOT_AVAILABLE", "This offer is not open")
    await dispatch_queue.schedule(order_id)          # find the next rider immediately
    return order_id


async def list_open_offers(rider_id):
    return await get_pool().fetch(
        """
        SELECT id, order_id, distance_km, batched_with, surge, created_at, expires_at FROM offers
        WHERE rider_id = $1 AND status = 'PENDING' AND expires_at > clock_timestamp()
        ORDER BY created_at
        """,
        rider_id,
    )
