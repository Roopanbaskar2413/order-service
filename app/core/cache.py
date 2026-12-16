from collections.abc import Generator
from functools import lru_cache

import redis

from app.core.config import get_settings


@lru_cache
def _redis_client() -> redis.Redis:
    return redis.from_url(get_settings().redis_url, decode_responses=True)


def get_redis() -> Generator[redis.Redis, None, None]:
    """FastAPI dependency: the shared Redis client. Tests override this with a fake."""
    yield _redis_client()
