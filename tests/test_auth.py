from app.models.user import User


def test_register_success(client):
    response = client.post(
        "/auth/register",
        json={"email": "new@example.com", "full_name": "New User", "password": "secret123"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "new@example.com"
    assert body["full_name"] == "New User"
    assert "password" not in body
    assert "hashed_password" not in body


def test_register_duplicate_email_conflicts(client, registered_user):
    response = client.post(
        "/auth/register",
        json={
            "email": registered_user["email"].upper(),
            "full_name": "Someone Else",
            "password": "secret123",
        },
    )
    assert response.status_code == 409


def test_login_success(client, registered_user):
    response = client.post(
        "/auth/login", json={"email": "alice@example.com", "password": "secret123"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]


def test_login_wrong_password_fails(client, registered_user):
    response = client.post(
        "/auth/login", json={"email": "alice@example.com", "password": "wrong-password"}
    )
    assert response.status_code == 401


def test_me_with_valid_token(client, auth_header):
    response = client.get("/users/me", headers=auth_header)
    assert response.status_code == 200
    assert response.json()["email"] == "alice@example.com"


def test_me_without_token_fails(client):
    response = client.get("/users/me")
    assert response.status_code == 401


def test_me_with_bad_token_fails(client):
    response = client.get("/users/me", headers={"Authorization": "Bearer not-a-real-token"})
    assert response.status_code == 401


def test_deactivated_user_is_rejected(client, auth_header, db_session):
    db_session.query(User).filter(User.email == "alice@example.com").update({"is_active": False})
    db_session.commit()

    response = client.get("/users/me", headers=auth_header)
    assert response.status_code == 401
