"""Test auth: register / login / me / patch me."""
from __future__ import annotations


def test_register_returns_token_and_me_works(client):
    r = client.post(
        "/api/auth/register",
        json={"email": "a@example.com", "password": "password123", "display_name": "A"},
    )
    assert r.status_code == 201
    token = r.json()["access_token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "a@example.com"
    assert me.json()["display_name"] == "A"


def test_register_duplicate_email_conflict(client):
    body = {"email": "dup@example.com", "password": "password123"}
    assert client.post("/api/auth/register", json=body).status_code == 201
    assert client.post("/api/auth/register", json=body).status_code == 409


def test_login_ok_and_wrong_password(client):
    client.post("/api/auth/register", json={"email": "l@example.com", "password": "password123"})
    assert client.post(
        "/api/auth/login", json={"email": "l@example.com", "password": "password123"}
    ).status_code == 200
    assert client.post(
        "/api/auth/login", json={"email": "l@example.com", "password": "wrongpass"}
    ).status_code == 401


def test_me_requires_token(client):
    assert client.get("/api/auth/me").status_code in (401, 403)


def test_patch_me_updates_display_name(client, auth_headers):
    r = client.patch("/api/auth/me", json={"display_name": "Tên Mới"}, headers=auth_headers)
    assert r.status_code == 200
    assert r.json()["display_name"] == "Tên Mới"


# ---- JWT hoàn chỉnh: access + refresh + logout + change-password ----

def _register(client, email):
    return client.post(
        "/api/auth/register", json={"email": email, "password": "password123"}
    ).json()


def test_register_returns_token_pair(client):
    data = _register(client, "pair@example.com")
    assert "access_token" in data and "refresh_token" in data


def test_refresh_returns_new_pair(client):
    data = _register(client, "refresh@example.com")
    r = client.post("/api/auth/refresh", json={"refresh_token": data["refresh_token"]})
    assert r.status_code == 200
    assert "access_token" in r.json() and "refresh_token" in r.json()


def test_access_token_rejected_at_refresh(client):
    data = _register(client, "wrongtype@example.com")
    # đưa access token vào endpoint refresh → sai loại → 401
    r = client.post("/api/auth/refresh", json={"refresh_token": data["access_token"]})
    assert r.status_code == 401


def test_logout_revokes_refresh(client):
    data = _register(client, "logout@example.com")
    headers = {"Authorization": f"Bearer {data['access_token']}"}
    assert client.post("/api/auth/logout", headers=headers).status_code == 204
    # refresh cũ vô hiệu sau logout
    r = client.post("/api/auth/refresh", json={"refresh_token": data["refresh_token"]})
    assert r.status_code == 401


def test_change_password_flow(client):
    data = _register(client, "cp@example.com")
    headers = {"Authorization": f"Bearer {data['access_token']}"}
    # sai mật khẩu hiện tại → 400
    assert client.post(
        "/api/auth/change-password",
        json={"current_password": "wrongpass", "new_password": "newpass123"},
        headers=headers,
    ).status_code == 400
    # đúng → 204
    assert client.post(
        "/api/auth/change-password",
        json={"current_password": "password123", "new_password": "newpass123"},
        headers=headers,
    ).status_code == 204
    # login bằng mật khẩu mới OK
    assert client.post(
        "/api/auth/login", json={"email": "cp@example.com", "password": "newpass123"}
    ).status_code == 200
    # refresh cũ bị thu hồi sau khi đổi mật khẩu
    assert client.post(
        "/api/auth/refresh", json={"refresh_token": data["refresh_token"]}
    ).status_code == 401
