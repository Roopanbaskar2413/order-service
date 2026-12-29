from concurrent.futures import ThreadPoolExecutor

from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import update

from app.models.user import User


def _create_product(client, admin_header, **overrides):
    payload = {"name": "Widget", "price": "9.99", "stock": 10}
    payload.update(overrides)
    return client.post("/products", json=payload, headers=admin_header).json()


def test_create_order_requires_auth(client):
    response = client.post("/orders", json={"items": [{"product_id": 1, "quantity": 1}]})
    assert response.status_code == 401


def test_create_order_success(client, admin_header):
    product = _create_product(client, admin_header, price="5.00", stock=3)

    response = client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 2}]},
        headers=admin_header,
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "pending"
    assert body["total_amount"] == "10.00"
    assert len(body["items"]) == 1
    assert body["items"][0]["unit_price"] == "5.00"

    remaining = client.get(f"/products/{product['id']}").json()
    assert remaining["stock"] == 1


def test_create_order_insufficient_stock_fails(client, admin_header):
    product = _create_product(client, admin_header, price="5.00", stock=1)

    response = client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 5}]},
        headers=admin_header,
    )
    assert response.status_code == 409

    unchanged = client.get(f"/products/{product['id']}").json()
    assert unchanged["stock"] == 1


def test_create_order_repeated_product_checks_total_quantity(client, admin_header):
    product = _create_product(client, admin_header, price="5.00", stock=1)
    line = {"product_id": product["id"], "quantity": 1}

    response = client.post("/orders", json={"items": [line, line]}, headers=admin_header)
    assert response.status_code == 409

    unchanged = client.get(f"/products/{product['id']}").json()
    assert unchanged["stock"] == 1


def test_create_order_missing_product_fails(client, admin_header):
    response = client.post(
        "/orders",
        json={"items": [{"product_id": 999999, "quantity": 1}]},
        headers=admin_header,
    )
    assert response.status_code == 404


def test_list_orders_only_shows_current_user(client, admin_header):
    product = _create_product(client, admin_header, price="5.00", stock=5)
    client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 1}]},
        headers=admin_header,
    )

    client.post(
        "/auth/register",
        json={"email": "bob@example.com", "full_name": "Bob", "password": "secret123"},
    )
    bob_token = client.post(
        "/auth/login", json={"email": "bob@example.com", "password": "secret123"}
    ).json()["access_token"]
    bob_header = {"Authorization": f"Bearer {bob_token}"}

    mine = client.get("/orders", headers=admin_header).json()
    assert len(mine) == 1

    bobs = client.get("/orders", headers=bob_header).json()
    assert bobs == []


def test_order_clears_product_list_cache(client, admin_header):
    product = _create_product(client, admin_header, stock=3)
    assert client.get("/products").json()[0]["stock"] == 3

    client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 2}]},
        headers=admin_header,
    )
    assert client.get("/products").json()[0]["stock"] == 1


def test_order_succeeds_when_redis_is_down(client, admin_header, fake_redis, monkeypatch):
    product = _create_product(client, admin_header, stock=3)

    def redis_down(*args, **kwargs):
        raise RedisConnectionError("Redis is down")

    monkeypatch.setattr(fake_redis, "scan_iter", redis_down)
    response = client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 1}]},
        headers=admin_header,
    )
    assert response.status_code == 201


def test_delete_ordered_product_returns_409(client, admin_header):
    product = _create_product(client, admin_header, stock=3)
    client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 1}]},
        headers=admin_header,
    )

    response = client.delete(f"/products/{product['id']}", headers=admin_header)
    assert response.status_code == 409
    assert client.get(f"/products/{product['id']}").status_code == 200


def test_two_orders_racing_for_last_item(real_db_client, test_engine):
    client = real_db_client
    client.post(
        "/auth/register",
        json={"email": "racer@example.com", "full_name": "Racer", "password": "secret123"},
    )
    with test_engine.begin() as conn:
        conn.execute(update(User).where(User.email == "racer@example.com").values(is_admin=True))
    token = client.post(
        "/auth/login", json={"email": "racer@example.com", "password": "secret123"}
    ).json()["access_token"]
    header = {"Authorization": f"Bearer {token}"}

    product = client.post(
        "/products",
        json={"name": "Last One", "price": "2.00", "stock": 1},
        headers=header,
    ).json()

    def place_order():
        return client.post(
            "/orders",
            json={"items": [{"product_id": product["id"], "quantity": 1}]},
            headers=header,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: place_order(), range(2)))

    status_codes = sorted(r.status_code for r in results)
    assert status_codes == [201, 409]

    final = client.get(f"/products/{product['id']}").json()
    assert final["stock"] == 0
