import pytest

from app.models.user import User

BOB = {"email": "bob@example.com", "full_name": "Bob", "password": "secret123"}


def _login(client, email, password="secret123"):
    response = client.post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def bob_header(client):
    assert client.post("/auth/register", json=BOB).status_code == 201
    return _login(client, BOB["email"])


def _deactivate(client, header, email=BOB["email"]):
    return client.post("/users/deactivate", json={"email": email}, headers=header)


def _reactivate(client, header, email=BOB["email"]):
    return client.post("/users/reactivate", json={"email": email}, headers=header)


def test_deactivated_account_is_refused_with_its_old_token(client, admin_header, bob_header):
    product = client.post(
        "/products", json={"name": "Widget", "price": "9.99", "stock": 5}, headers=admin_header
    ).json()

    response = _deactivate(client, admin_header)
    assert response.status_code == 200
    assert response.json()["is_active"] is False

    order = {"items": [{"product_id": product["id"], "quantity": 1}]}
    assert client.get("/users/me", headers=bob_header).status_code == 401
    assert client.get("/orders", headers=bob_header).status_code == 401
    assert client.post("/orders", json=order, headers=bob_header).status_code == 401
    assert client.get(f"/products/{product['id']}").json()["stock"] == 5


def test_deactivated_account_gets_nowhere_with_a_new_token(client, admin_header, bob_header):
    _deactivate(client, admin_header)

    # Sign-in itself still answers with a token; every request made with it is refused.
    new_header = _login(client, BOB["email"])
    assert client.get("/users/me", headers=new_header).status_code == 401


def test_reactivated_account_works_again(client, admin_header, bob_header):
    _deactivate(client, admin_header)

    response = _reactivate(client, admin_header)
    assert response.status_code == 200
    assert response.json()["is_active"] is True
    assert client.get("/users/me", headers=bob_header).status_code == 200


def test_email_is_matched_in_any_case(client, admin_header, bob_header):
    assert _deactivate(client, admin_header, "BOB@Example.com").status_code == 200
    assert client.get("/users/me", headers=bob_header).status_code == 401


def test_repeating_a_switch_is_harmless(client, admin_header, bob_header):
    assert _deactivate(client, admin_header).status_code == 200
    assert _deactivate(client, admin_header).json()["is_active"] is False
    assert _reactivate(client, admin_header).status_code == 200
    assert _reactivate(client, admin_header).json()["is_active"] is True


def test_normal_user_cannot_switch_accounts(client, registered_user, bob_header, db_session):
    alice = registered_user["email"]
    assert _deactivate(client, bob_header, alice).status_code == 403
    assert _reactivate(client, bob_header, alice).status_code == 403
    assert db_session.query(User).filter(User.email == alice).one().is_active is True


def test_switching_accounts_requires_a_login(client, registered_user):
    body = {"email": registered_user["email"]}
    assert client.post("/users/deactivate", json=body).status_code == 401
    assert client.post("/users/reactivate", json=body).status_code == 401


def test_deactivated_admin_cannot_switch_themselves_back_on(
    client, admin_header, bob_header, db_session
):
    db_session.query(User).filter(User.email == BOB["email"]).update({"is_admin": True})
    db_session.commit()
    assert _deactivate(client, admin_header).status_code == 200

    assert _reactivate(client, bob_header).status_code == 401


def test_admin_cannot_deactivate_their_own_account(client, admin_header):
    response = _deactivate(client, admin_header, "alice@example.com")
    assert response.status_code == 409
    assert client.get("/users/me", headers=admin_header).status_code == 200


def test_unknown_email_404s(client, admin_header):
    assert _deactivate(client, admin_header, "nobody@example.com").status_code == 404
    assert _reactivate(client, admin_header, "nobody@example.com").status_code == 404
