from app.core.config import get_settings

settings = get_settings()


def _fail_login(client, email="alice@example.com", password="wrong"):
    return client.post("/auth/login", json={"email": email, "password": password})


def test_login_locks_out_after_five_failures(client, registered_user):
    for _ in range(settings.login_fail_max_attempts_per_email):
        response = _fail_login(client)
        assert response.status_code == 401

    locked = _fail_login(client)
    assert locked.status_code == 429

    still_locked = client.post(
        "/auth/login", json={"email": "alice@example.com", "password": "secret123"}
    )
    assert still_locked.status_code == 429


def test_rate_limit_is_scoped_per_email(client, registered_user):
    for _ in range(settings.login_fail_max_attempts_per_email):
        _fail_login(client)

    other = _fail_login(client, email="someone-else@example.com")
    assert other.status_code == 401


def test_per_ip_limit_hits_429_across_different_emails(client):
    # Fewer failures per email than the per-email limit, but spread across
    # enough distinct emails that the shared IP limit is the one that trips.
    for i in range(settings.login_fail_max_attempts_per_ip):
        response = _fail_login(client, email=f"nobody-{i}@example.com")
        assert response.status_code == 401

    blocked = _fail_login(client, email="yet-another@example.com")
    assert blocked.status_code == 429


def test_email_and_ip_fail_keys_get_a_ttl(client, registered_user, fake_redis):
    _fail_login(client)

    assert fake_redis.ttl("login_fail:alice@example.com") > 0
    assert fake_redis.ttl("login_fail_ip:testclient") > 0


def test_repeated_failures_do_not_push_back_the_ttl(client, registered_user, fake_redis):
    _fail_login(client)
    first_ttl = fake_redis.ttl("login_fail:alice@example.com")

    _fail_login(client)
    second_ttl = fake_redis.ttl("login_fail:alice@example.com")

    assert second_ttl <= first_ttl


def test_successful_login_clears_the_email_counter(client, registered_user, fake_redis):
    _fail_login(client)
    assert fake_redis.get("login_fail:alice@example.com") == "1"

    ok = client.post(
        "/auth/login", json={"email": "alice@example.com", "password": "secret123"}
    )
    assert ok.status_code == 200
    assert fake_redis.get("login_fail:alice@example.com") is None
