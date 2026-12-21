-- Runs at every startup. "IF NOT EXISTS" makes it safe to run again.

CREATE TABLE IF NOT EXISTS users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('customer', 'restaurant', 'rider', 'admin')),
    name          TEXT NOT NULL,
    -- Customer's default delivery point, used when an order gives no address.
    home_lat      DOUBLE PRECISION,
    home_lng      DOUBLE PRECISION,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One restaurant per restaurant user, so the restaurant id is the same as its user id.
CREATE TABLE IF NOT EXISTS restaurants (
    id         UUID PRIMARY KEY REFERENCES users(id),
    name       TEXT NOT NULL,
    lat        DOUBLE PRECISION NOT NULL,
    lng        DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Rider id is the same as the rider's user id.
-- The CHECK constraint is a last line of defence: even buggy code can never
-- push a rider above capacity, because Postgres refuses the write.
CREATE TABLE IF NOT EXISTS riders (
    id          UUID PRIMARY KEY REFERENCES users(id),
    capacity    INT NOT NULL DEFAULT 2 CHECK (capacity > 0),
    active_load INT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (active_load >= 0 AND active_load <= capacity)
);

CREATE TABLE IF NOT EXISTS orders (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id      UUID NOT NULL REFERENCES users(id),
    restaurant_id    UUID NOT NULL REFERENCES restaurants(id),
    status           TEXT NOT NULL DEFAULT 'PLACED'
                     CHECK (status IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED')),
    items            JSONB NOT NULL DEFAULT '[]',
    total            NUMERIC(12, 2) NOT NULL CHECK (total > 0),
    delivery_lat     DOUBLE PRECISION NOT NULL,
    delivery_lng     DOUBLE PRECISION NOT NULL,
    payment_status   TEXT NOT NULL DEFAULT 'PENDING' CHECK (payment_status IN ('PENDING', 'PAID', 'FAILED')),
    rider_id         UUID REFERENCES riders(id),
    idempotency_key  TEXT NOT NULL,
    request_hash     TEXT NOT NULL,
    cancel_reason    TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at          TIMESTAMPTZ,
    accepted_at      TIMESTAMPTZ,
    ready_at         TIMESTAMPTZ,
    assigned_at      TIMESTAMPTZ,
    picked_up_at     TIMESTAMPTZ,
    delivered_at     TIMESTAMPTZ,
    cancelled_at     TIMESTAMPTZ,
    -- Idempotent creation: the same customer can never create two orders with one key.
    UNIQUE (customer_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS orders_rider_idx ON orders (rider_id);
CREATE INDEX IF NOT EXISTS orders_restaurant_idx ON orders (restaurant_id);

-- Audit trail of every status change (also used later to explain delays).
CREATE TABLE IF NOT EXISTS order_events (
    id          BIGSERIAL PRIMARY KEY,
    order_id    UUID NOT NULL REFERENCES orders(id),
    from_status TEXT,
    to_status   TEXT NOT NULL,
    actor_id    UUID,
    actor_role  TEXT,
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS order_events_order_idx ON order_events (order_id);

-- Every webhook event we have processed. The primary key on the provider's
-- event id is what makes webhook processing idempotent.
CREATE TABLE IF NOT EXISTS payment_events (
    id          TEXT PRIMARY KEY,
    order_id    UUID NOT NULL REFERENCES orders(id),
    type        TEXT NOT NULL,
    amount      NUMERIC(12, 2),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
