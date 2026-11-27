from functools import lru_cache
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, HttpUrl, PostgresDsn, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """App configuration, read from environment variables or the .env file."""

    # env_ignore_empty: a variable left empty, as in .env.example, means unset.
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_ignore_empty=True
    )

    database_url: PostgresDsn
    # Database the tests use (the db-test service in compose.yml). Only tests need it.
    test_database_url: PostgresDsn | None = None
    # The user's timezone, used to resolve dates like "today" or "this month".
    # Required: a default (or the server's own zone, usually UTC on a VPS) would
    # silently move evening expenses to the next day.
    timezone: ZoneInfo
    # Apps Script web app that reads Gmail (see apps_script/). Unset = no email intake.
    gmail_script_url: HttpUrl | None = None
    gmail_script_secret: SecretStr | None = None
    # How many days back each email search looks.
    email_lookback_days: int = Field(default=30, ge=1)
    # The words of the user's name and the parts of their address, hidden from
    # the agent in every email it reads. Many stores leave the name out of the
    # To header, where it is taken from otherwise. Separated by ";", since
    # addresses have commas.
    private_terms: Annotated[list[str], NoDecode] = []

    @field_validator("private_terms", mode="before")
    @classmethod
    def _split_terms(cls, value: object) -> object:
        if isinstance(value, str):
            return [term.strip() for term in value.split(";") if term.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
