import asyncio

from tests.conftest import auth, make_actors, pay, place_order


async def test_create_order_returns_id_status_total(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    response = await place_order(client, actors["customers"][0], actors["restaurants"][0], price=120.5)
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "PLACED"
    assert order["total"] == 241.0
    assert "id" in order


async def test_same_idempotency_key_returns_same_order(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]

    first = await place_order(client, customer, restaurant, key="key-1")
    second = await place_order(client, customer, restaurant, key="key-1")
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]


async def test_parallel_requests_with_same_key_create_one_order(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]

    tasks = []
    for i in range(10):
        tasks.append(place_order(client, customer, restaurant, key="race-key"))
    responses = await asyncio.gather(*tasks)

    ids = set()
    for response in responses:
        assert response.status_code in (200, 201), response.text
        ids.add(response.json()["id"])
    assert len(ids) == 1

    listing = await client.get("/api/orders", headers=auth(customer["token"]))
    assert len(listing.json()["orders"]) == 1


async def test_same_key_different_body_is_rejected(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    await place_order(client, customer, restaurant, key="k", price=100)
    response = await place_order(client, customer, restaurant, key="k", price=999)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


async def test_missing_idempotency_key(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    response = await client.post(
        "/api/orders",
        json={"restaurant_id": actors["restaurants"][0]["id"], "total": 100},
        headers=auth(actors["customers"][0]["token"]),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"


async def test_only_customers_create_orders(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1)
    response = await place_order(client, actors["riders"][0], actors["restaurants"][0])
    assert response.status_code == 403


async def test_validation_error_format(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    headers = auth(actors["customers"][0]["token"])
    headers["Idempotency-Key"] = "v1"
    body = {"restaurant_id": actors["restaurants"][0]["id"], "items": [{"name": "Dosa", "price": -5}]}
    response = await client.post("/api/orders", json=body, headers=headers)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"][0]["field"] == "items.0.price"


async def test_happy_path_until_ready_and_illegal_moves(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    order = (await place_order(client, customer, restaurant)).json()
    url = "/api/orders/" + order["id"] + "/status"

    # Cannot accept before payment.
    response = await client.post(url, json={"status": "ACCEPTED"}, headers=auth(restaurant["token"]))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PAYMENT_REQUIRED"

    assert (await pay(client, order)).status_code == 200

    # Customer cannot accept their own order.
    response = await client.post(url, json={"status": "ACCEPTED"}, headers=auth(customer["token"]))
    assert response.status_code == 403

    # Skipping a step is illegal.
    response = await client.post(url, json={"status": "DELIVERED"}, headers=auth(restaurant["token"]))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ILLEGAL_TRANSITION"

    response = await client.post(url, json={"status": "ACCEPTED"}, headers=auth(restaurant["token"]))
    assert response.status_code == 200
    assert response.json()["status"] == "ACCEPTED"

    # Customers can no longer cancel once the restaurant accepted.
    response = await client.post(url, json={"status": "CANCELLED"}, headers=auth(customer["token"]))
    assert response.status_code == 403

    response = await client.post(url, json={"status": "READY"}, headers=auth(restaurant["token"]))
    assert response.status_code == 200

    # Going backwards is illegal.
    response = await client.post(url, json={"status": "ACCEPTED"}, headers=auth(restaurant["token"]))
    assert response.status_code == 409


async def test_customer_can_cancel_placed_order(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    customer = actors["customers"][0]
    order = (await place_order(client, customer, actors["restaurants"][0])).json()
    url = "/api/orders/" + order["id"] + "/status"
    response = await client.post(url, json={"status": "CANCELLED", "reason": "changed mind"}, headers=auth(customer["token"]))
    assert response.status_code == 200
    assert response.json()["cancel_reason"] == "changed mind"

    # Nothing can follow CANCELLED.
    response = await client.post(url, json={"status": "PLACED"}, headers=auth(customer["token"]))
    assert response.status_code == 409


async def test_other_customer_cannot_see_order(client):
    actors = await make_actors(client, restaurants=1, customers=2)
    order = (await place_order(client, actors["customers"][0], actors["restaurants"][0])).json()
    response = await client.get("/api/orders/" + order["id"], headers=auth(actors["customers"][1]["token"]))
    assert response.status_code == 403
    response = await client.get("/api/orders/not-a-uuid", headers=auth(actors["customers"][1]["token"]))
    assert response.status_code == 404
