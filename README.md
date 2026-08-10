# Independent Blog Times

低内存中文独立博客 RSS 聚合站，数据源来自 [timqian/chinese-independent-blogs](https://github.com/timqian/chinese-independent-blogs)。

## 功能

- FastAPI 提供 API 和静态页面。
- PostgreSQL 保存博客清单、文章和采集记录。
- 内置定时采集任务，默认每 360 分钟同步一次。
- 启动后先立即采集一次，只采集最近配置天数内发布的文章。
- 列表按博客文章发布时间倒序展示。
- 页面采用纸面报刊风格，桌面双栏、移动端单栏。
- 直接连接已有 PostgreSQL，不创建数据库服务。

## 本地启动

先准备一个可连接的 PostgreSQL 数据库，并设置连接串：

```powershell
Copy-Item .env.example .env
# 修改 .env 中的 DATABASE_URL
```

安装依赖并启动：

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Docker 部署

项目提供 Docker 部署，但不包含 PostgreSQL 服务。请先准备外部 PostgreSQL，并确保容器能访问该地址。

```powershell
Copy-Item .env.example .env
# 修改 .env 中的 DATABASE_URL，例如：
# DATABASE_URL=postgresql://user:password@host.docker.internal:5432/rss_blogs
docker compose up --build -d
```

如果 PostgreSQL 在宿主机上运行，Windows/macOS Docker Desktop 通常可以使用 `host.docker.internal` 作为主机名。Linux 部署请填写数据库服务器实际 IP、域名或 Docker 网络可达地址。

访问：

- 首页：http://localhost:8000/
- 健康检查：http://localhost:8000/api/health
- 后台管理：http://localhost:8000/admin (需登录)

手动触发采集：

```powershell
Invoke-RestMethod -Method Post "http://localhost:8000/api/admin/crawl?token=change-me"
```

接口会立即返回 `{ "ok": true, "started": true }`，采集在后台执行。进度和失败原因查看：

```powershell
docker compose logs app --tail 120
```

本地非 Docker 启动时，直接查看当前终端中的 Uvicorn 日志。

## 后台管理

项目内置一个简单的后台管理页面，用于添加 RSS、立即同步、查看同步失败列表并对失败项重试。

- 入口：`/admin`，未登录会跳转到 `/admin/login`。
- 登录账号与密码在 `.env` 中配置：

  - `ADMIN_USERNAME`: 登录用户名，默认 `admin`。
  - `ADMIN_PASSWORD`: 登录密码，默认 `change-me`，**生产环境务必修改**。
  - `ADMIN_TOKEN`: 同时作为会话签名密钥与历史 token 鉴权备用值。

- 登录后浏览器会获得一个 12 小时有效的签名 cookie（基于 HMAC-SHA256，零新增依赖）。

后台功能：

1. **添加 RSS**：填写博客名、站点地址、RSS 地址、标签后提交，会在数据库中标记 `added_manually=TRUE`，并在下次定时采集时一并抓取。
2. **立即同步**：触发一次完整采集（CSV + 手动添加的博客），异步执行，立即返回。
3. **同步失败列表**：分页展示抓取失败的 RSS，可按状态（待重试 / 重试中 / 已恢复）过滤。
4. **失败重试**：每条失败记录可单条重试，也支持"全部重试"。

失败记录存储在 `crawl_failures` 表中，字段包括 `rss_url`、`blog_name`、`error_message`、`failed_at`、`retried_at`、`status`、`retries`。

后台 API（除 `/api/admin/login` 外均需登录 cookie）：

- `POST /api/admin/login` — 登录，返回 cookie。
- `POST /api/admin/logout` — 登出，清除 cookie。
- `GET  /api/admin/status` — 当前是否在抓取、最近一次 run、待重试失败数。
- `POST /api/admin/crawl` — 立即同步（异步）。
- `POST /api/admin/blogs` — 添加 RSS。
- `GET  /api/admin/blogs` — 列出手动添加的博客。
- `GET  /api/admin/failures?status=pending&page=1` — 失败列表（分页）。
- `POST /api/admin/failures/{id}/retry` — 重试单条失败。
- `POST /api/admin/failures/retry-all` — 重试全部 pending 失败。

## 配置

复制 `.env.example` 为 `.env`，或通过进程环境变量调整。Docker Compose 会读取 `.env`，但不会创建 PostgreSQL：

- `DATABASE_URL`: PostgreSQL 连接串。
- `SOURCE_CSV_URL`: 上游博客清单 CSV。
- `CRAWL_INTERVAL_MINUTES`: 自动采集间隔。
- `ADMIN_TOKEN`: 手动采集接口令牌,同时复用为后台会话签名密钥。
- `ADMIN_USERNAME`: 后台登录用户名,默认 `admin`。
- `ADMIN_PASSWORD`: 后台登录密码,默认 `change-me`,**生产环境务必修改**。
- `PAGE_SIZE`: 默认分页大小。
- `RSS_CONCURRENCY`: RSS 抓取并发数。
- `RSS_TIMEOUT_SECONDS`: 单个 RSS 请求超时。
- `CRAWL_RECENT_DAYS`: 只采集最近多少天内发布的文章，默认 `10`。
- `FILTER_BLOGS`: 采集时跳过的博客名称，多个值用英文逗号分隔；名称需要匹配上游 CSV 中的博客名，例如 `博客A,博客B`。

## 网络排查

运行环境需要能访问 GitHub raw CSV 和各博客 RSS。如果日志中出现 `ConnectTimeout`，说明当前网络无法访问上游数据源。可选处理：

- 配置可访问的 `SOURCE_CSV_URL` 镜像地址。
- 为运行进程配置代理。
- 手动将 CSV 放到可访问的内网 HTTP 地址，再修改 `SOURCE_CSV_URL`。

## API

`GET /api/posts?page=1&pageSize=20&q=关键词`

`q` 可选，按文章标题进行 `LIKE` 搜索。

```json
{
  "page": 1,
  "pageSize": 20,
  "totalPages": 1,
  "items": [
    {
      "id": "1",
      "title": "文章标题",
      "link": "https://example.com/post",
      "rsslink": "https://example.com/feed.xml",
      "blogname": "博客名称",
      "createdat": "2026-06-04T00:00:00+00:00",
      "crawledat": "2026-06-04T01:00:00+00:00"
    }
  ]
}
```

## 低内存策略

- 单 Uvicorn worker。
- `asyncpg` 连接池默认 `1-5`。
- RSS 抓取使用有界并发。
- 无前端构建链，静态文件直接托管。
- 不缓存全文，只保存展示列表必要字段。
