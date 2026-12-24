from app.config import settings
from app.main import create_admin_if_configured
from tests.conftest import auth


async def test_register_login_me(client):
    response = await client.post(
        "/api/auth/register",
        json={"email": "Asha@Example.com", "password": "secret123", "name": "Asha", "role": "customer"},
    )
    assert response.status_code == 201, response.text

    response = await client.post("/api/auth/login", json={"email": "asha@example.com", "password": "secret123"})
    assert response.status_code == 200
    token = response.json()["access_token"]

    response = await client.get("/api/auth/me", headers=auth(token))
    assert response.status_code == 200
    assert response.json()["role"] == "customer"


async def test_wrong_password_and_duplicate_email(client):
    body = {"email": "a@b.com", "password": "secret123", "name": "A", "role": "rider"}
    assert (await client.post("/api/auth/register", json=body)).status_code == 201

    response = await client.post("/api/auth/register", json=body)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EMAIL_TAKEN"

    response = await client.post("/api/auth/login", json={"email": "a@b.com", "password": "wrongpass"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_CREDENTIALS"


async def test_cannot_self_register_as_admin(client):
    body = {"email": "x@y.com", "password": "secret123", "name": "X", "role": "admin"}
    response = await client.post("/api/auth/register", json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_restaurant_needs_location(client):
    body = {"email": "r@y.com", "password": "secret123", "name": "R", "role": "restaurant"}
    response = await client.post("/api/auth/register", json=body)
    assert response.status_code == 400


async def test_missing_and_bad_token(client):
    response = await client.get("/api/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"

    response = await client.get("/api/auth/me", headers=auth("not-a-real-token"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_TOKEN"


async def test_error_format_on_unknown_route(client):
    response = await client.get("/api/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert "message" in body["error"]


async def test_changing_admin_password_setting_takes_effect(client, monkeypatch):
    monkeypatch.setattr(settings, "admin_email", "boss@example.com")
    monkeypatch.setattr(settings, "admin_password", "first-password")
    await create_admin_if_configured()
    monkeypatch.setattr(settings, "admin_password", "second-password")
    await create_admin_if_configured()

    old = await client.post("/api/auth/login", json={"email": "boss@example.com", "password": "first-password"})
    new = await client.post("/api/auth/login", json={"email": "boss@example.com", "password": "second-password"})
    assert old.status_code == 401
    assert new.status_code == 200
    assert new.json()["user"]["role"] == "admin"
