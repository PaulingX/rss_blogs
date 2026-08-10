from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.auth import (
    AdminSession,
    login_response,
    logout_response,
    require_admin,
)
from app.config import get_settings
from app.crawler import crawl_once, crawl_specific_blogs
from app.db import db
from app.migrations import run_migrations
from app.repository import (
    Blog,
    add_blog_manually,
    get_blogs_by_rss,
    get_crawl_failure,
    get_last_crawl_run,
    get_pending_failure_count,
    list_all_blogs,
    list_crawl_failures,
    list_pending_failure_rss,
    list_posts,
    mark_failure_status,
    set_blog_active,
    update_blog,
)


settings = get_settings()
STATIC_DIR = Path(__file__).resolve().parent / "static"
logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
# 全局采集锁,避免并发触发重复抓取
crawl_lock = asyncio.Lock()


async def run_crawl_if_idle() -> None:
    """若当前没有在抓取,则触发一次完整采集。"""
    if crawl_lock.locked():
        logging.info("crawl skipped: already running")
        return
    async with crawl_lock:
        try:
            await crawl_once(db, settings)
        except Exception:
            logging.exception("crawl task failed")


async def scheduled_crawl_forever() -> None:
    """启动后的定时采集循环:先立即抓一次,再按配置间隔循环。"""
    logging.info("startup crawl scheduled")
    while True:
        await run_crawl_if_idle()
        interval_seconds = max(settings.crawl_interval_minutes, 1) * 60
        logging.info("next scheduled crawl in %s minutes", max(settings.crawl_interval_minutes, 1))
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动:连接数据库并执行迁移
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


# ---------------------------------------------------------------------------
# 前台静态页面
# ---------------------------------------------------------------------------


@app.get("/")
async def index() -> FileResponse:
    """首页:纸面报刊风格的文章列表。"""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/about.html")
async def about() -> FileResponse:
    """关于页。"""
    return FileResponse(STATIC_DIR / "about.html")


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


@app.get("/api/health")
async def health() -> dict:
    """健康检查:验证数据库连通性。"""
    try:
        async with db.acquire() as connection:
            value = await connection.fetchval("SELECT 1")
        return {"ok": value == 1, "database": "connected"}
    except Exception as exc:
        return {"ok": False, "database": "error", "message": str(exc)}


@app.get("/api/config")
async def public_config() -> dict:
    """对外暴露的非敏感配置。"""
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
    """文章列表分页接口,可选按标题模糊搜索。"""
    async with db.acquire() as connection:
        return await list_posts(connection, page, pageSize, q)


# ---------------------------------------------------------------------------
# 后台管理页面
# ---------------------------------------------------------------------------


@app.get("/admin/login")
async def admin_login_page() -> FileResponse:
    """后台登录页 HTML。"""
    return FileResponse(STATIC_DIR / "admin" / "login.html")


@app.get("/admin")
async def admin_page(
    request: Request,
    _: AdminSession = Depends(require_admin),
) -> FileResponse:
    """后台首页:已登录返回 dashboard,未登录跳登录页。

    通过 require_admin 依赖前置校验:浏览器访问未登录会被 307 跳到 /admin/login。
    """
    return FileResponse(STATIC_DIR / "admin" / "index.html")


# ---------------------------------------------------------------------------
# 后台管理 API
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    """登录请求体。"""

    username: str
    password: str


@app.post("/api/admin/login")
async def admin_login(payload: LoginRequest) -> JSONResponse:
    """登录校验:用户名密码匹配后下发签名 cookie。"""
    if payload.username != settings.admin_username or payload.password != settings.admin_password:
        return JSONResponse(status_code=401, content={"ok": False, "detail": "用户名或密码错误"})
    return login_response(payload.username, secret=settings.admin_token)


@app.post("/api/admin/logout")
async def admin_logout() -> JSONResponse:
    """登出:清除会话 cookie。"""
    return logout_response()


@app.get("/api/admin/status")
async def admin_status(_: AdminSession = Depends(require_admin)) -> dict:
    """后台状态:是否在抓取、最近一次 run、待重试失败数。"""
    async with db.acquire() as connection:
        last_run = await get_last_crawl_run(connection)
        pending_count = await get_pending_failure_count(connection)
    return {
        "running": crawl_lock.locked(),
        "last_run": last_run,
        "pending_failures": pending_count,
    }


@app.post("/api/admin/crawl")
async def admin_crawl(_: AdminSession = Depends(require_admin)) -> dict:
    """立即触发一次采集(异步执行,立即返回)。"""
    if crawl_lock.locked():
        return {"ok": True, "started": False, "message": "采集正在进行中"}
    asyncio.create_task(run_crawl_if_idle())
    return {"ok": True, "started": True}


class BlogRequest(BaseModel):
    """添加 RSS 请求体。"""

    name: str
    site_url: str
    rss_url: str
    tags: list[str] = []


@app.post("/api/admin/blogs")
async def admin_add_blog(payload: BlogRequest, _: AdminSession = Depends(require_admin)) -> dict:
    """添加 RSS 博客,标记 added_manually=TRUE。"""
    name = payload.name.strip()
    site_url = payload.site_url.strip()
    rss_url = payload.rss_url.strip()
    if not name or not site_url or not rss_url:
        raise HTTPException(status_code=400, detail="name / site_url / rss_url 不能为空")
    blog = Blog(name=name, site_url=site_url, rss_url=rss_url, tags=payload.tags)
    async with db.acquire() as connection:
        blog_id = await add_blog_manually(connection, blog)
    return {"ok": True, "id": str(blog_id), "blog": {"name": blog.name, "rss_url": blog.rss_url}}


