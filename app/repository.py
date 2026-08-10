from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import ceil
from typing import Any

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


@dataclass(frozen=True)
class CrawlFailure:
    """单条抓取失败记录,用于入库与重试。"""

    rss_url: str
    blog_name: str
    error_message: str
    blog_id: int | None = None


async def upsert_blogs(connection: asyncpg.Connection, blogs: list[Blog]) -> dict[str, int]:
    """从 CSV 同步博客清单。

    注意:``ON CONFLICT`` 时**不**强制重置 ``active=TRUE``,
    以保留后台管理员对 RSS 的禁用状态(避免下次同步把禁用项复活)。
    新插入的行默认 ``active=TRUE``。
    """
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


# ---------------------------------------------------------------------------
# 后台管理相关数据访问
# ---------------------------------------------------------------------------


async def add_blog_manually(connection: asyncpg.Connection, blog: Blog) -> int:
    """管理员手动添加博客,标记 added_manually=TRUE。

    与 CSV upsert 不同,手动添加不会因为后续 CSV 同步被覆盖 added_manually 标记。
    """
    row = await connection.fetchrow(
        """
        INSERT INTO blogs (name, site_url, rss_url, tags, active, added_manually, updated_at)
        VALUES ($1, $2, $3, $4, TRUE, TRUE, NOW())
        ON CONFLICT (rss_url) DO UPDATE SET
            name = EXCLUDED.name,
            site_url = EXCLUDED.site_url,
            tags = EXCLUDED.tags,
            active = TRUE,
            added_manually = TRUE,
            updated_at = NOW()
        RETURNING id
        """,
        blog.name,
        blog.site_url,
        blog.rss_url,
        blog.tags,
    )
    return int(row["id"])


async def list_manual_blogs(connection: asyncpg.Connection) -> list[dict]:
    """列出所有 added_manually=TRUE 的博客。"""
    rows = await connection.fetch(
        """
        SELECT id, name, site_url, rss_url, tags, active, created_at, updated_at
        FROM blogs
        WHERE added_manually = TRUE
        ORDER BY id DESC
        """
    )
    return [
        {
            "id": str(row["id"]),
            "name": row["name"],
            "site_url": row["site_url"],
            "rss_url": row["rss_url"],
            "tags": list(row["tags"] or []),
            "active": row["active"],
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
        }
        for row in rows
    ]


async def list_all_blogs(
    connection: asyncpg.Connection,
    page: int = 1,
    page_size: int = 50,
    active_filter: bool | None = None,
    search: str = "",
) -> dict:
    """分页列出全部博客(CSV + 手动添加),可按 active 与名称过滤。

    用于后台 RSS 列表页。
    """
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)
    search = search.strip()

    # 动态拼接 WHERE 条件,避免 SQL 注入
    conditions = []
    params: list[Any] = []
    if active_filter is not None:
        params.append(active_filter)
        conditions.append(f"active = ${len(params)}")
    if search:
        params.append(f"%{search}%")
        conditions.append(f"(name ILIKE ${len(params)} OR rss_url ILIKE ${len(params)} OR site_url ILIKE ${len(params)})")
    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    # 总数
    total = await connection.fetchval(f"SELECT COUNT(*) FROM blogs {where_clause}", *params)

    # 分页数据(参数位置紧跟 where 参数之后)
    # 参数顺序:where 条件参数 → page_size → offset
    # asyncpg 按位置绑定:$1..$N = where 参数,$N+1 = page_size,$N+2 = offset
    limit_param = len(params) + 1
    offset_param = len(params) + 2
    rows = await connection.fetch(
        f"""
        SELECT id, name, site_url, rss_url, tags, active, added_manually,
               created_at, updated_at
        FROM blogs
        {where_clause}
        ORDER BY added_manually DESC, id DESC
        LIMIT ${limit_param} OFFSET ${offset_param}
        """,
        *params,
        page_size,
        (page - 1) * page_size,
    )

    total_pages = max(ceil((total or 0) / page_size), 1)
    return {
        "page": page,
        "pageSize": page_size,
        "total": int(total or 0),
        "totalPages": total_pages,
        "items": [
            {
                "id": str(row["id"]),
                "name": row["name"],
                "site_url": row["site_url"],
                "rss_url": row["rss_url"],
                "tags": list(row["tags"] or []),
                "active": row["active"],
                "added_manually": row["added_manually"],
                "created_at": row["created_at"].isoformat(),
                "updated_at": row["updated_at"].isoformat(),
            }
            for row in rows
        ],
    }


