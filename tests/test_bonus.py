"""Bonus features: rate limiting, batching two orders, surge-aware assignment. Plus flexible order input."""

import asyncio
import uuid

from app import rate_limit
from app.batching import detour_km
from app.db import get_pool
from app.security import create_token
from tests.conftest import NEAR, auth, make_actors, pay
from tests.helpers import accept, get_offers, ping, set_status, wait_for_offer


async def ready_order_to(client, customer, restaurant, d_lat, d_lng=0.0):
    """A READY order going to a point relative to the restaurant."""
    headers = auth(customer["token"])
    headers["Idempotency-Key"] = str(uuid.uuid4())
    body = {
        "restaurant_id": restaurant["id"], "total": 200,
        "delivery": {"lat": NEAR["lat"] + d_lat, "lng": NEAR["lng"] + d_lng},
    }
    order = (await client.post("/api/orders", json=body, headers=headers)).json()
    await pay(client, order)
    await set_status(client, order, restaurant, "ACCEPTED")
    assert (await set_status(client, order, restaurant, "READY")).status_code == 200
    return order


# ---------- Batching ----------

def test_detour():
    shop = (12.97, 77.59)
    on_the_way = detour_km(shop, (13.00, 77.59), (12.985, 77.59))
    opposite = detour_km(shop, (13.00, 77.59), (12.94, 77.59))
    assert on_the_way < 0.01
    assert opposite > 6


async def test_second_order_on_the_route_goes_to_the_same_rider(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1, capacity=2)
    first = actors["riders"][0]
    second = actors["riders"][1]
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    await ping(client, first, 0.01)
    order_a = await ready_order_to(client, customer, restaurant, 0.03)
    await accept(client, first, await wait_for_offer(client, first))

    # Another free rider is now much closer, but the first one is riding that way anyway.
    await ping(client, second, 0.0005)
    order_b = await ready_order_to(client, customer, restaurant, 0.02)
    offer = await wait_for_offer(client, first)
    assert offer["order_id"] == order_b["id"]
    assert offer["batched_with_order_id"] == order_a["id"]
    assert (await accept(client, first, offer)).status_code == 200

    # A third order never makes the batch bigger than two.
    order_c = await ready_order_to(client, customer, restaurant, 0.025)
    offer = await wait_for_offer(client, second)
    assert offer["order_id"] == order_c["id"]


async def test_order_in_the_other_direction_is_not_batched(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1, capacity=2)
    first = actors["riders"][0]
    second = actors["riders"][1]
    await ping(client, first, 0.01)
    await ready_order_to(client, actors["customers"][0], actors["restaurants"][0], 0.03)
    await accept(client, first, await wait_for_offer(client, first))
    await ping(client, second, 0.0005)
    await ready_order_to(client, actors["customers"][0], actors["restaurants"][0], -0.03)
    offer = await wait_for_offer(client, second)
    assert offer["batched_with_order_id"] is None


async def test_eta_counts_the_first_stop_of_a_batch(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1, capacity=2)
    rider = actors["riders"][0]
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    await ping(client, rider, 0.0)
    # The far customer is due north; the near one is off to the side, so the first stop costs time.
    far = await ready_order_to(client, customer, restaurant, 0.03)
    await accept(client, rider, await wait_for_offer(client, rider))

    async def eta_minutes():
        body = {"question": "where is it?", "order_id": far["id"]}
        return (await client.post("/api/support/ask", json=body, headers=auth(customer["token"]))).json()["eta_minutes"]

    alone = await eta_minutes()
    await ready_order_to(client, customer, restaurant, 0.01, 0.008)
    await accept(client, rider, await wait_for_offer(client, rider))
    assert await eta_minutes() > alone


# ---------- Surge ----------

