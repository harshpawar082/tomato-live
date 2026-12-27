# Tomato Live: order dispatch and live tracking backend

Backend for a food delivery platform. Customers place orders, restaurants accept and prepare them, the nearest free rider is offered each ready order, and customers track the rider live.

**Stack:** Python 3.13, FastAPI, Postgres 16, Redis 7, Docker.

- Live: https://tomato-live-production-ce578796.up.railway.app
- Design and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md)
- API docs (OpenAPI): `/docs`
- Demo: `/demo` plays real deliveries through this API on a map of Gwalior, by itself or step by step (needs `EVAL_HOOKS_ENABLED=true`). Map: Leaflet and OpenStreetMap.

## Run locally

You need Docker Desktop running.

```bash
cp .env.example .env          # then edit .env if you like
docker compose up --build
```

The API is at http://localhost:8000 and the docs at http://localhost:8000/docs.

Run the tests (while the stack is up, in a second terminal):

```bash
docker compose exec api pytest -q
```

## Environment variables

See [.env.example](.env.example). Important ones:

| Variable | Purpose |
|---|---|
| `JWT_SECRET` | Signs login tokens. Use a long random value. |
| `PAYMENT_WEBHOOK_SECRET` | HMAC secret for payment webhooks. Set to `whsec_aiopen_r2_test` for evaluation. |
| `EVAL_HOOKS_ENABLED` | `true` turns on `POST /api/eval/actors`. |
| `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` | AI support. Any OpenAI-compatible API, Gemini by default. Without a key, answers come from plain rules. |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Admin account created at startup. |

## Test logins

Created at startup when `EVAL_HOOKS_ENABLED=true`. The password is `tomato-demo` for all three:

| Role | Email |
|---|---|
| customer | `customer@demo.tomato` |
| restaurant | `restaurant@demo.tomato` |
| rider | `rider@demo.tomato` |

Log in with `POST /api/auth/login` and send the `access_token` as `Authorization: Bearer <token>`. `POST /api/eval/actors` creates as many extra users as you need, with ready-made tokens. The admin is set by `ADMIN_EMAIL` and `ADMIN_PASSWORD` on the deployment.

## API

All errors use one format:

```json
{"error": {"code": "ILLEGAL_TRANSITION", "message": "Cannot move an order from PLACED to DELIVERED", "details": {"from": "PLACED", "to": "DELIVERED"}}}
```

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/api/auth/register` | anyone | customer, restaurant or rider |
| POST | `/api/auth/login` | anyone | returns `access_token` |
| GET | `/api/auth/me` | logged in | |
| POST | `/api/orders` | customer | needs `Idempotency-Key` header |
| GET | `/api/orders` | logged in | your latest 50 orders |
| GET | `/api/orders/:id` | owner, restaurant, rider, admin | |
| POST | `/api/orders/:id/status` | depends on transition | body `{"status": "...", "reason": "optional"}` |
| POST | `/api/payments/webhook` | payment provider | signed with `X-Signature` |
| GET | `/api/orders/:id/track` | owner, restaurant, rider, admin | live SSE stream, see below |
| POST | `/api/support/ask` | logged in | body `{"question": "where is my order?", "order_id": "optional"}` |
| GET | `/api/ops/surge?lat=&lng=` | admin | waiting orders per free rider around a point |
| GET | `/api/ops/delays` | admin | delayed orders with a reason, and a count per reason |
| POST | `/api/riders/:id/location` | that rider, admin | body `{"lat": .., "lng": ..}`, sent every ~5 s |
| GET | `/api/riders/:id/location` | that rider, admin | last position and `online` flag |
| GET | `/api/riders/:id/offers` | that rider, admin | offers that can still be accepted |
| POST | `/api/riders/:id/offers/:offerId/accept` | that rider, admin | `409 OFFER_EXPIRED` after 30 s |
| POST | `/api/riders/:id/offers/:offerId/decline` | that rider, admin | moves to the next rider at once |
| GET | `/api/riders/nearby?lat=&lng=&radius_km=` | admin | online riders, nearest first |
| POST | `/api/eval/pay` | order's owner | plays the mock payment provider for `/demo`, only when `EVAL_HOOKS_ENABLED=true` |
| POST | `/api/eval/actors` | test hook | only when `EVAL_HOOKS_ENABLED=true` |

Create order body:

```json
{
  "restaurant_id": "<uuid>",
  "items": [{"name": "Masala Dosa", "quantity": 2, "price": 120}],
  "delivery": {"lat": 12.97, "lng": 77.59}
}
```

`items` can be replaced by `"total": 240`. Common other names also work, such as `qty`, `unit_price`, `dropoff` or `latitude`. There is no menu, so an item without a price counts as ₹100. If `delivery` is missing, the customer's saved home location is used.

### Rider locations

Pings never touch Postgres. Each ping is one Redis round trip (a pipeline of `GEOADD` + `ZADD` + `HSET`):

- `riders:geo`: GEO set of positions; `GEOSEARCH` finds the nearest riders.
- `riders:lastseen`: sorted set of rider id → last ping time. A rider silent for 60 s is offline.
- `rider:<id>:pos`: last known position, kept for a day for tracking.

Searches skip riders whose last ping is older than 60 s. A background job also removes them from the GEO set every 5 s, so searches stay small.

### Dispatch

Marking an order READY only puts its id on a Redis queue. A background worker does the rest:

1. Lock the order row. Stop if it no longer needs a rider.
2. Find the nearest online rider within 10 km who has a free slot (orders carried + open offers < capacity). Riders heard from in the last 12 s come before quieter ones, whose phone may be gone.
3. Create an offer valid for 30 s and schedule the order to be checked again when it expires.
4. No answer or a decline: the next rider gets the offer. Nobody free: try again in 2 s. After 10 minutes without a rider the order leaves the queue and shows up in `/api/ops/delays`.

Accepting is one transaction with three conditional updates: the offer must be open and in time, the rider must have a free slot, and the order must have no rider. If any of them changes 0 rows, everything rolls back. Unique indexes also allow only one open and one accepted offer per order.

A worker claims a job by pushing its due time 15 s ahead, so a crash only delays the job. Every 10 s a safety net re-queues any READY order missing from the queue.

### Bonus features

- **Rate limiting:** token buckets in Redis. Each user may send 50 requests/s with bursts of 300, and 30 AI questions/min. Logins are limited to 10/min per email. Over the limit: `429 RATE_LIMITED` with a `Retry-After` header.
- **Batching:** a rider who accepted an order but has not collected it is preferred for a second one from the same place, if it adds at most 1.5 km. The offer then has `batched_with_order_id`.
- **Surge:** each offer shows `surge`, the waiting orders per free rider. From 1.5, dispatch searches 50% farther, allows longer batching detours and retries long-waiting orders more often.

### Live tracking

`GET /api/orders/:id/track` is a Server-Sent Events stream. Send the usual `Authorization` header:

```bash
curl -N -H "Authorization: Bearer <token>" http://localhost:8000/api/orders/<id>/track
```

```
event: location
data: {"order_id": "...", "status": "PICKED_UP", "rider_id": "...", "rider_location": {"lat": 12.97, "lng": 77.59, "updated_at": 1798100000.1, "online": true}, "eta_seconds": 312, "eta_at": "...", ...}
```

Event names: `status` (order changed), `location` (rider moved), `eta` (refresh after 3 quiet seconds). Every event has the full picture. The stream closes after DELIVERED or CANCELLED.

A ping is published on Redis pub/sub, and each server forwards it to the customers connected to it. The ETA is straight-line distance x 1.3 at 20 km/h, plus the steps still to come (cooking, finding a rider, handover).

### AI support

The model gets tools (`get_order_status`, `get_delay_reason`, `list_my_orders`), not data. It must call one before answering, and every tool checks access as the logged-in user. If the model uses no tool, claims a status the tools did not return, or is unavailable, a sentence built from the database is sent instead. `answered_by` says which happened: `ai` or `rules`.

Delay reasons come from rules, not from the model: each step has a normal duration, and the step that overran most is the reason.

### Simulator

With the stack running:

```bash
docker compose exec api python scripts/simulate.py --orders 300 --seconds 120
```

It exits with an error if an order is assigned twice, a rider goes over capacity, an order is not delivered, or a live tracking stream goes wrong.

### Order state machine

```
PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED
   |          |         |
   +----------+---------+--> CANCELLED