async def update_blog(
    connection: asyncpg.Connection,
    blog_id: int,
    name: str,
    site_url: str,
    rss_url: str,
    tags: list[str],
) -> bool:
    """更新博客基本信息(name/site_url/rss_url/tags)。

    若新 rss_url 与其他行冲突会抛唯一约束异常,由调用方处理。
    返回是否实际更新了一行。
    """
    result = await connection.execute(
        """
        UPDATE blogs
        SET name = $2,
            site_url = $3,
            rss_url = $4,
            tags = $5,
            updated_at = NOW()
        WHERE id = $1
        """,
        blog_id,
        name,
        site_url,
        rss_url,
        tags,
    )
    # asyncpg 返回 "UPDATE N"
    try:
        return int(result.split()[-1]) > 0
    except (IndexError, ValueError):
        return False


async def set_blog_active(connection: asyncpg.Connection, blog_id: int, active: bool) -> bool:
    """启用或禁用博客(active 字段)。"""
    result = await connection.execute(
        "UPDATE blogs SET active = $2, updated_at = NOW() WHERE id = $1",
        blog_id,
        active,
    )
    try:
        return int(result.split()[-1]) > 0
    except (IndexError, ValueError):
        return False


async def get_blogs_by_rss(connection: asyncpg.Connection, rss_urls: list[str]) -> list[Blog]:
    """按 RSS 地址批量查询博客对象(供重试时使用)。"""
    if not rss_urls:
        return []
    rows = await connection.fetch(
        """
        SELECT name, site_url, rss_url, tags
        FROM blogs
        WHERE rss_url = ANY($1::text[])
        """,
        rss_urls,
    )
    return [
        Blog(
            name=row["name"],
            site_url=row["site_url"],
            rss_url=row["rss_url"],
            tags=list(row["tags"] or []),
        )
        for row in rows
    ]


async def list_active_manual_blogs(connection: asyncpg.Connection) -> list[Blog]:
    """列出 active=TRUE 且 added_manually=TRUE 的博客,用于合并进抓取列表。"""
    rows = await connection.fetch(
        """
        SELECT name, site_url, rss_url, tags
        FROM blogs
        WHERE active = TRUE AND added_manually = TRUE
        """
    )
    return [
        Blog(
            name=row["name"],
            site_url=row["site_url"],
            rss_url=row["rss_url"],
            tags=list(row["tags"] or []),
        )
        for row in rows
    ]


async def record_crawl_failures(
    connection: asyncpg.Connection,
    run_id: int | None,
    failures: list[CrawlFailure],
) -> int:
    """批量插入失败记录,返回插入条数。"""
    inserted = 0
    for failure in failures:
        result = await connection.execute(
            """
            INSERT INTO crawl_failures
                (run_id, blog_id, rss_url, blog_name, error_message, failed_at, status, retries)
            VALUES ($1, $2, $3, $4, $5, NOW(), 'pending', 0)
            """,
            run_id,
            failure.blog_id,
            failure.rss_url,
            failure.blog_name,
            failure.error_message[:1000],
        )
        if result.endswith("1"):
            inserted += 1
    return inserted


async def list_crawl_failures(
    connection: asyncpg.Connection,
    status: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict:
    """分页列出失败记录,可按状态过滤。"""
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)

    if status:
        total = await connection.fetchval(
            "SELECT COUNT(*) FROM crawl_failures WHERE status = $1",
            status,
        )
        rows = await connection.fetch(
            """
            SELECT id, run_id, blog_id, rss_url, blog_name, error_message,
                   failed_at, retried_at, status, retries
            FROM crawl_failures
            WHERE status = $1
            ORDER BY failed_at DESC, id DESC
            LIMIT $2 OFFSET $3
            """,
            status,
            page_size,
            (page - 1) * page_size,
        )
    else:
        total = await connection.fetchval("SELECT COUNT(*) FROM crawl_failures")
        rows = await connection.fetch(
            """
            SELECT id, run_id, blog_id, rss_url, blog_name, error_message,
                   failed_at, retried_at, status, retries
            FROM crawl_failures
            ORDER BY failed_at DESC, id DESC
            LIMIT $1 OFFSET $2
            """,
            page_size,
            (page - 1) * page_size,
        )

    return {
        "page": page,
        "pageSize": page_size,
        "total": int(total or 0),
        "items": [
            {
                "id": str(row["id"]),
                "run_id": str(row["run_id"]) if row["run_id"] is not None else None,
                "blog_id": str(row["blog_id"]) if row["blog_id"] is not None else None,
                "rss_url": row["rss_url"],
                "blog_name": row["blog_name"],
                "error_message": row["error_message"],
                "failed_at": row["failed_at"].isoformat() if row["failed_at"] else None,
                "retried_at": row["retried_at"].isoformat() if row["retried_at"] else None,
                "status": row["status"],
                "retries": row["retries"],
            }
            for row in rows
        ],
    }


