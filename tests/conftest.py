import os

os.environ.setdefault("POSTGRES_USER", "orders")
os.environ.setdefault("POSTGRES_PASSWORD", "change-me")
os.environ.setdefault("POSTGRES_DB", "orders")
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PORT", "15432")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret")

import fakeredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.models.user import User
from app.core.cache import get_redis
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app as fastapi_app

TEST_DB_NAME = f"{get_settings().postgres_db}_test"


def _admin_engine():
    settings = get_settings()
    url = (
        f"postgresql+psycopg://{settings.postgres_user}:{settings.postgres_password}"
        f"@{settings.postgres_host}:{settings.postgres_port}/postgres"
    )
    return create_engine(url, isolation_level="AUTOCOMMIT")


@pytest.fixture(scope="session")
def test_engine():
    """A fresh, throwaway database for the whole test run."""
    admin = _admin_engine()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"'))
        conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    admin.dispose()

    settings = get_settings()
    test_url = (
        f"postgresql+psycopg://{settings.postgres_user}:{settings.postgres_password}"
        f"@{settings.postgres_host}:{settings.postgres_port}/{TEST_DB_NAME}"
    )
    engine = create_engine(test_url)
    Base.metadata.create_all(engine)

    yield engine

    engine.dispose()
    admin = _admin_engine()
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"'))
    admin.dispose()


@pytest.fixture
def db_session(test_engine):
    """One session per test, wrapped in a transaction that's always rolled back."""
    connection = test_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, autoflush=False, expire_on_commit=False)

    nested = connection.begin_nested()

    @event.listens_for(session, "after_transaction_end")
    def _restart_savepoint(sess, trans):
        nonlocal nested
        if not nested.is_active:
            nested = connection.begin_nested()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def fake_redis():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield client
    client.flushall()


@pytest.fixture
def client(db_session, fake_redis):
    def _get_db_override():
        yield db_session

    def _get_redis_override():
        yield fake_redis

    fastapi_app.dependency_overrides[get_db] = _get_db_override
    fastapi_app.dependency_overrides[get_redis] = _get_redis_override

    with TestClient(fastapi_app) as test_client:
        yield test_client

    fastapi_app.dependency_overrides.clear()


@pytest.fixture
def real_db_client(test_engine, fake_redis):
    """A client where every request gets its own real session (for concurrency tests)."""
    session_factory = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def _get_db_override():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def _get_redis_override():
        yield fake_redis

    fastapi_app.dependency_overrides[get_db] = _get_db_override
    fastapi_app.dependency_overrides[get_redis] = _get_redis_override

    with TestClient(fastapi_app) as test_client:
        yield test_client

    fastapi_app.dependency_overrides.clear()

    with test_engine.connect() as conn:
        trans = conn.begin()
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
        trans.commit()


REGISTER_PAYLOAD = {
    "email": "alice@example.com",
    "full_name": "Alice Example",
    "password": "secret123",
}


@pytest.fixture
def registered_user(client):
    response = client.post("/auth/register", json=REGISTER_PAYLOAD)
    assert response.status_code == 201
    return response.json()


@pytest.fixture
def auth_header(client, registered_user):
    response = client.post(
        "/auth/login",
        json={"email": REGISTER_PAYLOAD["email"], "password": REGISTER_PAYLOAD["password"]},
    )
    assert response.status_code == 200
    token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_header(auth_header, db_session):
    db_session.query(User).filter(User.email == REGISTER_PAYLOAD["email"]).update({"is_admin": True})
    db_session.commit()
    return auth_header
