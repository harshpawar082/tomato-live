# Tomato Live: order dispatch and live tracking backend

Backend for a food delivery platform. Customers place orders, restaurants accept and prepare them, the nearest free rider is offered each ready order, and customers track the rider live.

**Stack:** Python 3.13, FastAPI, Postgres 16, Redis 7, Docker.
API docs (OpenAPI): `/docs`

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
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Admin account created at startup. |

## Test logins

- **Admin:** the `ADMIN_EMAIL` / `ADMIN_PASSWORD` set on the deployment.
- **Any other role:** `POST /api/auth/register` with role `customer`, `restaurant` (needs `lat`, `lng`) or `rider`, or call `POST /api/eval/actors` to get ready-made tokens.

## API (so far)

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
| POST | `/api/riders/:id/location` | that rider, admin | body `{"lat": .., "lng": ..}`, sent every ~5 s |
| GET | `/api/riders/:id/location` | that rider, admin | last position and `online` flag |
| GET | `/api/riders/nearby?lat=&lng=&radius_km=` | admin | online riders, nearest first |
| POST | `/api/eval/actors` | test hook | only when `EVAL_HOOKS_ENABLED=true` |

Create order body:

```json
{
  "restaurant_id": "<uuid>",
  "items": [{"name": "Masala Dosa", "quantity": 2, "price": 120}],
  "delivery": {"lat": 12.97, "lng": 77.59}
}
```

`items` can be replaced by `"total": 240`. If `delivery` is missing, the customer's saved home location is used.

### Rider locations

Pings never touch Postgres. Each ping is one Redis round trip (a pipeline of `GEOADD` + `ZADD` + `HSET`):

- `riders:geo`: GEO set of positions; `GEOSEARCH` finds the nearest riders.
- `riders:lastseen`: sorted set of rider id → last ping time. A rider silent for 60 s is offline.
- `rider:<id>:pos`: last known position, kept for a day for tracking.

Searches skip riders whose last ping is older than 60 s. A background job also removes them from the GEO set every 5 s, so searches stay small.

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
| M4 Dispatch with 30 s offers, no double assignment | Planned |
| M5 Live tracking (SSE) with ETA | Planned |
| M6 Signed, idempotent payment webhook | Done |
| M7 AI support | Planned |
| G1 Dispatch race tests | Planned |
| G2 Simulator script | Planned |
| Bonus: rate limiting, batching, surge | Planned |

## AI usage log

| Date | Tool | What it helped with | What I checked or changed myself |
|---|---|---|---|
| 21 Dec | Claude | Project setup, auth, orders, state machine, webhook and tests | |
| 22 Dec | Claude | Rider location store in Redis, offline detection, tests | |
