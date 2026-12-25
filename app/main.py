"""Tomato Live backend: entry point. Start with: uvicorn app.main:app"""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app import db, dispatch, events, locations, redis_client
from app.config import settings
from app.errors import install_error_handlers
from app.routers import auth, eval_hooks, orders, payments, riders, support, tracking
from app.security import hash_password

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("tomato")


async def create_admin_if_configured():
    """Create the admin, or update its password if ADMIN_PASSWORD was changed."""
    if settings.admin_email == "" or settings.admin_password == "":
        return
    pool = db.get_pool()
    await pool.execute(
        """
        INSERT INTO users (email, password_hash, role, name)
        VALUES ($1, $2, 'admin', 'Admin')
        ON CONFLICT (email) DO UPDATE SET password_hash = EXCLUDED.password_hash
        WHERE users.role = 'admin'
        """,
        settings.admin_email.strip().lower(),
        hash_password(settings.admin_password),
    )


DEMO_PASSWORD = "tomato-demo"
DEMO_USERS = (
    ("customer@demo.tomato", "customer", "Demo customer"),
    ("restaurant@demo.tomato", "restaurant", "Demo restaurant"),
    ("rider@demo.tomato", "rider", "Demo rider"),
)


async def create_demo_users():
    """Test logins listed in the README. Only on deployments with the eval hooks switched on."""
    pool = db.get_pool()
    async with pool.acquire() as conn:
        for email, role, name in DEMO_USERS:
            async with conn.transaction():
                user_id = await conn.fetchval(
                    """
                    INSERT INTO users (email, password_hash, role, name, home_lat, home_lng)
                    VALUES ($1, $2, $3, $4, 26.2183, 78.1828)
                    ON CONFLICT (email) DO NOTHING RETURNING id
                    """,
                    email, hash_password(DEMO_PASSWORD), role, name,
                )
                if user_id is None:
                    continue                 # created by an earlier start
                if role == "restaurant":
                    await conn.execute(
                        "INSERT INTO restaurants (id, name, lat, lng) VALUES ($1, $2, 26.2183, 78.1828)", user_id, name
                    )
                if role == "rider":
                    await conn.execute("INSERT INTO riders (id) VALUES ($1)", user_id)


def start_background_jobs():
    return [
        asyncio.create_task(locations.run_offline_sweeper()),   # riders silent for 60 s go offline
        asyncio.create_task(dispatch.run_worker()),             # offers READY orders to riders
        asyncio.create_task(dispatch.run_safety_net()),         # re-queues forgotten orders
        asyncio.create_task(events.hub.run()),                  # feeds the live tracking streams
    ]


async def stop_background_jobs(jobs):
    for job in jobs:
        job.cancel()
    # return_exceptions=True: a cancelled job "fails" with CancelledError, which is expected here.
    await asyncio.gather(*jobs, return_exceptions=True)


@asynccontextmanager
async def lifespan(app):
    # Runs once when the server starts...
    await db.connect_db()
    await redis_client.connect_redis()
    await create_admin_if_configured()
    if settings.eval_hooks_enabled:
        await create_demo_users()
    if settings.jwt_secret.startswith("dev-only") or len(settings.jwt_secret) < 32:
        logger.warning("JWT_SECRET is weak. Before deploying, set one made with: openssl rand -hex 32")
    jobs = []
    if settings.background_jobs_enabled:
        jobs = start_background_jobs()
    logger.info("Tomato Live started (eval hooks enabled: %s)", settings.eval_hooks_enabled)
    yield
    # ...and once when it stops.
    await stop_background_jobs(jobs)
    await redis_client.close_redis()
    await db.close_db()


app = FastAPI(
    title="Tomato Live API",
    description="Order dispatch and live tracking backend.",
    version="1.0.0",
    docs_url="/docs",
    lifespan=lifespan,
)

install_error_handlers(app)

app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(riders.router)
app.include_router(tracking.router)
app.include_router(support.router)
app.include_router(eval_hooks.router)


STATIC_FOLDER = Path(__file__).parent / "static"
# Serves the demo page's scripts and styles.
app.mount("/static", StaticFiles(directory=STATIC_FOLDER), name="static")


@app.get("/", include_in_schema=False)
async def home():
    """The bare address opens the demo, which links to the API docs."""
    return RedirectResponse("/demo")


@app.get("/demo", include_in_schema=False)
async def demo():
    """A page that plays one real delivery through this API, step by step."""
    return FileResponse(STATIC_FOLDER / "demo.html", media_type="text/html")


@app.get("/health", tags=["health"])
async def health():
    pool = db.get_pool()
    await pool.fetchval("SELECT 1")
    await redis_client.get_redis().ping()
    return {"status": "ok"}
