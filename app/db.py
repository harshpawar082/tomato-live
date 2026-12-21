"""Postgres connection pool. We write plain SQL so every query is visible and explainable."""

import asyncio
import json
from pathlib import Path

import asyncpg

from app.config import settings

# Filled in by connect_db() when the app starts.
pool = None

SCHEMA_LOCK_ID = 424242


async def setup_connection(conn):
    # Let asyncpg turn JSONB columns into Python dicts/lists and back.
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect_db():
    global pool

    # In Docker, Postgres can take a few seconds to start, so we retry.
    attempt = 0
    while True:
        try:
            pool = await asyncpg.create_pool(
                settings.database_url,
                min_size=2,
                max_size=20,
                init=setup_connection,
            )
            break
        except (OSError, asyncpg.PostgresError):
            attempt = attempt + 1
            if attempt >= 30:
                raise
            await asyncio.sleep(1)

    schema_sql = (Path(__file__).parent / "schema.sql").read_text()
    async with pool.acquire() as conn:
        # Advisory lock: if two app instances start together, only one runs the schema at a time.
        await conn.execute("SELECT pg_advisory_lock($1)", SCHEMA_LOCK_ID)
        try:
            await conn.execute(schema_sql)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", SCHEMA_LOCK_ID)


async def close_db():
    global pool
    if pool is not None:
        await pool.close()
        pool = None


def get_pool():
    return pool
