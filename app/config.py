from functools import lru_cache
from pydantic import Field
from pydantic import computed_field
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
    # 手动采集接口令牌;同时复用为会话签名密钥
    admin_token: str = Field(default="change-me", alias="ADMIN_TOKEN")
    # 后台管理登录用户名
    admin_username: str = Field(default="admin", alias="ADMIN_USERNAME")
    # 后台管理登录密码(明文比对,符合"简单登录"要求)
    admin_password: str = Field(default="change-me", alias="ADMIN_PASSWORD")
    page_size: int = Field(default=20, alias="PAGE_SIZE")
    rss_concurrency: int = Field(default=8, alias="RSS_CONCURRENCY")
    rss_timeout_seconds: float = Field(default=15.0, alias="RSS_TIMEOUT_SECONDS")
    crawl_recent_days: int = Field(default=10, alias="CRAWL_RECENT_DAYS")
    filter_blogs: str = Field(default="", alias="FILTER_BLOGS")

    @computed_field
    @property
    def filtered_blogs(self) -> list[str]:
        return [item.strip() for item in self.filter_blogs.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
