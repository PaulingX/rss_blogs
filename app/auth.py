"""后台管理鉴权模块。

设计目标:
- 零新增依赖,仅使用 Python 标准库实现 HMAC-SHA256 签名 cookie;
- 复用 ``ADMIN_TOKEN`` 作为签名密钥,避免再引入额外环境变量;
- 提供 FastAPI 依赖项 ``require_admin``,校验 cookie 中的会话 token,
  未登录或校验失败时返回 302 跳转到登录页 / 401 JSON(根据请求类型自动选择)。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.config import Settings, get_settings

# 会话 cookie 名称
SESSION_COOKIE = "ibt_admin"
# 会话有效期(秒),默认 12 小时
SESSION_MAX_AGE = 12 * 60 * 60


def _b64encode(raw: bytes) -> str:
    """base64url 编码(去掉填充符 ``=``),便于放入 cookie。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    """base64url 解码,自动补齐填充符。"""
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _sign(payload_b64: str, secret: str) -> str:
    """对 payload 的 base64 字符串做 HMAC-SHA256,返回 base64 签名。"""
    digest = hmac.new(secret.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).digest()
    return _b64encode(digest)


def create_session(payload: dict[str, Any], secret: str, max_age: int = SESSION_MAX_AGE) -> str:
    """生成签名 token:``payload_b64.timestamp.signature``。"""
    payload = dict(payload)
    payload["exp"] = int(time.time()) + max_age
    payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signature = _sign(payload_b64, secret)
    return f"{payload_b64}.{payload['exp']}.{signature}"


def verify_session(token: str, secret: str) -> dict[str, Any] | None:
    """校验签名 token,通过返回 payload,失败返回 None。"""
    try:
        payload_b64, exp_str, signature = token.split(".")
    except ValueError:
        return None
    # 常量时间比较,避免时序攻击
    expected = _sign(payload_b64, secret)
    if not hmac.compare_digest(expected, signature):
        return None
    try:
        payload = json.loads(_b64decode(payload_b64))
    except (ValueError, json.JSONDecodeError):
        return None
    exp = payload.get("exp")
    if not isinstance(exp, int) or exp < int(time.time()):
        return None
    return payload


@dataclass
class AdminSession:
    """已登录的管理员会话信息。"""

    username: str


async def require_admin(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> AdminSession:
    """FastAPI 依赖:校验 cookie 中的会话 token。

    - 浏览器请求未登录时抛 307 重定向到 ``/admin/login``(借 HTTPException 携 Location 头);
    - API/JS 请求未登录时抛 401。
    """
    token = request.cookies.get(SESSION_COOKIE)
    payload = verify_session(token, secret=settings.admin_token) if token else None
    if payload is None:
        # 区分浏览器请求(HTML)与 API 请求(JSON)
        accept = request.headers.get("accept", "")
        if "text/html" in accept and request.method == "GET":
            # 浏览器访问直接跳登录页
            raise HTTPException(
                status_code=307,
                detail="未登录",
                headers={"Location": "/admin/login"},
            )
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return AdminSession(username=str(payload.get("username", "")))


def login_response(username: str, secret: str) -> JSONResponse:
    """登录成功:下发签名 cookie。"""
    token = create_session({"username": username}, secret=secret)
    response = JSONResponse({"ok": True, "username": username})
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=False,  # 内网部署;如启用 HTTPS 可改为 True
        path="/",
    )
    return response


def logout_response() -> JSONResponse:
    """登出:清除 cookie。"""
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response
