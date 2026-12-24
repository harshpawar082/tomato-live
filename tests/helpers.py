"""Small helpers shared by the dispatch, tracking and support tests."""

import asyncio
import time

from tests.conftest import NEAR, auth, pay, place_order


async def set_status(client, order, actor, status):
    return await client.post(
        "/api/orders/" + order["id"] + "/status", json={"status": status}, headers=auth(actor["token"])
    )


async def make_ready_order(client, actors):
    restaurant = actors["restaurants"][0]
    order = (await place_order(client, actors["customers"][0], restaurant)).json()
    await pay(client, order)
    await set_status(client, order, restaurant, "ACCEPTED")
    response = await set_status(client, order, restaurant, "READY")
    assert response.status_code == 200, response.text
    return order


async def ping(client, rider, lat_offset):
    response = await client.post(
        "/api/riders/" + rider["id"] + "/location",
        json={"lat": NEAR["lat"] + lat_offset, "lng": NEAR["lng"]},
        headers=auth(rider["token"]),
    )
    assert response.status_code == 200


async def get_offers(client, rider):
    response = await client.get("/api/riders/" + rider["id"] + "/offers", headers=auth(rider["token"]))
    assert response.status_code == 200
    return response.json()["offers"]


async def wait_for_offer(client, rider, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        offers = await get_offers(client, rider)
        if len(offers) > 0:
            return offers[0]
        await asyncio.sleep(0.05)
    raise AssertionError("No offer arrived in time")


async def accept(client, rider, offer):
    url = "/api/riders/" + rider["id"] + "/offers/" + offer["offer_id"] + "/accept"
    return await client.post(url, headers=auth(rider["token"]))
