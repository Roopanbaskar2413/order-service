from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.lifetimes import SIGN_IN_MINUTES


class Settings(BaseSettings):
    """All settings come from environment variables (or a .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "order-service"
    environment: str = "local"

    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_host: str = "db"
    postgres_port: int = 5432

    redis_url: str = "redis://redis:6379/0"

    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = SIGN_IN_MINUTES

    login_fail_window_seconds: int = 60
    login_fail_max_attempts_per_email: int = 5
    login_fail_max_attempts_per_ip: int = 20

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    # Read the settings once and reuse them everywhere
    return Settings()
