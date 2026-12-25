"""Rider location pings, and the offers a rider can accept or decline."""

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app import dispatch, events, locations
from app.db import get_pool
from app.errors import ApiError
from app.orders_common import order_to_json
from app.security import CurrentUser, get_current_user, parse_uuid, require_roles

router = APIRouter(prefix="/api/riders", tags=["riders"])


class LocationPing(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


def check_is_this_rider_or_admin(user, rider_id):
    if user.role == "admin":
        return
    if user.role == "rider" and user.id == str(rider_id):
        return
    raise ApiError(403, "FORBIDDEN", "You can only act for your own rider account")


@router.post("/{rider_id}/location")
async def post_location(rider_id: str, body: LocationPing, user: CurrentUser = Depends(get_current_user)):
    rider_uuid = parse_uuid(rider_id, "Rider")
    check_is_this_rider_or_admin(user, rider_uuid)

    # A rider's own token proves the rider exists, so the hot path never touches Postgres.
    # Only an admin pinging for someone else needs the database check.
    if user.role == "admin":
        exists = await get_pool().fetchval("SELECT 1 FROM riders WHERE id = $1", rider_uuid)
        if exists is None:
            raise ApiError(404, "NOT_FOUND", "Rider not found")

    ts = await locations.save_location(rider_uuid, body.lat, body.lng)
    return {"rider_id": str(rider_uuid), "lat": body.lat, "lng": body.lng, "updated_at": ts, "online": True}


@router.get("/{rider_id}/location")
async def get_location(rider_id: str, user: CurrentUser = Depends(get_current_user)):
    rider_uuid = parse_uuid(rider_id, "Rider")
    check_is_this_rider_or_admin(user, rider_uuid)
    position = await locations.get_location(rider_uuid)
    if position is None:
        raise ApiError(404, "NOT_FOUND", "No location received from this rider yet")
    position["rider_id"] = str(rider_uuid)
    return position


@router.get("/nearby", dependencies=[Depends(require_roles("admin"))])
async def nearby_riders(
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
    radius_km: float = Query(default=5, gt=0, le=50),
):
    """Admin/debug view: online riders near a point, nearest first."""
    found = await locations.find_nearby_online_riders(lat, lng, radius_km)
    riders = []
    for item in found:
        riders.append({"rider_id": item[0], "distance_km": round(item[1], 3)})
    return {"riders": riders}


@router.get("/{rider_id}/offers")
async def list_offers(rider_id: str, user: CurrentUser = Depends(get_current_user)):
    """Offers this rider can still accept."""
    rider_uuid = parse_uuid(rider_id, "Rider")
    check_is_this_rider_or_admin(user, rider_uuid)
    rows = await dispatch.list_open_offers(rider_uuid)
    offers = []
    for row in rows:
        batched_with = None
        if row["batched_with"] is not None:
            batched_with = str(row["batched_with"])
        offers.append({
            "offer_id": str(row["id"]),
            "order_id": str(row["order_id"]),
            "distance_km": round(row["distance_km"], 3),
            "batched_with_order_id": batched_with,
            "surge": row["surge"],
            "offered_at": row["created_at"].isoformat(),
            "expires_at": row["expires_at"].isoformat(),
        })
    return {"offers": offers}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(rider_id: str, offer_id: str, user: CurrentUser = Depends(get_current_user)):
    rider_uuid = parse_uuid(rider_id, "Rider")
    check_is_this_rider_or_admin(user, rider_uuid)
    offer_uuid = parse_uuid(offer_id, "Offer")
    order = await dispatch.accept_offer(rider_uuid, offer_uuid)
    await events.publish_order_changed(order["id"])
    return {
        "offer_id": str(offer_uuid),
        "order_id": str(order["id"]),
        "rider_id": str(rider_uuid),
        "accepted": True,
        "order": order_to_json(order),
    }


@router.post("/{rider_id}/offers/{offer_id}/decline")
async def decline_offer(rider_id: str, offer_id: str, user: CurrentUser = Depends(get_current_user)):
    rider_uuid = parse_uuid(rider_id, "Rider")
    check_is_this_rider_or_admin(user, rider_uuid)
    offer_uuid = parse_uuid(offer_id, "Offer")
    order_id = await dispatch.decline_offer(rider_uuid, offer_uuid)
    return {"offer_id": str(offer_uuid), "order_id": str(order_id), "declined": True}
