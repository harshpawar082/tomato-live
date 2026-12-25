"""Payment webhook from the (mock) payment provider.

Security checks, in order:
  1. Signature: X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>.
     Only someone who knows the secret can produce a valid v1, so forged events fail.
  2. Freshness: t must be within WEBHOOK_TOLERANCE_SECONDS of now. An old signed
     event that an attacker captured and sends again (a replay) fails here.
  3. Idempotency: each event id is stored once (primary key). If the provider
     retries the same event, we answer 200 but do nothing a second time.
"""

import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Request

from app import events
from app.config import settings
from app.db import get_pool
from app.errors import ApiError
from app.eta import estimate_seconds, utc_now
from app.security import parse_uuid

router = APIRouter(prefix="/api/payments", tags=["payments"])


def parse_signature_header(header_value):
    """'t=123,v1=abc' -> (123, ['abc']). Returns (None, []) if the header is malformed."""
    timestamp = None
    signatures = []
    if header_value is None:
        return timestamp, signatures

    for part in header_value.split(","):
        part = part.strip()
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return None, []
        elif key == "v1":
            signatures.append(value)
    return timestamp, signatures


def expected_signature(secret, timestamp, raw_body):
    signed_payload = str(timestamp).encode("utf-8") + b"." + raw_body
    return hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()


def verify_signature(header_value, raw_body):
    if settings.payment_webhook_secret == "":
        raise ApiError(500, "WEBHOOK_NOT_CONFIGURED", "PAYMENT_WEBHOOK_SECRET is not set on the server")

    timestamp, signatures = parse_signature_header(header_value)
    if timestamp is None or len(signatures) == 0:
        raise ApiError(401, "INVALID_SIGNATURE", "Missing or malformed X-Signature header")

    age = abs(int(time.time()) - timestamp)
    if age > settings.webhook_tolerance_seconds:
        raise ApiError(401, "STALE_SIGNATURE", "Webhook timestamp is too old or in the future (possible replay)")

    expected = expected_signature(settings.payment_webhook_secret, timestamp, raw_body)
    for candidate in signatures:
        # compare_digest takes the same time whether the first or last character differs,
        # so an attacker cannot guess the signature one character at a time.
        if hmac.compare_digest(candidate, expected):
            return
    raise ApiError(401, "INVALID_SIGNATURE", "Signature does not match")


def read_event(raw_body):
    try:
        event = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "VALIDATION_ERROR", "Body is not valid JSON")

    if not isinstance(event, dict):
        raise ApiError(400, "VALIDATION_ERROR", "Body must be a JSON object")
    event_id = event.get("id")
    event_type = event.get("type")
    data = event.get("data")
    if not isinstance(event_id, str) or event_id == "" or len(event_id) > 200:
        raise ApiError(400, "VALIDATION_ERROR", "Event needs a string id")
    if not isinstance(event_type, str):
        raise ApiError(400, "VALIDATION_ERROR", "Event needs a type")
    if not isinstance(data, dict) or "order_id" not in data:
        raise ApiError(400, "VALIDATION_ERROR", "Event needs data.order_id")

    amount = None
    if data.get("amount") is not None:
        try:
            amount = Decimal(str(data.get("amount")))
        except InvalidOperation:
            raise ApiError(400, "VALIDATION_ERROR", "data.amount must be a number")

    return event_id, event_type, str(data["order_id"]), amount


@router.post("/webhook")
async def payment_webhook(request: Request):
    # We must sign-check the exact bytes received, not a re-encoded copy.
    raw_body = await request.body()
    return await process_webhook(raw_body, request.headers.get("X-Signature"))


async def process_webhook(raw_body, signature_header):
    verify_signature(signature_header, raw_body)

    event_id, event_type, order_id_text, amount = read_event(raw_body)
    order_id = parse_uuid(order_id_text, "Order")

    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            order = await conn.fetchrow(
                """
                SELECT o.*, r.lat AS restaurant_lat, r.lng AS restaurant_lng
                FROM orders o JOIN restaurants r ON r.id = o.restaurant_id
                WHERE o.id = $1 FOR UPDATE OF o
                """,
                order_id,
            )
            if order is None:
                raise ApiError(404, "NOT_FOUND", "Order not found")

            # Record the event. If this id is already stored, the provider is retrying
            # an event we already handled: do nothing more.
            inserted = await conn.fetchval(
                """
                INSERT INTO payment_events (id, order_id, type, amount)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (id) DO NOTHING
                RETURNING id
                """,
                event_id, order_id, event_type, amount,
            )
            if inserted is None:
                return {"received": True, "duplicate": True}

            if event_type == "payment.succeeded":
                # The amount paid must match what the order costs.
                if amount is None or amount != order["total"]:
                    received = None
                    if amount is not None:
                        received = float(amount)
                    # Raising rolls back the transaction, so the event is not stored.
                    raise ApiError(
                        400,
                        "AMOUNT_MISMATCH",
                        "Paid amount does not match the order total",
                        {"expected": float(order["total"]), "received": received},
                    )
                if order["payment_status"] != "PAID":
                    # The delivery promise starts when we have the money. "Late" is measured against it.
                    promised_at = None
                    seconds = estimate_seconds(order, None)
                    if seconds is not None:
                        promised_at = utc_now() + timedelta(seconds=seconds)
                    await conn.execute(
                        """
                        UPDATE orders SET payment_status = 'PAID', paid_at = now(), updated_at = now(), promised_at = $2
                        WHERE id = $1
                        """,
                        order_id, promised_at,
                    )
            elif event_type == "payment.failed":
                if order["payment_status"] == "PENDING":
                    await conn.execute(
                        "UPDATE orders SET payment_status = 'FAILED', updated_at = now() WHERE id = $1",
                        order_id,
                    )
            # Any other event type is stored but changes nothing.

    await events.publish_order_changed(order_id)
    return {"received": True, "duplicate": False}
