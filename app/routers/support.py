"""AI support for users, and the delay overview for the operations team."""

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, Field

from app import delays, support, surge
from app.config import settings
from app.db import get_pool
from app.locations import find_nearby_online_riders
from app.rate_limit import check_rate_limit
from app.security import CurrentUser, get_current_user, require_roles

router = APIRouter(prefix="/api", tags=["support"])


class AskRequest(BaseModel):
    # "message" is accepted as another name for "question".
    question: str = Field(min_length=1, max_length=500, validation_alias=AliasChoices("question", "message"))
    order_id: str | None = None


@router.post("/support/ask")
async def ask_support(body: AskRequest, user: CurrentUser = Depends(get_current_user)):
    """Answers from real order data. Without order_id, the user's own recent orders are used."""
    await check_rate_limit("support", user.id)
    return await support.ask(body.question, body.order_id, user)


@router.get("/ops/delays", dependencies=[Depends(require_roles("admin"))])
async def ops_delays():
    """Active orders that are running over, with the reason, plus a count per reason."""
    orders = await delays.delayed_orders()
    counts = {}
    for facts in orders:
        reason = facts["delay_reason"]
        counts[reason] = counts.get(reason, 0) + 1
    return {"total": len(orders), "by_reason": counts, "orders": orders}


@router.get("/ops/surge", dependencies=[Depends(require_roles("admin"))])
async def ops_surge(lat: float = Query(ge=-90, le=90), lng: float = Query(ge=-180, le=180)):
    """Waiting orders per free rider around a point. From 1.5 dispatch switches to surge rules."""
    nearby = await find_nearby_online_riders(lat, lng, settings.dispatch_radius_km, 500)
    rider_ids = []
    for item in nearby:
        rider_ids.append(item[0])
    async with get_pool().acquire() as conn:
        waiting = await surge.count_waiting_orders(conn, lat, lng)
        free = await conn.fetchval(
            "SELECT count(*) FROM riders WHERE id = ANY($1::uuid[]) AND active_load < capacity", rider_ids
        )
    level = surge.surge_level(waiting, free)
    return {"waiting_orders": waiting, "free_riders": free, "level": level, "surge": surge.is_surge(level)}
