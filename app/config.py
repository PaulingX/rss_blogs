from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(
        default="postgresql://rss_blogs:rss_blogs@localhost:5432/rss_blogs",
        alias="DATABASE_URL",
    )
    source_csv_url: str = Field(
        default="https://raw.githubusercontent.com/timqian/chinese-independent-blogs/master/blogs-original.csv",
        alias="SOURCE_CSV_URL",
    )
    crawl_interval_minutes: int = Field(default=360, alias="CRAWL_INTERVAL_MINUTES")
    admin_token: str = Field(default="change-me", alias="ADMIN_TOKEN")
    page_size: int = Field(default=20, alias="PAGE_SIZE")
    rss_concurrency: int = Field(default=8, alias="RSS_CONCURRENCY")
    rss_timeout_seconds: float = Field(default=15.0, alias="RSS_TIMEOUT_SECONDS")
    crawl_recent_days: int = Field(default=10, alias="CRAWL_RECENT_DAYS")


@lru_cache
def get_settings() -> Settings:
    return Settings()
