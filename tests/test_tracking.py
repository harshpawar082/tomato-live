import asyncio
import json

from app import events
from tests.conftest import auth, make_actors, place_order
from tests.helpers import accept, make_ready_order, ping, set_status, wait_for_offer


def parse_events(text):
    """SSE text -> list of (event name, data)."""
    result = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        name = lines[0].replace("event: ", "")
        result.append((name, json.loads(lines[1].replace("data: ", ""))))
    return result


async def test_stream_shows_status_location_and_shrinking_eta(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=1)
    rider = actors["riders"][0]
    customer = actors["customers"][0]
    order = await make_ready_order(client, actors)
    offer = await wait_for_offer(client, rider)

    # The test client returns the stream as one text when it closes, after DELIVERED.
    url = "/api/orders/" + order["id"] + "/track"
    stream = asyncio.create_task(client.get(url, headers=auth(customer["token"])))
    await asyncio.sleep(0.3)
    await accept(client, rider, offer)
    await asyncio.sleep(0.2)
    await set_status(client, order, rider, "PICKED_UP")
    await asyncio.sleep(0.2)

    # Ride towards the customer in three steps.
    home = (await client.get("/api/orders/" + order["id"], headers=auth(customer["token"]))).json()["delivery"]
    for distance in (0.03, 0.02, 0.01):
        await client.post(
            "/api/riders/" + rider["id"] + "/location",
            json={"lat": home["lat"] + distance, "lng": home["lng"]},
            headers=auth(rider["token"]),
        )
        await asyncio.sleep(0.1)
    await set_status(client, order, rider, "DELIVERED")

    response = await asyncio.wait_for(stream, timeout=5)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    received = parse_events(response.text)

    assert received[0][1]["status"] == "READY"
    assert received[-1][1]["status"] == "DELIVERED"
    assert received[-1][1]["eta_seconds"] == 0

    etas = []
    for name, data in received:
        if name == "location":
            assert data["rider_id"] == rider["id"]
            assert data["rider_location"]["lat"] is not None
            etas.append(data["eta_seconds"])
    assert len(etas) == 3
    assert etas[0] > etas[1] > etas[2] > 0
    # The stream cleaned up after itself.
    assert events.hub.listeners == {}


async def test_only_the_people_involved_can_track(client):
    actors = await make_actors(client, riders=1, restaurants=1, customers=2)
    order = (await place_order(client, actors["customers"][0], actors["restaurants"][0])).json()
    url = "/api/orders/" + order["id"] + "/track"
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers=auth(actors["customers"][1]["token"]))).status_code == 403


async def test_customer_does_not_see_other_riders(client):
    actors = await make_actors(client, riders=2, restaurants=1, customers=1)
    order = (await place_order(client, actors["customers"][0], actors["restaurants"][0])).json()
    url = "/api/orders/" + order["id"] + "/track"
    stream = asyncio.create_task(client.get(url, headers=auth(actors["customers"][0]["token"])))
    await asyncio.sleep(0.2)
    await ping(client, actors["riders"][1], 0.01)
    await set_status(client, order, actors["customers"][0], "CANCELLED")
    received = parse_events((await asyncio.wait_for(stream, timeout=5)).text)
    for name, data in received:
        assert name == "status"
        assert data["rider_location"] is None
    assert received[-1][1]["eta_seconds"] is None