```

| Move | Allowed roles | Extra rule |
|---|---|---|
| PLACED → ACCEPTED | restaurant, admin | payment must have succeeded |
| ACCEPTED → READY | restaurant, admin | |
| READY → PICKED_UP | assigned rider, admin | a rider must be assigned |
| PICKED_UP → DELIVERED | assigned rider, admin | |
| PLACED → CANCELLED | customer, restaurant, admin | |
| ACCEPTED → CANCELLED | restaurant, admin | |
| READY → CANCELLED | admin | |

Anything else returns `409 ILLEGAL_TRANSITION`. The order row is locked (`SELECT ... FOR UPDATE`) during a change, so two changes to one order cannot interleave.

## Feature status

| Requirement | Status |
|---|---|
| M1 Auth, roles, validation, error format | Done |
| M2 State machine, idempotent order creation | Done |
| M3 Rider locations (Redis GEO), offline after 60 s | Done |
| M4 Dispatch with 30 s offers, no double assignment | Done |
| M5 Live tracking (SSE) with ETA | Done |
| M6 Signed, idempotent payment webhook | Done |
| M7 AI support, delay reasons for ops | Done |
| G1 Dispatch race tests | Done (`tests/test_dispatch.py`) |
| G2 Simulator script | Done (`scripts/simulate.py`) |
| Bonus: rate limiting | Done (`app/rate_limit.py`) |
| Bonus: batching 2 orders on one route | Done (`app/batching.py`) |
| Bonus: surge-aware assignment | Done (`app/surge.py`) |

## AI usage log

| Date | Tool | What it helped with | What I checked or changed myself |
|---|---|---|---|
| 21 Dec | Claude | Project setup, auth, orders, state machine, webhook and tests | Chose Python and FastAPI. Ran the project with Docker on my Mac. |
| 22 Dec | Claude | Rider location store in Redis, offline detection, tests | Rebuilt and ran it with Docker on my Mac. |
| 23 Dec | Claude | Dispatch queue and worker, offers, race tests, simulator | Ran the simulator against the live server on 24 and 25 Dec (300 orders, 100 riders). |
| 24 Dec | Claude | Live tracking, ETA, AI support, delay reasons, tests | Compared Gemini models with `scripts/check_ai.py`. Deployed on Railway. Found that the 300-order live run crashed, and ran it again after the fix. |
| 25 Dec | Claude | Demo page, rate limiting, batching, surge, ARCHITECTURE.md | Asked for the demo to play on a real map by itself. Found that the bare live link showed NOT_FOUND. Checked the live link in incognito. |
