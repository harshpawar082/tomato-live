"""Dispatch tests, including the races (requirement G1). The real worker runs in the background."""

import asyncio
import time

from app import dispatch, dispatch_queue, locations
from app.config import settings
from app.db import get_pool
from app.redis_client import get_redis
from tests.conftest import auth, make_actors
from tests.helpers import accept, get_offers, make_ready_order, ping, set_status, wait_for_offer


async def test_nearest_rider_gets_offer_and_full_delivery_works(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1)
    far = actors["riders"][0]
    near = actors["riders"][1]
    await ping(client, far, 0.03)
    await ping(client, near, 0.003)

    order = await make_ready_order(client, actors)
    offer = await wait_for_offer(client, near)
    assert offer["order_id"] == order["id"]
    assert await get_offers(client, far) == []

    response = await accept(client, near, offer)
    assert response.status_code == 200, response.text
    assert response.json()["order"]["rider_id"] == near["id"]
    # Retrying the same accept is harmless.
    assert (await accept(client, near, offer)).status_code == 200
    assert await get_pool().fetchval("SELECT active_load FROM riders WHERE id = $1", near["id"]) == 1

    assert (await set_status(client, order, far, "PICKED_UP")).status_code == 403
    assert (await set_status(client, order, near, "PICKED_UP")).status_code == 200
    assert (await set_status(client, order, near, "DELIVERED")).status_code == 200
    assert await get_pool().fetchval("SELECT active_load FROM riders WHERE id = $1", near["id"]) == 0


async def test_timeout_moves_offer_to_next_rider_and_late_accept_fails(client):
    settings.offer_timeout_seconds = 1.0
    actors = await make_actors(client, riders=2, restaurants=1, customers=1)
    first = actors["riders"][0]
    second = actors["riders"][1]
    await ping(client, first, 0.003)
    await ping(client, second, 0.03)

    await make_ready_order(client, actors)
    old_offer = await wait_for_offer(client, first)
    new_offer = await wait_for_offer(client, second)       # arrives after the first one expires

    late = await accept(client, first, old_offer)
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "OFFER_EXPIRED"
    assert (await accept(client, second, new_offer)).status_code == 200


async def test_late_accept_fails_even_if_worker_has_not_run(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1)
    rider = actors["riders"][0]
    await make_ready_order(client, actors)
    offer = await wait_for_offer(client, rider)
    # Time is up, but the offer row still says PENDING.
    await get_pool().execute("UPDATE offers SET expires_at = clock_timestamp() - interval '1 millisecond'")
    response = await accept(client, rider, offer)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "OFFER_EXPIRED"


async def test_decline_moves_to_next_rider_at_once(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1)
    first = actors["riders"][0]
    second = actors["riders"][1]
    await ping(client, first, 0.003)
    await ping(client, second, 0.03)
    await make_ready_order(client, actors)
    offer = await wait_for_offer(client, first)
    url = "/api/riders/" + first["id"] + "/offers/" + offer["offer_id"] + "/decline"
    assert (await client.post(url, headers=auth(first["token"]))).status_code == 200
    await wait_for_offer(client, second, timeout=2)


async def test_other_rider_cannot_use_the_offer(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1)
    first = actors["riders"][0]
    second = actors["riders"][1]
    await ping(client, first, 0.003)
    await ping(client, second, 0.03)
    await make_ready_order(client, actors)
    offer = await wait_for_offer(client, first)
    assert (await accept(client, second, offer)).status_code == 404
    url = "/api/riders/" + first["id"] + "/offers/" + offer["offer_id"] + "/accept"
    assert (await client.post(url, headers=auth(second["token"]))).status_code == 403


async def test_cancelled_order_cannot_be_accepted(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1)
    rider = actors["riders"][0]
    order = await make_ready_order(client, actors)
    offer = await wait_for_offer(client, rider)
    from app.security import create_token
    admin = {"token": create_token(actors["customers"][0]["id"], "admin")}
    assert (await set_status(client, order, admin, "CANCELLED")).status_code == 200
    assert (await accept(client, rider, offer)).status_code == 409
    assert await get_offers(client, rider) == []


async def test_parallel_workers_create_one_offer(client):
    """RACE: 20 workers process the same order at the same moment."""
    actors = await make_actors(client, riders=10, restaurants=1, customers=1)
    order = await make_ready_order(client, actors)
    jobs = []
    for i in range(20):
        jobs.append(dispatch.process_order(order["id"]))
    await asyncio.gather(*jobs)
    assert await get_pool().fetchval("SELECT count(*) FROM offers") == 1


