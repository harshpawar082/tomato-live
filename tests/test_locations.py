from app import locations
from app.redis_client import get_redis
from tests.conftest import NEAR, auth, make_actors


async def test_rider_pings_and_reads_location(client):
    actors = await make_actors(client, riders=1)
    rider = actors["riders"][0]
    url = "/api/riders/" + rider["id"] + "/location"

    response = await client.post(url, json={"lat": 12.98, "lng": 77.60}, headers=auth(rider["token"]))
    assert response.status_code == 200, response.text

    response = await client.get(url, headers=auth(rider["token"]))
    assert response.status_code == 200
    body = response.json()
    assert body["lat"] == 12.98
    assert body["online"] is True


async def test_rider_cannot_ping_for_someone_else(client):
    actors = await make_actors(client, riders=2, customers=1)
    first = actors["riders"][0]
    second = actors["riders"][1]
    url = "/api/riders/" + second["id"] + "/location"

    response = await client.post(url, json={"lat": 12.98, "lng": 77.60}, headers=auth(first["token"]))
    assert response.status_code == 403
    response = await client.post(url, json={"lat": 12.98, "lng": 77.60}, headers=auth(actors["customers"][0]["token"]))
    assert response.status_code == 403


async def test_invalid_coordinates_rejected(client):
    actors = await make_actors(client, riders=1)
    rider = actors["riders"][0]
    url = "/api/riders/" + rider["id"] + "/location"
    response = await client.post(url, json={"lat": 200, "lng": 77.60}, headers=auth(rider["token"]))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_nearest_rider_comes_first(client):
    actors = await make_actors(client, riders=3)
    near_rider = actors["riders"][0]["id"]
    mid_rider = actors["riders"][1]["id"]
    far_rider = actors["riders"][2]["id"]
    await locations.save_location(far_rider, NEAR["lat"] + 0.03, NEAR["lng"])    # about 3.3 km
    await locations.save_location(near_rider, NEAR["lat"] + 0.001, NEAR["lng"])  # about 0.1 km
    await locations.save_location(mid_rider, NEAR["lat"] + 0.01, NEAR["lng"])    # about 1.1 km

    found = await locations.find_nearby_online_riders(NEAR["lat"], NEAR["lng"], radius_km=5)
    order = []
    for item in found:
        order.append(item[0])
    assert order == [near_rider, mid_rider, far_rider]

    found = await locations.find_nearby_online_riders(NEAR["lat"], NEAR["lng"], radius_km=2)
    assert len(found) == 2


async def test_silent_rider_goes_offline(client):
    actors = await make_actors(client, riders=2)
    silent = actors["riders"][0]["id"]
    active = actors["riders"][1]["id"]
    await locations.save_location(silent, NEAR["lat"], NEAR["lng"])
    await locations.save_location(active, NEAR["lat"], NEAR["lng"])

    # Pretend the silent rider's last ping was 61 seconds ago.
    old_time = locations.now_seconds() - 61
    await get_redis().zadd(locations.LAST_SEEN_KEY, {silent: old_time})
    await get_redis().hset(locations.position_key(silent), "ts", old_time)

    # Even before the sweeper runs, searches already skip the silent rider.
    found = await locations.find_nearby_online_riders(NEAR["lat"], NEAR["lng"], radius_km=5)
    ids = []
    for item in found:
        ids.append(item[0])
    assert silent not in ids
    assert active in ids

    removed = await locations.sweep_offline_riders()
    assert removed == 1
    position = await locations.get_location(silent)
    assert position["online"] is False      # last known spot is still kept for tracking


async def test_eval_riders_start_online(client):
    actors = await make_actors(client, riders=5)
    found = await locations.find_nearby_online_riders(NEAR["lat"], NEAR["lng"], radius_km=10)
    assert len(found) == 5
