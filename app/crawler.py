from __future__ import annotations

import asyncio
import csv
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import StringIO
from typing import Any

import feedparser
import httpx

from app.config import Settings
from app.db import Database
from app.repository import (
    Blog,
    Post,
    create_crawl_run,
    finish_crawl_run,
    insert_posts,
    refresh_post_stats,
    upsert_blogs,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CrawlResult:
    blogs_seen: int
    posts_seen: int
    posts_inserted: int
    errors: int


def parse_blog_csv(content: str) -> list[Blog]:
    reader = csv.DictReader(StringIO(content))
    blogs: list[Blog] = []
    for row in reader:
        name = (row.get("Introduction") or "").strip()
        site_url = (row.get(" Address") or row.get("Address") or "").strip()
        rss_url = (row.get(" RSS feed") or row.get("RSS feed") or "").strip()
        raw_tags = (row.get(" tags") or row.get("tags") or "").strip()
        if not name or not site_url or not rss_url:
            continue
        tags = [tag.strip() for tag in raw_tags.split(";") if tag.strip()]
        blogs.append(Blog(name=name, site_url=site_url, rss_url=rss_url, tags=tags))
    return blogs


def _normalize_filter_value(value: str) -> str:
    return value.strip().lower()


def filter_blogs(blogs: list[Blog], filtered_blog_names: list[str]) -> list[Blog]:
    filters = {_normalize_filter_value(value) for value in filtered_blog_names if value.strip()}
    if not filters:
        return blogs
    return [blog for blog in blogs if _normalize_filter_value(blog.name) not in filters]


def _parse_datetime(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if parsed:
            return datetime(*parsed[:6], tzinfo=timezone.utc)

    for key in ("published", "updated", "created"):
        value = entry.get(key)
        if not value:
            continue
        try:
            parsed = feedparser._parse_date(value)
            if parsed:
                return datetime(*parsed[:6], tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
    return None


def parse_feed_posts(feed_content: bytes, blog: Blog, cutoff: datetime, now: datetime) -> list[Post]:
    parsed = feedparser.parse(feed_content)
    posts: list[Post] = []
    for entry in parsed.entries:
        title = (entry.get("title") or "").strip()
        link = (entry.get("link") or "").strip()
        published_at = _parse_datetime(entry)
        if not title or not link or published_at is None:
            continue
        if published_at < cutoff or published_at > now:
            continue
        posts.append(
            Post(
                title=title,
                link=link,
                rss_url=blog.rss_url,
                blog_name=blog.name,
                published_at=published_at,
            )
        )
    return posts


async def _fetch_text(client: httpx.AsyncClient, url: str) -> str:
    response = await client.get(url)
    response.raise_for_status()
    return response.text


async def _fetch_feed_posts(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    blog: Blog,
    settings: Settings,
) -> tuple[list[Post], Exception | None]:
    async with semaphore:
        try:
            response = await client.get(blog.rss_url, follow_redirects=True)
            response.raise_for_status()
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(days=max(settings.crawl_recent_days, 1))
            return parse_feed_posts(response.content, blog, cutoff, now), None
        except Exception as exc:  # RSS feeds fail often; keep the crawl moving.
            return [], exc


async def crawl_once(database: Database, settings: Settings) -> CrawlResult:
    async with database.acquire() as connection:
        run_id = await create_crawl_run(connection)

    logger.info("crawl started")
    blogs_seen = 0
    posts_seen = 0
    posts_inserted = 0
    errors = 0
    status = "success"
    message = ""

    try:
        timeout = httpx.Timeout(settings.rss_timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout, headers={"User-Agent": "IndependentBlogTimes/1.0"}) as client:
            csv_content = await _fetch_text(client, settings.source_csv_url)
            blogs = parse_blog_csv(csv_content)
            blogs = filter_blogs(blogs, settings.filtered_blogs)
            blogs_seen = len(blogs)

            async with database.acquire() as connection:
                blog_ids_by_rss = await upsert_blogs(connection, blogs)

            semaphore = asyncio.Semaphore(settings.rss_concurrency)
            tasks = [_fetch_feed_posts(client, semaphore, blog, settings) for blog in blogs]
            results = await asyncio.gather(*tasks)

        all_posts: list[Post] = []
        for posts, error in results:
            if error is not None:
                errors += 1
            all_posts.extend(posts)
        posts_seen = len(all_posts)

        async with database.acquire() as connection:
            posts_inserted = await insert_posts(connection, all_posts, blog_ids_by_rss)
            await refresh_post_stats(connection)

        if errors:
            status = "partial"
            message = f"{errors} feeds failed"
        logger.info(
            "crawl finished: blogs=%s posts_seen=%s posts_inserted=%s errors=%s",
            blogs_seen,
            posts_seen,
            posts_inserted,
            errors,
        )
    except Exception as exc:
        status = "failed"
        message = str(exc)
        logger.exception("crawl failed")
        raise
    finally:
        async with database.acquire() as connection:
            await finish_crawl_run(
                connection,
                run_id,
                status,
                message,
                blogs_seen,
                posts_seen,
                posts_inserted,
            )

    return CrawlResult(
        blogs_seen=blogs_seen,
        posts_seen=posts_seen,
        posts_inserted=posts_inserted,
        errors=errors,
    )
