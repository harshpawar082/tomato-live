from app.config import settings
from tests.conftest import auth, make_actors, place_order


async def test_demo_page_loads(client):
    response = await client.get("/demo")
    assert response.status_code == 200
    assert "Live map of the delivery" in response.text
    for path in ("/static/leaflet/leaflet.js", "/static/leaflet/leaflet.css", "/static/demo-scenes.js"):
        assert (await client.get(path)).status_code == 200


async def test_mock_payment_uses_the_real_webhook(client):
    actors = await make_actors(client, restaurants=1, customers=2)
    owner = actors["customers"][0]
    other = actors["customers"][1]
    order = (await place_order(client, owner, actors["restaurants"][0])).json()
    body = {"order_id": order["id"]}

    assert (await client.post("/api/eval/pay", json=body)).status_code == 401
    assert (await client.post("/api/eval/pay", json=body, headers=auth(other["token"]))).status_code == 403
    assert (await client.post("/api/eval/pay", json=body, headers=auth(owner["token"]))).status_code == 200
    updated = (await client.get("/api/orders/" + order["id"], headers=auth(owner["token"]))).json()
    assert updated["payment_status"] == "PAID"


async def test_mock_payment_is_off_without_the_flag(client, monkeypatch):
    actors = await make_actors(client, restaurants=1, customers=1)
    owner = actors["customers"][0]
    order = (await place_order(client, owner, actors["restaurants"][0])).json()
    monkeypatch.setattr(settings, "eval_hooks_enabled", False)
    response = await client.post("/api/eval/pay", json={"order_id": order["id"]}, headers=auth(owner["token"]))
    assert response.status_code == 404


async def test_bare_address_opens_the_demo(client):
    response = await client.get("/")
    assert response.status_code == 307
    assert response.headers["location"] == "/demo"
