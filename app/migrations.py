import asyncpg


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS blogs (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    site_url TEXT NOT NULL,
    rss_url TEXT NOT NULL UNIQUE,
    tags TEXT[] NOT NULL DEFAULT '{}',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS posts (
    id BIGSERIAL PRIMARY KEY,
    blog_id BIGINT REFERENCES blogs(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    link TEXT NOT NULL UNIQUE,
    rss_url TEXT NOT NULL,
    blog_name TEXT NOT NULL,
    published_at TIMESTAMPTZ NOT NULL,
    crawled_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS crawl_runs (
    id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    message TEXT,
    blogs_seen INTEGER NOT NULL DEFAULT 0,
    posts_seen INTEGER NOT NULL DEFAULT 0,
    posts_inserted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS post_stats (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    total_visible_posts BIGINT NOT NULL DEFAULT 0,
    refreshed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO post_stats (id, total_visible_posts, refreshed_at)
VALUES (
    1,
    (SELECT COUNT(*) FROM posts WHERE published_at <= NOW()),
    NOW()
)
ON CONFLICT (id) DO UPDATE SET
    total_visible_posts = EXCLUDED.total_visible_posts,
    refreshed_at = EXCLUDED.refreshed_at;

CREATE INDEX IF NOT EXISTS idx_posts_published_at ON posts (published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_posts_crawled_at ON posts (crawled_at DESC);
CREATE INDEX IF NOT EXISTS idx_blogs_active ON blogs (active);
"""


async def run_migrations(connection: asyncpg.Connection) -> None:
    await connection.execute(SCHEMA_SQL)
