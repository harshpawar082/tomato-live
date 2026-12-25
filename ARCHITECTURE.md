# Architecture

Tomato Live is one deployable (FastAPI) with clear modules, plus Postgres and Redis. The brief allows this, and for one city it is simpler to run and debug than several services. The modules talk through the database, a queue and events, so any of them could be split out later.

## Diagram

```mermaid
flowchart LR
    Customer -->|orders, support| API
    Restaurant -->|accept, ready| API
    Provider[Payment provider] -->|signed webhook| API
    Rider -->|accept offer| API
    Rider -->|ping every 5 s| Location[Location ingestion]

    subgraph App[One FastAPI process]
        API[Order API]
        Location
        Worker[Dispatch worker]
        Gateway[SSE gateway]
        Support[AI support]
    end

    API -->|orders, offers| PG[(Postgres)]
    API -->|READY order id| Queue[(Redis queue)]
    Queue --> Worker
    Worker -->|create offer| PG
    Worker -->|nearest riders| Geo[(Redis GEO)]
    Location --> Geo
    Location -->|publish| PubSub[(Redis pub/sub)]
    API -->|publish| PubSub
    PubSub --> Gateway -->|live location, status, ETA| Customer
    API --> Support -->|tool calls| PG
    Support --> LLM[Gemini API]
```

**The rule behind it:** Postgres holds the truth (orders, offers, payments). Redis holds what is fast and replaceable (positions, queue, events, rate limits). If Redis loses its data, riders reappear with their next ping and a safety net refills the queue from Postgres.

## Data model

```mermaid
erDiagram
    users ||--o| restaurants : "is a"
    users ||--o| riders : "is a"
    users ||--o{ orders : places
    restaurants ||--o{ orders : prepares
    riders ||--o{ orders : delivers
    orders ||--o{ offers : "is offered in"
    riders ||--o{ offers : receives
    orders ||--o{ order_events : "has history"
    orders ||--o{ payment_events : "is paid by"
    orders {
        uuid id
        text status
        numeric total
        text payment_status
        uuid rider_id
        text idempotency_key
        timestamptz promised_at
    }
    riders {
        uuid id
        int capacity
        int active_load
    }
    offers {
        uuid id
        text status
        timestamptz expires_at
        uuid batched_with
        float surge
    }
```

Rules that Postgres itself enforces, even if the code has a bug:

| Constraint | Prevents |
|---|---|
| `UNIQUE (customer_id, idempotency_key)` on orders | duplicate orders |
| unique index on offers where status is `PENDING` | an order offered to two riders at once |
| unique index on offers where status is `ACCEPTED` | an order accepted twice |
| `CHECK (active_load <= capacity)` on riders | a rider carrying too much |
| primary key on `payment_events.id` | a payment processed twice |

| Redis key | Type | Holds |
|---|---|---|
| `riders:geo` | GEO set | current positions, for nearest-rider search |
| `riders:lastseen` | sorted set | time of each rider's last ping |
| `rider:<id>:pos` | hash | last known position, kept for a day |
| `dispatch:queue` | sorted set | order id, scored by when to look at it next |
| `live:rider:<id>`, `live:order:<id>` | pub/sub | events for the tracking streams |
| `limit:<name>:<who>` | hash | rate limit token bucket |

## How the hard parts work

### No double assignment

Accepting an offer is one transaction:

1. Lock the order row (`SELECT ... FOR UPDATE`). This works like a mutex per order.
2. Set the offer to ACCEPTED, only if it is still PENDING and not expired.
3. Add one to the rider's load, only if it is below capacity.
4. Set the order's rider, only if it has none.

If any update changes 0 rows, everything is rolled back. The worker takes the same order lock before it expires or creates an offer. Locks are always taken in the order "order row, then one rider row", so there are no deadlocks.

### Accepting after 30 seconds

Step 2 compares `expires_at` with the database clock at that moment. A late accept gets `409 OFFER_EXPIRED`, even if the worker has not marked the offer as expired yet. The next rider then gets the order.

### Dispatch queue

The queue is a sorted set scored by time, so "now", "when the offer runs out" and "retry in 2 s" are all just scores. A worker claims a job by moving its score 15 s ahead. If the worker crashes, the job becomes due again by itself. Processing an order twice is harmless, because the worker always checks the order's current state first.

### Location writes

A ping is one Redis round trip and never touches Postgres. 1,000 riders at one ping per 5 s are 200 writes per second, which is little for Redis. Beyond one Redis server, the GEO set can be split by city, because a search never crosses cities.

### Live tracking

Each server keeps one Redis subscription and passes events on to its own customers, so many watching customers do not mean many Redis connections. Every event has the full state, and a quiet stream refreshes from the database every 3 s, so a lost event repairs itself.

### AI support

The model can only read orders through tools, and each tool checks access as the logged-in user. An answer that used no tool, or that claims a different status than the tools returned, is replaced by a sentence built from the database. The same happens when the AI service is slow or down. Delay reasons come from fixed rules, not from the model, so ops can rely on them.

### Batching, surge and rate limits

- **Batching:** a rider who has accepted an order but not collected it is preferred for a second one if it comes from the same place and adds at most 1.5 km. The ETA of the second customer includes the first stop.
- **Surge:** level = waiting orders per free rider. From 1.5, dispatch searches 50% farther when nobody nearby is free, allows a 3 km detour for batching, and retries long-waiting orders more often.
- **Rate limits:** token buckets in Redis, updated by an atomic Lua script. Per user for all requests and for AI questions, per email address for logins. If Redis fails, requests are allowed.

## Trade-offs

| Choice | Why | What it costs |
|---|---|---|
| One process instead of services | simple to deploy, test and explain | parts cannot scale separately yet |
| Redis sorted set as queue, not RabbitMQ or Kafka | delays and timeouts come for free, no extra system | no built-in monitoring or replay |
| Row locks in Postgres, not a Redis lock | the lock and the data commit together, so a lock can never expire halfway | one order's updates run one after another, which is fine |
| SSE, not WebSocket | data flows one way and it is plain HTTP | the client cannot send on the same connection |
| Offer to one rider at a time, not to many | fair, and nobody accepts in vain | up to 30 s lost if a rider ignores it |
| Prefer riders heard from in the last 12 s | avoids phones that are gone, long before the 60 s offline rule | a closer but quiet rider may be passed over |
| Straight line x 1.3 at 20 km/h for the ETA | instant, free and explainable | no traffic or real roads |
| Give up on an order after 10 minutes without a rider | old orders never block riders | ops must decide what to do with it |

## Tested

- Race tests in `tests/test_dispatch.py`: 20 workers on one order, 12 orders for one rider, and accepts at the exact moment of expiry.
- `scripts/simulate.py` with 100 riders and 300 orders in 2 minutes against the live deployment: 300 delivered, 0 double assignments, typical time from READY to offer 0.12 s.

## What I would do next

1. Run the worker as its own process, so API traffic and dispatch scale separately.
2. Use real road distances for the ETA.
3. Learn normal cooking times per restaurant instead of using 15 minutes for all.
4. Add metrics and alerts: queue length, time to assign, surge level.