async def test_parallel_orders_never_exceed_capacity(client):
    """RACE: 12 orders compete for 1 rider with capacity 2; every accept is sent 5 times."""
    actors = await make_actors(client, riders=1, restaurants=1, customers=1, capacity=2)
    rider = actors["riders"][0]
    jobs = []
    for i in range(12):
        jobs.append(make_ready_order(client, actors))
    await asyncio.gather(*jobs)
    await asyncio.sleep(1)

    offers = await get_offers(client, rider)
    assert len(offers) == 2
    accepts = []
    for offer in offers:
        for i in range(5):
            accepts.append(accept(client, rider, offer))
    for response in await asyncio.gather(*accepts):
        assert response.status_code == 200
    await asyncio.sleep(2.5)                       # give the worker time to (wrongly) offer more
    assert await get_offers(client, rider) == []
    assert await get_pool().fetchval("SELECT active_load FROM riders") == 2
    assert await get_pool().fetchval("SELECT count(*) FROM orders WHERE rider_id IS NOT NULL") == 2


async def test_accept_racing_with_expiry_never_assigns_twice(client):
    """RACE: riders accept at the exact moment the worker moves their offers to someone else."""
    settings.offer_timeout_seconds = 0.3
    actors = await make_actors(client, riders=8, restaurants=1, customers=1, capacity=5)
    jobs = []
    for i in range(20):
        jobs.append(make_ready_order(client, actors))
    await asyncio.gather(*jobs)

    accepted = []

    async def rider_loop(rider):
        deadline = time.time() + 15
        while time.time() < deadline and len(accepted) < 20:
            for offer in await get_offers(client, rider):
                await asyncio.sleep(0.27)          # answer right around the deadline
                response = await accept(client, rider, offer)
                assert response.status_code in (200, 409), response.text
                if response.status_code == 200:
                    accepted.append(offer["order_id"])
            await asyncio.sleep(0.01)

    loops = []
    for rider in actors["riders"]:
        loops.append(rider_loop(rider))
    await asyncio.gather(*loops)

    assert len(accepted) == 20
    assert len(set(accepted)) == 20                # no order was won twice
    rows = await get_pool().fetch(
        """
        SELECT r.active_load, r.capacity, (SELECT count(*) FROM orders o WHERE o.rider_id = r.id) AS carrying
        FROM riders r
        """
    )
    for row in rows:
        assert row["active_load"] == row["carrying"]
        assert row["active_load"] <= row["capacity"]


async def test_safety_net_requeues_lost_order(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1)
    order = await make_ready_order(client, actors)
    await wait_for_offer(client, actors["riders"][0])
    await dispatch_queue.remove(order["id"])       # pretend Redis lost it
    await dispatch.requeue_forgotten_orders()
    assert await dispatch_queue.get_redis().zscore(dispatch_queue.QUEUE_KEY, order["id"]) is not None


async def test_old_unassigned_order_stops_taking_up_riders(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    old_order = await make_ready_order(client, actors)
    await get_pool().execute("UPDATE orders SET ready_at = ready_at - interval '11 minutes'")
    rider = (await make_actors(client, riders=1, capacity=1))["riders"][0]
    await asyncio.sleep(2.5)                       # longer than the worker's retry delay
    await dispatch.requeue_forgotten_orders()
    assert await get_offers(client, rider) == []

    new_order = await make_ready_order(client, actors)
    offer = await wait_for_offer(client, rider)
    assert offer["order_id"] == new_order["id"]
    assert offer["order_id"] != old_order["id"]


async def test_active_rider_is_preferred_over_a_closer_quiet_one(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1, capacity=1)
    quiet = actors["riders"][0]
    active = actors["riders"][1]
    await ping(client, quiet, 0.001)
    await ping(client, active, 0.03)
    # The closer rider has been silent for 30 seconds: still online, but probably gone.
    await get_redis().zadd(locations.LAST_SEEN_KEY, {quiet["id"]: time.time() - 30})

    first_order = await make_ready_order(client, actors)
    offer = await wait_for_offer(client, active)
    assert offer["order_id"] == first_order["id"]
    await accept(client, active, offer)

    # When nobody else is free, the quiet rider still gets the next order.
    second_order = await make_ready_order(client, actors)
    offer = await wait_for_offer(client, quiet)
    assert offer["order_id"] == second_order["id"]