async def get_crawl_failure(connection: asyncpg.Connection, failure_id: int) -> dict | None:
    """获取单条失败记录。"""
    row = await connection.fetchrow(
        """
        SELECT id, run_id, blog_id, rss_url, blog_name, error_message,
               failed_at, retried_at, status, retries
        FROM crawl_failures
        WHERE id = $1
        """,
        failure_id,
    )
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "run_id": str(row["run_id"]) if row["run_id"] is not None else None,
        "blog_id": str(row["blog_id"]) if row["blog_id"] is not None else None,
        "rss_url": row["rss_url"],
        "blog_name": row["blog_name"],
        "error_message": row["error_message"],
        "failed_at": row["failed_at"].isoformat() if row["failed_at"] else None,
        "retried_at": row["retried_at"].isoformat() if row["retried_at"] else None,
        "status": row["status"],
        "retries": row["retries"],
    }


async def list_pending_failure_rss(connection: asyncpg.Connection) -> list[dict]:
    """列出所有 pending 状态失败记录(去重 rss_url),供全部重试。"""
    rows = await connection.fetch(
        """
        SELECT id, rss_url, blog_name, blog_id
        FROM crawl_failures
        WHERE status = 'pending'
        ORDER BY id ASC
        """
    )
    return [
        {
            "id": row["id"],
            "rss_url": row["rss_url"],
            "blog_name": row["blog_name"],
            "blog_id": row["blog_id"],
        }
        for row in rows
    ]


async def mark_failure_status(
    connection: asyncpg.Connection,
    failure_id: int,
    status: str,
    set_retried_at: bool = False,
) -> None:
    """更新单条失败记录状态。"""
    if set_retried_at:
        await connection.execute(
            """
            UPDATE crawl_failures
            SET status = $2,
                retried_at = NOW(),
                retries = retries + 1
            WHERE id = $1
            """,
            failure_id,
            status,
        )
    else:
        await connection.execute(
            "UPDATE crawl_failures SET status = $2 WHERE id = $1",
            failure_id,
            status,
        )


async def mark_failures_resolved_by_rss(
    connection: asyncpg.Connection,
    rss_urls: list[str],
) -> int:
    """按 RSS 地址将所有 pending 失败标记为 resolved(重试成功后调用)。"""
    if not rss_urls:
        return 0
    result = await connection.execute(
        """
        UPDATE crawl_failures
        SET status = 'resolved',
            retried_at = NOW()
        WHERE rss_url = ANY($1::text[]) AND status = 'pending'
        """,
        rss_urls,
    )
    # asyncpg 返回 "UPDATE N"
    try:
        return int(result.split()[-1])
    except (IndexError, ValueError):
        return 0


async def get_last_crawl_run(connection: asyncpg.Connection) -> dict | None:
    """获取最近一次 crawl_run(无论成功失败),供后台状态展示。"""
    row = await connection.fetchrow(
        """
        SELECT id, started_at, finished_at, status, message,
               blogs_seen, posts_seen, posts_inserted
        FROM crawl_runs
        ORDER BY id DESC
        LIMIT 1
        """
    )
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
        "status": row["status"],
        "message": row["message"],
        "blogs_seen": row["blogs_seen"],
        "posts_seen": row["posts_seen"],
        "posts_inserted": row["posts_inserted"],
    }


async def get_pending_failure_count(connection: asyncpg.Connection) -> int:
    """待重试失败记录总数。"""
    return int(
        await connection.fetchval(
            "SELECT COUNT(*) FROM crawl_failures WHERE status = 'pending'"
        )
        or 0
    )
