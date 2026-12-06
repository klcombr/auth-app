"""Testes de integração da AuthAPI: registro, login, refresh, perfil e reset."""

import pytest
from fastapi.testclient import TestClient

from app import models
from app.utils import decode_token, validate_password_strength

STRONG_PASSWORD = "SenhaForte1!"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "DB_PATH", tmp_path / "auth.db")
    import main

    with TestClient(main.app) as test_client:
        yield test_client


def register(client, email="kaue@example.com", password=STRONG_PASSWORD):
    response = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "full_name": "Kauê Leandro"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_register_returns_tokens_and_profile(client):
    body = register(client)

    assert body["token_type"] == "bearer"
    assert body["expires_in"] > 0
    assert body["user"]["email"] == "kaue@example.com"
    assert body["user"]["is_active"] is True
    assert decode_token(body["access_token"]).type == "access"
    assert decode_token(body["refresh_token"]).type == "refresh"


def test_register_rejects_duplicate_email(client):
    register(client)

    response = client.post(
        "/api/auth/register",
        json={"email": "kaue@example.com", "password": STRONG_PASSWORD, "full_name": "Outro"},
    )

    assert response.status_code == 400


def test_register_rejects_weak_password(client):
    response = client.post(
        "/api/auth/register",
        json={"email": "fraco@example.com", "password": "senhafraca", "full_name": "Fraco"},
    )

    assert response.status_code == 400
    assert "maiúscula" in response.json()["detail"]


def test_login_rejects_wrong_password(client):
    register(client)

    response = client.post(
        "/api/auth/login",
        json={"email": "kaue@example.com", "password": "SenhaErrada1!"},
    )

    assert response.status_code == 401


def test_me_requires_token_and_returns_profile(client):
    token = register(client)["access_token"]

    unauthorized = client.get("/api/users/me")
    authorized = client.get("/api/users/me", headers=bearer(token))

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json()["full_name"] == "Kauê Leandro"


def test_refresh_rotates_and_revokes_old_token(client):
    tokens = register(client)

    renewed = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["refresh_token"] != tokens["refresh_token"]

    replay = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert replay.status_code == 401


def test_logout_revokes_refresh_token(client):
    tokens = register(client)

    logout = client.post(
        "/api/auth/logout",
        json={"refresh_token": tokens["refresh_token"]},
        headers=bearer(tokens["access_token"]),
    )
    assert logout.status_code == 204

    reuse = client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert reuse.status_code == 401


def test_update_profile(client):
    token = register(client)["access_token"]

    response = client.patch(
        "/api/users/me", json={"full_name": "Kauê L. F. Monteiro"}, headers=bearer(token)
    )

    assert response.status_code == 200
    assert response.json()["full_name"] == "Kauê L. F. Monteiro"


def test_change_password_requires_current_password_and_updates_login(client):
    token = register(client)["access_token"]

    wrong = client.put(
        "/api/users/me/password",
        json={"current_password": "Errada1!", "new_password": "OutraSenha2!"},
        headers=bearer(token),
    )
    assert wrong.status_code == 400

    changed = client.put(
        "/api/users/me/password",
        json={"current_password": STRONG_PASSWORD, "new_password": "OutraSenha2!"},
        headers=bearer(token),
    )
    assert changed.status_code == 204, changed.text

    old_login = client.post(
        "/api/auth/login",
        json={"email": "kaue@example.com", "password": STRONG_PASSWORD},
    )
    new_login = client.post(
        "/api/auth/login",
        json={"email": "kaue@example.com", "password": "OutraSenha2!"},
    )
    assert old_login.status_code == 401
    assert new_login.status_code == 200


def test_password_reset_flow(client):
    register(client)

    unknown = client.post("/api/auth/forgot-password", json={"email": "ninguem@example.com"})
    assert unknown.status_code == 200
    assert "reset_token" not in unknown.json()

    requested = client.post("/api/auth/forgot-password", json={"email": "kaue@example.com"})
    assert requested.status_code == 200
    reset_token = requested.json()["reset_token"]

    reset = client.post(
        "/api/auth/reset-password",
        json={"token": reset_token, "new_password": "Resetada3!"},
    )
    assert reset.status_code == 204, reset.text

    reused = client.post(
        "/api/auth/reset-password",
        json={"token": reset_token, "new_password": "OutraReset4!"},
    )
    assert reused.status_code == 400

    login = client.post(
        "/api/auth/login",
        json={"email": "kaue@example.com", "password": "Resetada3!"},
    )
    assert login.status_code == 200


def test_list_users_reports_total(client):
    register(client, email="um@example.com")
    token = register(client, email="dois@example.com")["access_token"]

    response = client.get("/api/users/?page=1&limit=10", headers=bearer(token))

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert len(response.json()["users"]) == 2


def test_deactivated_account_cannot_login(client):
    admin_token = register(client, email="admin@example.com")["access_token"]
    target = register(client, email="alvo@example.com")

    deactivated = client.delete(f"/api/users/{target['user']['id']}", headers=bearer(admin_token))
    assert deactivated.status_code == 204

    login = client.post(
        "/api/auth/login",
        json={"email": "alvo@example.com", "password": STRONG_PASSWORD},
    )
    assert login.status_code == 403


def test_cannot_deactivate_own_account(client):
    tokens = register(client)

    response = client.delete(
        f"/api/users/{tokens['user']['id']}", headers=bearer(tokens["access_token"])
    )

    assert response.status_code == 400


def test_password_strength_rules():
    assert validate_password_strength("curta1!")[0] is False
    assert validate_password_strength("semnumero!")[0] is False
    assert validate_password_strength("SemEspecial1")[0] is False
    assert validate_password_strength(STRONG_PASSWORD) == (True, "Senha forte!")
