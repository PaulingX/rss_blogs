from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import ceil

import asyncpg


@dataclass(frozen=True)
class Blog:
    name: str
    site_url: str
    rss_url: str
    tags: list[str]


@dataclass(frozen=True)
class Post:
    title: str
    link: str
    rss_url: str
    blog_name: str
    published_at: datetime


async def upsert_blogs(connection: asyncpg.Connection, blogs: list[Blog]) -> dict[str, int]:
    if not blogs:
        return {}

    ids_by_rss: dict[str, int] = {}
    for blog in blogs:
        row = await connection.fetchrow(
            """
            INSERT INTO blogs (name, site_url, rss_url, tags, active, updated_at)
            VALUES ($1, $2, $3, $4, TRUE, NOW())
            ON CONFLICT (rss_url) DO UPDATE SET
                name = EXCLUDED.name,
                site_url = EXCLUDED.site_url,
                tags = EXCLUDED.tags,
                active = TRUE,
                updated_at = NOW()
            RETURNING id, rss_url
            """,
            blog.name,
            blog.site_url,
            blog.rss_url,
            blog.tags,
        )
        ids_by_rss[row["rss_url"]] = row["id"]
    return ids_by_rss


async def insert_posts(
    connection: asyncpg.Connection,
    posts: list[Post],
    blog_ids_by_rss: dict[str, int],
) -> int:
    inserted = 0
    for post in posts:
        result = await connection.execute(
            """
            INSERT INTO posts (blog_id, title, link, rss_url, blog_name, published_at, crawled_at)
            VALUES ($1, $2, $3, $4, $5, $6, NOW())
            ON CONFLICT (link) DO NOTHING
            """,
            blog_ids_by_rss.get(post.rss_url),
            post.title,
            post.link,
            post.rss_url,
            post.blog_name,
            post.published_at,
        )
        if result.endswith("1"):
            inserted += 1
    return inserted


async def list_posts(connection: asyncpg.Connection, page: int, page_size: int) -> dict:
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    total = await connection.fetchval("SELECT COUNT(*) FROM posts WHERE published_at <= NOW()")
    rows = await connection.fetch(
        """
        SELECT id, title, link, rss_url, blog_name, published_at, crawled_at
        FROM posts
        WHERE published_at <= NOW()
        ORDER BY published_at DESC, id DESC
        LIMIT $1 OFFSET $2
        """,
        page_size,
        (page - 1) * page_size,
    )
    total_pages = max(ceil(total / page_size), 1)
    return {
        "page": page,
        "pageSize": page_size,
        "totalPages": total_pages,
        "items": [
            {
                "id": str(row["id"]),
                "title": row["title"],
                "link": row["link"],
                "rsslink": row["rss_url"],
                "blogname": row["blog_name"],
                "createdat": row["published_at"].isoformat(),
                "crawledat": row["crawled_at"].isoformat(),
            }
            for row in rows
        ],
    }


async def create_crawl_run(connection: asyncpg.Connection) -> int:
    return await connection.fetchval(
        "INSERT INTO crawl_runs (status) VALUES ('running') RETURNING id"
    )


async def finish_crawl_run(
    connection: asyncpg.Connection,
    run_id: int,
    status: str,
    message: str,
    blogs_seen: int,
    posts_seen: int,
    posts_inserted: int,
) -> None:
    await connection.execute(
        """
        UPDATE crawl_runs
        SET finished_at = NOW(),
            status = $2,
            message = $3,
            blogs_seen = $4,
            posts_seen = $5,
            posts_inserted = $6
        WHERE id = $1
        """,
        run_id,
        status,
        message[:2000],
        blogs_seen,
        posts_seen,
        posts_inserted,
    )