async def test_surge_level_and_wider_search(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1, capacity=1)
    rider = actors["riders"][0]
    admin = {"token": create_token(actors["customers"][0]["id"], "admin")}
    await ping(client, rider, 0.12)                     # about 13 km away: outside the normal 10 km

    # One waiting order is no surge, so the far rider is left alone.
    await ready_order_to(client, actors["customers"][0], actors["restaurants"][0], 0.01)
    await asyncio.sleep(2.5)
    assert await get_offers(client, rider) == []

    # Two waiting orders and nobody free nearby: surge.
    await ready_order_to(client, actors["customers"][0], actors["restaurants"][0], 0.01)
    url = "/api/ops/surge?lat=" + str(NEAR["lat"]) + "&lng=" + str(NEAR["lng"])
    report = (await client.get(url, headers=auth(admin["token"]))).json()
    offer = await wait_for_offer(client, rider)
    assert offer["surge"] >= 1.5
    assert report["free_riders"] == 0
    assert (await client.get(url, headers=auth(rider["token"]))).status_code == 403


# ---------- Rate limiting ----------

async def test_support_questions_are_limited_per_user(client):
    actors = await make_actors(client, customers=2)
    body = {"question": "where is my order?"}
    codes = []
    for i in range(31):
        response = await client.post("/api/support/ask", json=body, headers=auth(actors["customers"][0]["token"]))
        codes.append(response.status_code)
    assert codes[:30] == [200] * 30
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "RATE_LIMITED"
    assert int(response.headers["Retry-After"]) >= 1
    # Another user has their own bucket.
    other = await client.post("/api/support/ask", json=body, headers=auth(actors["customers"][1]["token"]))
    assert other.status_code == 200


async def test_password_guessing_is_slowed_down(client):
    body = {"email": "victim@example.com", "password": "wrong-guess"}
    codes = []
    for i in range(12):
        codes.append((await client.post("/api/auth/login", json=body)).status_code)
    assert codes[:10] == [401] * 10
    assert codes[10:] == [429, 429]


async def test_parallel_requests_cannot_share_a_token(client, monkeypatch):
    monkeypatch.setitem(rate_limit.LIMITS, "user", (20, 0.001))
    actors = await make_actors(client, customers=1)
    calls = []
    for i in range(50):
        calls.append(client.get("/api/orders", headers=auth(actors["customers"][0]["token"])))
    allowed = 0
    for response in await asyncio.gather(*calls):
        if response.status_code == 200:
            allowed = allowed + 1
    assert allowed == 20


# ---------- Flexible order input and test logins ----------

async def test_common_field_names_are_accepted(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    restaurant_id = actors["restaurants"][0]["id"]
    bodies = [
        {"restaurantId": restaurant_id, "items": [{"item": "Dosa", "qty": 2, "unit_price": 50}],
         "dropoff": {"latitude": 12.98, "longitude": 77.6}},
        {"restaurant_id": restaurant_id, "total_amount": 100, "delivery_lat": 12.98, "delivery_lng": 77.6},
        {"restaurant_id": restaurant_id, "items": [{"name": "Dosa", "price": 50, "quantity": 2}],
         "delivery_address": {"lat": 12.98, "lng": 77.6}},
        {"restaurant_id": restaurant_id, "items": [{"name": "Dosa"}], "location": {"lat": 12.98, "lng": 77.6}},
    ]
    for body in bodies:
        headers = auth(actors["customers"][0]["token"])
        headers["Idempotency-Key"] = str(uuid.uuid4())
        response = await client.post("/api/orders", json=body, headers=headers)
        assert response.status_code == 201, response.text
        assert response.json()["total"] == 100.0
        assert response.json()["delivery"] == {"lat": 12.98, "lng": 77.6}


async def test_demo_logins_work(client):
    from app.main import DEMO_PASSWORD, DEMO_USERS, create_demo_users
    await create_demo_users()
    await create_demo_users()                            # a second start changes nothing
    for email, role, name in DEMO_USERS:
        response = await client.post("/api/auth/login", json={"email": email, "password": DEMO_PASSWORD})
        assert response.status_code == 200
        assert response.json()["user"]["role"] == role
    assert await get_pool().fetchval("SELECT count(*) FROM riders") == 1
