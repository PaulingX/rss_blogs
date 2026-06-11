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

手动触发采集：

```powershell
Invoke-RestMethod -Method Post "http://localhost:8000/api/admin/crawl?token=change-me"
```

接口会立即返回 `{ "ok": true, "started": true }`，采集在后台执行。进度和失败原因查看：

```powershell
docker compose logs app --tail 120
```

本地非 Docker 启动时，直接查看当前终端中的 Uvicorn 日志。

## 配置

复制 `.env.example` 为 `.env`，或通过进程环境变量调整。Docker Compose 会读取 `.env`，但不会创建 PostgreSQL：

- `DATABASE_URL`: PostgreSQL 连接串。
- `SOURCE_CSV_URL`: 上游博客清单 CSV。
- `CRAWL_INTERVAL_MINUTES`: 自动采集间隔。
- `ADMIN_TOKEN`: 手动采集接口令牌。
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
