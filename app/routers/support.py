"""AI support for users, and the delay overview for the operations team."""

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field

from app import delays, support
from app.security import CurrentUser, get_current_user, require_roles

router = APIRouter(prefix="/api", tags=["support"])


class AskRequest(BaseModel):
    # "message" is accepted as another name for "question".
    question: str = Field(min_length=1, max_length=500, validation_alias=AliasChoices("question", "message"))
    order_id: str | None = None


@router.post("/support/ask")
async def ask_support(body: AskRequest, user: CurrentUser = Depends(get_current_user)):
    """Answers from real order data. Without order_id, the user's own recent orders are used."""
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
