"""Tests for accounts and saved rooms, using a throwaway in-memory database."""

import pytest
from fastapi.testclient import TestClient

from app import accounts
from app.main import app


@pytest.fixture()
def client():
    accounts.use_database(accounts.Database("sqlite:///:memory:"))
    accounts._failed.clear()
    return TestClient(app)


def sign_up(client, email="sam@example.com", password="correct horse"):
    return client.post("/api/auth/signup", json={"name": "Sam Lee", "email": email, "password": password})


def test_password_hash_round_trip():
    stored = accounts.hash_password("hunter2hunter2")
    assert "hunter2" not in stored
    assert accounts.check_password("hunter2hunter2", stored)
    assert not accounts.check_password("wrong", stored)


def test_sign_up_sign_out_sign_in(client):
    r = sign_up(client)
    assert r.status_code == 200
    assert client.get("/api/auth/me").json()["user"]["email"] == "sam@example.com"

    client.post("/api/auth/signout")
    assert client.get("/api/auth/me").json()["user"] is None

    bad = client.post("/api/auth/signin", json={"email": "sam@example.com", "password": "nope"})
    assert bad.status_code == 401
    good = client.post("/api/auth/signin", json={"email": "SAM@example.com ", "password": "correct horse"})
    assert good.status_code == 200
    assert client.get("/api/auth/me").json()["user"]["name"] == "Sam Lee"


def test_sign_up_checks(client):
    assert sign_up(client, email="not-an-email").status_code == 400
    assert sign_up(client, password="short").status_code == 400
    assert sign_up(client).status_code == 200
    assert sign_up(client).status_code == 409   # same email twice


def test_too_many_wrong_passwords(client):
    sign_up(client)
    client.post("/api/auth/signout")
    for _ in range(accounts.MAX_FAILS):
        client.post("/api/auth/signin", json={"email": "sam@example.com", "password": "nope"})
    r = client.post("/api/auth/signin", json={"email": "sam@example.com", "password": "correct horse"})
    assert r.status_code == 429


def test_rooms_need_sign_in(client):
    assert client.get("/api/rooms").status_code == 401


def test_save_open_update_delete_room(client):
    sign_up(client)
    data = {"result": {"room_score": 40, "items": [{"id": 1, "secured": False}]}, "address": "Redmond, WA"}
    room = client.post("/api/rooms", json={"name": "Bedroom", "data": data, "score": 40}).json()
    assert room["name"] == "Bedroom" and room["secured"] == 0

    data["result"]["items"][0]["secured"] = True
    client.put(f"/api/rooms/{room['id']}", json={"name": "Bedroom", "data": data, "score": 90})
    rooms = client.get("/api/rooms").json()["rooms"]
    assert len(rooms) == 1 and rooms[0]["score"] == 90 and rooms[0]["secured"] == 1

    opened = client.get(f"/api/rooms/{room['id']}").json()
    assert opened["data"]["address"] == "Redmond, WA"

    client.patch(f"/api/rooms/{room['id']}", json={"name": "Kid's room"})
    assert client.get("/api/rooms").json()["rooms"][0]["name"] == "Kid's room"

    client.delete(f"/api/rooms/{room['id']}")
    assert client.get("/api/rooms").json()["rooms"] == []


def test_cannot_see_someone_elses_room(client):
    sign_up(client, email="a@example.com")
    room = client.post("/api/rooms", json={"name": "A's room", "data": {}}).json()
    client.post("/api/auth/signout")
    sign_up(client, email="b@example.com")
    assert client.get(f"/api/rooms/{room['id']}").status_code == 404
    assert client.delete(f"/api/rooms/{room['id']}").status_code == 404
    assert client.get("/api/rooms").json()["rooms"] == []


def test_change_password_and_delete_account(client):
    sign_up(client)
    r = client.patch("/api/auth/me", json={"current_password": "wrong", "new_password": "new password"})
    assert r.status_code == 401
    r = client.patch("/api/auth/me", json={"current_password": "correct horse", "new_password": "new password"})
    assert r.status_code == 200

    assert client.request("DELETE", "/api/auth/me", json={"password": "correct horse"}).status_code == 401
    assert client.request("DELETE", "/api/auth/me", json={"password": "new password"}).status_code == 200
    r = client.post("/api/auth/signin", json={"email": "sam@example.com", "password": "new password"})
    assert r.status_code == 401


def test_pages_serve_the_app(client):
    for path in ["/", "/scan", "/rooms", "/account", "/signin", "/signup", "/how-it-works"]:
        assert "QuakeReady" in client.get(path).text
