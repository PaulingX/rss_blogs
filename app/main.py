from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.crawler import crawl_once
from app.db import db
from app.migrations import run_migrations
from app.repository import list_posts


settings = get_settings()
STATIC_DIR = Path(__file__).resolve().parent / "static"
logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
crawl_lock = asyncio.Lock()


async def run_crawl_if_idle() -> None:
    if crawl_lock.locked():
        logging.info("crawl skipped: already running")
        return
    async with crawl_lock:
        try:
            await crawl_once(db, settings)
        except Exception:
            logging.exception("crawl task failed")


async def scheduled_crawl_forever() -> None:
    logging.info("startup crawl scheduled")
    while True:
        await run_crawl_if_idle()
        interval_seconds = max(settings.crawl_interval_minutes, 1) * 60
        logging.info("next scheduled crawl in %s minutes", max(settings.crawl_interval_minutes, 1))
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect(settings)
    async with db.acquire() as connection:
        await run_migrations(connection)

    crawl_task = asyncio.create_task(scheduled_crawl_forever())
    try:
        yield
    finally:
        crawl_task.cancel()
        try:
            await crawl_task
        except asyncio.CancelledError:
            pass
        await db.close()


app = FastAPI(title="Independent Blog Times", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/about.html")
async def about() -> FileResponse:
    return FileResponse(STATIC_DIR / "about.html")


@app.get("/api/health")
async def health() -> dict:
    try:
        async with db.acquire() as connection:
            value = await connection.fetchval("SELECT 1")
        return {"ok": value == 1, "database": "connected"}
    except Exception as exc:
        return {"ok": False, "database": "error", "message": str(exc)}


@app.get("/api/config")
async def public_config() -> dict:
    return {
        "crawlIntervalMinutes": max(settings.crawl_interval_minutes, 1),
        "crawlRecentDays": max(settings.crawl_recent_days, 1),
        "pageSize": settings.page_size,
    }


@app.get("/api/posts")
async def posts(
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=settings.page_size, ge=1, le=100),
    q: str = Query(default="", max_length=200),
) -> dict:
    async with db.acquire() as connection:
        return await list_posts(connection, page, pageSize, q)


@app.post("/api/admin/crawl")
async def admin_crawl(token: str = Query(...)) -> dict:
    if token != settings.admin_token:
        raise HTTPException(status_code=401, detail="invalid token")
    if crawl_lock.locked():
        return {"ok": True, "started": False, "message": "crawl already running"}
    asyncio.create_task(run_crawl_if_idle())
    return {"ok": True, "started": True}
