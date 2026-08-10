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
    CrawlFailure,
    Post,
    create_crawl_run,
    finish_crawl_run,
    insert_posts,
    list_active_manual_blogs,
    mark_failures_resolved_by_rss,
    record_crawl_failures,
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
) -> tuple[Blog, list[Post], Exception | None]:
    """抓取单个博客 RSS,返回 (blog, posts, error) 三元组。

    error 非 None 时表示抓取失败,posts 为空列表。
    携带 blog 便于上层记录失败时知道是哪个博客。
    """
    async with semaphore:
        try:
            response = await client.get(blog.rss_url, follow_redirects=True)
            response.raise_for_status()
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(days=max(settings.crawl_recent_days, 1))
            return blog, parse_feed_posts(response.content, blog, cutoff, now), None
        except Exception as exc:  # RSS feeds fail often; keep the crawl moving.
            return blog, [], exc


async def crawl_once(database: Database, settings: Settings) -> CrawlResult:
    """执行一次完整采集:CSV 博客 + 后台手动添加的博客。

    与原实现相比:
    - 合并 ``added_manually=TRUE`` 的博客进抓取列表;
    - 持久化每条抓取失败到 ``crawl_failures`` 表,供后台重试。
    """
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
        async with httpx.AsyncClient(
            timeout=timeout, headers={"User-Agent": "IndependentBlogTimes/1.0"}
        ) as client:
            csv_content = await _fetch_text(client, settings.source_csv_url)
            blogs = parse_blog_csv(csv_content)
            blogs = filter_blogs(blogs, settings.filtered_blogs)

            # 合并后台手动添加的博客,按 rss_url 去重
            async with database.acquire() as connection:
                existing_rss = {b.rss_url for b in blogs}
                manual_blogs = await list_active_manual_blogs(connection)
                for mb in manual_blogs:
                    if mb.rss_url not in existing_rss:
                        blogs.append(mb)
                        existing_rss.add(mb.rss_url)
                # upsert CSV 博客(手动添加的已经存在,这里只更新基本信息)
                blog_ids_by_rss = await upsert_blogs(connection, blogs)

            blogs_seen = len(blogs)

            semaphore = asyncio.Semaphore(settings.rss_concurrency)
            tasks = [_fetch_feed_posts(client, semaphore, blog, settings) for blog in blogs]
            results = await asyncio.gather(*tasks)

        all_posts: list[Post] = []
        failures: list[CrawlFailure] = []
        for blog, posts, error in results:
            if error is not None:
                errors += 1
                failures.append(
                    CrawlFailure(
                        rss_url=blog.rss_url,
                        blog_name=blog.name,
                        error_message=f"{type(error).__name__}: {error}",
                        blog_id=blog_ids_by_rss.get(blog.rss_url),
                    )
                )
            all_posts.extend(posts)
        posts_seen = len(all_posts)

        async with database.acquire() as connection:
            posts_inserted = await insert_posts(connection, all_posts, blog_ids_by_rss)
            await refresh_post_stats(connection)
            # 持久化失败记录(如有)
            if failures:
                await record_crawl_failures(connection, run_id, failures)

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


async def crawl_specific_blogs(
    database: Database,
    settings: Settings,
    blogs: list[Blog],
) -> dict:
    """重试抓取指定博客列表(用于失败重试)。

    与完整 crawl_once 的区别:
    - 不刷新上游 CSV;
    - 不创建新的 crawl_run(失败重试不计入主流程统计);
    - 成功的博客对应的 pending 失败记录会被标记为 resolved;
    - 仍失败的记录保留 pending 状态,retries 会在重试入口处递增。
    """
    if not blogs:
        return {"ok": True, "blogs": 0, "posts_inserted": 0, "failed": 0}

    timeout = httpx.Timeout(settings.rss_timeout_seconds)
    async with httpx.AsyncClient(
        timeout=timeout, headers={"User-Agent": "IndependentBlogTimes/1.0"}
    ) as client:
        semaphore = asyncio.Semaphore(settings.rss_concurrency)
        tasks = [_fetch_feed_posts(client, semaphore, blog, settings) for blog in blogs]
        results = await asyncio.gather(*tasks)

    all_posts: list[Post] = []
    succeeded_rss: list[str] = []
    failed_rss: list[str] = []
    for blog, posts, error in results:
        if error is not None:
            logger.warning("retry failed for %s: %s", blog.rss_url, error)
            failed_rss.append(blog.rss_url)
        else:
            succeeded_rss.append(blog.rss_url)
            all_posts.extend(posts)

    posts_inserted = 0
    async with database.acquire() as connection:
        # upsert 这批博客以获取 blog_id(若已存在则保持)
        blog_ids_by_rss = await upsert_blogs(connection, blogs)
        if all_posts:
            posts_inserted = await insert_posts(connection, all_posts, blog_ids_by_rss)
            await refresh_post_stats(connection)
        # 重试成功的 rss,把所有 pending 失败标记为 resolved
        if succeeded_rss:
            await mark_failures_resolved_by_rss(connection, succeeded_rss)

    return {
        "ok": True,
        "blogs": len(blogs),
        "posts_inserted": posts_inserted,
        "failed": len(failed_rss),
        "failed_rss": failed_rss,
        "succeeded_rss": succeeded_rss,
    }