@app.get("/api/admin/blogs")
async def admin_list_blogs(
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=50, ge=1, le=200),
    active: bool | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    _: AdminSession = Depends(require_admin),
) -> dict:
    """分页列出全部 RSS 博客(CSV + 手动),可按 active 与名称过滤。"""
    async with db.acquire() as connection:
        return await list_all_blogs(
            connection,
            page=page,
            page_size=pageSize,
            active_filter=active,
            search=q.strip(),
        )


class BlogUpdateRequest(BaseModel):
    """编辑 RSS 请求体。"""

    name: str
    site_url: str
    rss_url: str
    tags: list[str] = []


@app.put("/api/admin/blogs/{blog_id}")
async def admin_update_blog(
    blog_id: int,
    payload: BlogUpdateRequest,
    _: AdminSession = Depends(require_admin),
) -> dict:
    """更新 RSS 博客的基本信息。"""
    name = payload.name.strip()
    site_url = payload.site_url.strip()
    rss_url = payload.rss_url.strip()
    if not name or not site_url or not rss_url:
        raise HTTPException(status_code=400, detail="name / site_url / rss_url 不能为空")
    async with db.acquire() as connection:
        try:
            updated = await update_blog(connection, blog_id, name, site_url, rss_url, payload.tags)
        except Exception as exc:
            # 唯一约束冲突等:返回友好错误
            raise HTTPException(status_code=409, detail=f"更新失败:{exc}")
    if not updated:
        raise HTTPException(status_code=404, detail="博客不存在")
    return {"ok": True, "id": str(blog_id)}


class BlogActiveRequest(BaseModel):
    """启用/禁用 RSS 请求体。"""

    active: bool


@app.patch("/api/admin/blogs/{blog_id}/active")
async def admin_set_blog_active(
    blog_id: int,
    payload: BlogActiveRequest,
    _: AdminSession = Depends(require_admin),
) -> dict:
    """启用或禁用 RSS 博客。"""
    async with db.acquire() as connection:
        updated = await set_blog_active(connection, blog_id, payload.active)
    if not updated:
        raise HTTPException(status_code=404, detail="博客不存在")
    return {"ok": True, "id": str(blog_id), "active": payload.active}


@app.get("/api/admin/failures")
async def admin_list_failures(
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    pageSize: int = Query(default=50, ge=1, le=200),
    _: AdminSession = Depends(require_admin),
) -> dict:
    """列出同步失败记录,可按状态过滤。"""
    if status and status not in ("pending", "retrying", "resolved"):
        raise HTTPException(status_code=400, detail="status 取值非法")
    async with db.acquire() as connection:
        return await list_crawl_failures(connection, status=status, page=page, page_size=pageSize)


@app.post("/api/admin/failures/{failure_id}/retry")
async def admin_retry_one(
    failure_id: int,
    _: AdminSession = Depends(require_admin),
) -> dict:
    """重试单条失败记录。"""
    async with db.acquire() as connection:
        failure = await get_crawl_failure(connection, failure_id)
        if failure is None:
            raise HTTPException(status_code=404, detail="失败记录不存在")
        # 标记为重试中
        await mark_failure_status(connection, failure_id, "retrying")
        # 按 rss_url 取出博客对象用于重抓
        blogs = await get_blogs_by_rss(connection, [failure["rss_url"]])

    # 异步执行重试,立即返回
    asyncio.create_task(_run_retry(failure_id, blogs))
    return {"ok": True, "started": True, "failure_id": str(failure_id)}


@app.post("/api/admin/failures/retry-all")
async def admin_retry_all(_: AdminSession = Depends(require_admin)) -> dict:
    """重试全部 pending 失败记录。"""
    async with db.acquire() as connection:
        pending = await list_pending_failure_rss(connection)
        if not pending:
            return {"ok": True, "started": False, "message": "没有待重试的失败记录"}
        # 全部标记为重试中
        for item in pending:
            await mark_failure_status(connection, item["id"], "retrying")
        rss_urls = [item["rss_url"] for item in pending]
        blogs = await get_blogs_by_rss(connection, rss_urls)

    # 异步执行重试,携带每条记录的 id 与 rss_url 以便按结果更新
    asyncio.create_task(
        _run_retry_all(
            [(item["id"], item["rss_url"]) for item in pending],
            blogs,
        )
    )
    return {"ok": True, "started": True, "count": len(pending)}


async def _run_retry(failure_id: int, blogs: list[Blog]) -> None:
    """单条重试后台任务:抓取指定博客,根据结果更新失败记录状态。"""
    result = await crawl_specific_blogs(db, settings, blogs)
    # 抓取成功(该 rss 不在 failed_rss 中)→ resolved
    if blogs and blogs[0].rss_url not in result.get("failed_rss", []):
        async with db.acquire() as connection:
            await mark_failure_status(connection, failure_id, "resolved", set_retried_at=True)
    else:
        # 失败,回退到 pending
        async with db.acquire() as connection:
            await mark_failure_status(connection, failure_id, "pending", set_retried_at=True)


async def _run_retry_all(items: list[tuple[int, str]], blogs: list[Blog]) -> None:
    """全部重试后台任务:抓取后按每条记录的 rss_url 结果更新状态。"""
    result = await crawl_specific_blogs(db, settings, blogs)
    succeeded = set(result.get("succeeded_rss", []))
    async with db.acquire() as connection:
        for failure_id, rss_url in items:
            status = "resolved" if rss_url in succeeded else "pending"
            await mark_failure_status(connection, failure_id, status, set_retried_at=True)
