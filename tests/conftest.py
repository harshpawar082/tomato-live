"""Shared test setup. Tests run against a real Postgres and Redis (see README)."""

import hashlib
import hmac
import json
import os
import time
import uuid

# Settings are read when the app is imported, so set them first.
# Tests use their own database and Redis db number, because they wipe all data.
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/tomato_test")
os.environ["REDIS_URL"] = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")
os.environ["PAYMENT_WEBHOOK_SECRET"] = "whsec_aiopen_r2_test"
os.environ["EVAL_HOOKS_ENABLED"] = "true"
os.environ["LLM_API_KEY"] = ""             # tests never call the real AI service
os.environ["BACKGROUND_JOBS_ENABLED"] = "false"    # started below, after the data is wiped
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long"

import httpx
import pytest

from app import db, redis_client
from app.config import settings
from app.main import app, start_background_jobs, stop_background_jobs

WEBHOOK_SECRET = "whsec_aiopen_r2_test"
NEAR = {"lat": 12.9716, "lng": 77.5946}


@pytest.fixture
async def client():
    # Run the app's startup/shutdown, wipe all data, then give each test a fresh HTTP client.
    async with app.router.lifespan_context(app):
        await db.get_pool().execute(
            "TRUNCATE offers, payment_events, order_events, orders, riders, restaurants, users CASCADE"
        )
        await redis_client.get_redis().flushdb()
        settings.offer_timeout_seconds = 30.0
        jobs = start_background_jobs()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
            yield http_client
        await stop_background_jobs(jobs)


def auth(token):
    return {"Authorization": "Bearer " + token}


async def make_actors(client, riders=0, restaurants=0, customers=0, capacity=2):
    response = await client.post(
        "/api/eval/actors",
        json={
            "riders": riders,
            "restaurants": restaurants,
            "customers": customers,
            "near": NEAR,
            "rider_capacity": capacity,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def place_order(client, customer, restaurant, key=None, price=150.0):
    if key is None:
        key = str(uuid.uuid4())
    headers = auth(customer["token"])
    headers["Idempotency-Key"] = key
    body = {"restaurant_id": restaurant["id"], "items": [{"name": "Dosa", "quantity": 2, "price": price}]}
    return await client.post("/api/orders", json=body, headers=headers)


def signed_webhook(event, timestamp=None, secret=WEBHOOK_SECRET):
    """Returns (raw_body_bytes, headers) exactly as the mock payment provider would send them."""
    if timestamp is None:
        timestamp = int(time.time())
    raw = json.dumps(event).encode("utf-8")
    signature = hmac.new(secret.encode(), str(timestamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
    headers = {"X-Signature": "t=" + str(timestamp) + ",v1=" + signature, "Content-Type": "application/json"}
    return raw, headers


async def pay(client, order):
    event = {
        "id": "evt_" + uuid.uuid4().hex,
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": order["total"]},
    }
    raw, headers = signed_webhook(event)
    return await client.post("/api/payments/webhook", content=raw, headers=headers)
