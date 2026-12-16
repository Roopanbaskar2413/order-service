def test_login_locks_out_after_five_failures(client, registered_user):
    for _ in range(5):
        response = client.post(
            "/auth/login", json={"email": "alice@example.com", "password": "wrong"}
        )
        assert response.status_code == 401

    locked = client.post(
        "/auth/login", json={"email": "alice@example.com", "password": "wrong"}
    )
    assert locked.status_code == 429

    still_locked = client.post(
        "/auth/login", json={"email": "alice@example.com", "password": "secret123"}
    )
    assert still_locked.status_code == 429


def test_rate_limit_is_scoped_per_email(client, registered_user):
    for _ in range(5):
        client.post("/auth/login", json={"email": "alice@example.com", "password": "wrong"})

    other = client.post(
        "/auth/login", json={"email": "someone-else@example.com", "password": "wrong"}
    )
    assert other.status_code == 401
