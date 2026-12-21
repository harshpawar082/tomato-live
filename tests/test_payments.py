import time
import uuid

from tests.conftest import auth, make_actors, place_order, signed_webhook


async def setup_order(client):
    actors = await make_actors(client, restaurants=1, customers=1)
    order = (await place_order(client, actors["customers"][0], actors["restaurants"][0])).json()
    return actors, order


def success_event(order, amount=None):
    if amount is None:
        amount = order["total"]
    return {
        "id": "evt_" + uuid.uuid4().hex,
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": amount},
    }


async def get_order(client, actors, order):
    response = await client.get("/api/orders/" + order["id"], headers=auth(actors["customers"][0]["token"]))
    return response.json()


async def test_valid_webhook_marks_paid(client):
    actors, order = await setup_order(client)
    raw, headers = signed_webhook(success_event(order))
    response = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert response.status_code == 200, response.text
    assert (await get_order(client, actors, order))["payment_status"] == "PAID"


async def test_forged_signature_rejected(client):
    actors, order = await setup_order(client)
    raw, headers = signed_webhook(success_event(order), secret="wrong-secret")
    response = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"
    assert (await get_order(client, actors, order))["payment_status"] == "PENDING"


async def test_tampered_body_rejected(client):
    actors, order = await setup_order(client)
    raw, headers = signed_webhook(success_event(order))
    tampered = raw.replace(b"payment.succeeded", b"payment.succeedeD")
    response = await client.post("/api/payments/webhook", content=tampered, headers=headers)
    assert response.status_code == 401


async def test_old_timestamp_rejected_as_replay(client):
    actors, order = await setup_order(client)
    raw, headers = signed_webhook(success_event(order), timestamp=int(time.time()) - 3600)
    response = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "STALE_SIGNATURE"


async def test_missing_signature_rejected(client):
    actors, order = await setup_order(client)
    response = await client.post("/api/payments/webhook", json=success_event(order))
    assert response.status_code == 401


async def test_duplicate_event_processed_once(client):
    actors, order = await setup_order(client)
    raw, headers = signed_webhook(success_event(order))
    first = await client.post("/api/payments/webhook", content=raw, headers=headers)
    second = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert first.json()["duplicate"] is False
    assert second.status_code == 200
    assert second.json()["duplicate"] is True


async def test_wrong_amount_rejected(client):
    actors, order = await setup_order(client)
    raw, headers = signed_webhook(success_event(order, amount=1.0))
    response = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_MISMATCH"
    assert (await get_order(client, actors, order))["payment_status"] == "PENDING"
