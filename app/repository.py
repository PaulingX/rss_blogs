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


async def list_posts(
    connection: asyncpg.Connection,
    page: int,
    page_size: int,
    search: str = "",
) -> dict:
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    search = search.strip()

    if search:
        total = await connection.fetchval(
            """
            SELECT COUNT(*)
            FROM posts
            WHERE published_at <= NOW()
              AND ($1 = '' OR title ILIKE '%' || $1 || '%')
            """,
            search,
        )
        rows = await connection.fetch(
            """
            SELECT id, title, link, rss_url, blog_name, published_at, crawled_at
            FROM posts
            WHERE published_at <= NOW()
              AND ($1 = '' OR title ILIKE '%' || $1 || '%')
            ORDER BY published_at DESC, id DESC
            LIMIT $2 OFFSET $3
            """,
            search,
            page_size,
            (page - 1) * page_size,
        )
    else:
        rows = await connection.fetch(
            """
            WITH stats AS (
                SELECT COALESCE((SELECT total_visible_posts FROM post_stats WHERE id = 1), 0) AS total
            ),
            page_posts AS (
                SELECT id, title, link, rss_url, blog_name, published_at, crawled_at
                FROM posts
                WHERE published_at <= NOW()
                ORDER BY published_at DESC, id DESC
                LIMIT $1 OFFSET $2
            )
            SELECT
                stats.total,
                page_posts.id,
                page_posts.title,
                page_posts.link,
                page_posts.rss_url,
                page_posts.blog_name,
                page_posts.published_at,
                page_posts.crawled_at
            FROM stats
            LEFT JOIN page_posts ON TRUE
            ORDER BY page_posts.published_at DESC NULLS LAST, page_posts.id DESC NULLS LAST
            """,
            page_size,
            (page - 1) * page_size,
        )
        total = rows[0]["total"] if rows else 0
        rows = [row for row in rows if row["id"] is not None]
        if not rows and page == 1 and total > 0:
            total = await refresh_post_stats(connection)
            rows = await connection.fetch(
                """
                SELECT id, title, link, rss_url, blog_name, published_at, crawled_at
                FROM posts
                WHERE published_at <= NOW()
                ORDER BY published_at DESC, id DESC
                LIMIT $1
                """,
                page_size,
            )

    total = total or 0
    rows = rows or []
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


async def refresh_post_stats(connection: asyncpg.Connection) -> int:
    total = await connection.fetchval("SELECT COUNT(*) FROM posts WHERE published_at <= NOW()")
    await connection.execute(
        """
        INSERT INTO post_stats (id, total_visible_posts, refreshed_at)
        VALUES (1, $1, NOW())
        ON CONFLICT (id) DO UPDATE SET
            total_visible_posts = EXCLUDED.total_visible_posts,
            refreshed_at = EXCLUDED.refreshed_at
        """,
        total,
    )
    return total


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
