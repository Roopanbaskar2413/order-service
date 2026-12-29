def _create_product(client, admin_header, **overrides):
    payload = {"name": "Widget", "price": "9.99", "stock": 10}
    payload.update(overrides)
    return client.post("/products", json=payload, headers=admin_header)


def test_list_products_is_public_and_paged(client, admin_header):
    for i in range(3):
        _create_product(client, admin_header, name=f"Widget {i}")

    response = client.get("/products", params={"limit": 2, "offset": 0})
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_get_product_by_id_is_public(client, admin_header):
    created = _create_product(client, admin_header).json()

    response = client.get(f"/products/{created['id']}")
    assert response.status_code == 200
    assert response.json()["name"] == "Widget"


def test_get_missing_product_404s(client):
    response = client.get("/products/999999")
    assert response.status_code == 404


def test_create_product_requires_auth(client):
    response = client.post("/products", json={"name": "Widget", "price": "9.99", "stock": 10})
    assert response.status_code == 401


def test_create_product_with_auth_succeeds(client, admin_header):
    response = _create_product(client, admin_header)
    assert response.status_code == 201
    assert response.json()["price"] == "9.99"


def test_update_product_requires_auth(client, admin_header):
    created = _create_product(client, admin_header).json()

    response = client.put(
        f"/products/{created['id']}", json={"name": "New Name", "price": "1.00", "stock": 1}
    )
    assert response.status_code == 401


def test_update_product_with_auth_succeeds(client, admin_header):
    created = _create_product(client, admin_header).json()

    response = client.put(
        f"/products/{created['id']}",
        json={"name": "New Name", "price": "1.00", "stock": 1},
        headers=admin_header,
    )
    assert response.status_code == 200
    assert response.json()["name"] == "New Name"


def test_delete_product_requires_auth(client, admin_header):
    created = _create_product(client, admin_header).json()

    response = client.delete(f"/products/{created['id']}")
    assert response.status_code == 401


def test_delete_product_with_auth_succeeds(client, admin_header):
    created = _create_product(client, admin_header).json()

    response = client.delete(f"/products/{created['id']}", headers=admin_header)
    assert response.status_code == 204
    assert client.get(f"/products/{created['id']}").status_code == 404


def test_product_list_cache_is_invalidated_on_write(client, admin_header, fake_redis):
    _create_product(client, admin_header, name="Cached Widget")
    client.get("/products", params={"limit": 20, "offset": 0})
    assert fake_redis.keys("products:list:*")

    _create_product(client, admin_header, name="Another Widget")
    assert fake_redis.keys("products:list:*") == []


def test_normal_user_cannot_change_products(client, admin_header):
    created = _create_product(client, admin_header).json()
    client.post(
        "/auth/register",
        json={"email": "bob@example.com", "full_name": "Bob", "password": "secret123"},
    )
    token = client.post(
        "/auth/login", json={"email": "bob@example.com", "password": "secret123"}
    ).json()["access_token"]
    bob = {"Authorization": f"Bearer {token}"}

    assert _create_product(client, bob).status_code == 403
    assert client.put(f"/products/{created['id']}", json={"price": "0.01"}, headers=bob).status_code == 403
    assert client.delete(f"/products/{created['id']}", headers=bob).status_code == 403
    assert client.get(f"/products/{created['id']}").json()["price"] == "9.99"
