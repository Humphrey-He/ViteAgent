from functools import lru_cache

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    app_env: str = "local"
    app_name: str = "VitaAgent API"
    api_prefix: str = "/api/v1"
    database_url: str = "postgresql+asyncpg://vitaagent_app:CHANGE_ME@127.0.0.1:15433/vitaagent"
    database_schema: str = "vitaagent"
    redis_url: str = "redis://127.0.0.1:16379/0"
    model_provider: str = "mock"
    model_base_url: str | None = None
    model_api_key: SecretStr | None = None
    model_name: str | None = None
    embedding_model_name: str | None = None
    reranker_model_name: str | None = None
    reranker_base_url: str | None = None
    reranker_api_key: SecretStr | None = None
    frontend_origin: str = "http://localhost:5173"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @model_validator(mode="after")
    def enforce_vitaagent_database_isolation(self):
        if self.database_schema != "vitaagent":
            raise ValueError("DATABASE_SCHEMA must be vitaagent to preserve service isolation")
        if make_url(self.database_url).database != "vitaagent":
            raise ValueError("DATABASE_URL must target the dedicated vitaagent database")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
