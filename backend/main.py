"""FastAPI 入口（开发文档 6.2 的 main.py：入口 + lifespan 预热）。

启动方式
--------
    .venv/bin/python -m uvicorn backend.main:app --reload --port 8000
    或 make dev

挂载内容
--------
    /api/**            路由层（backend/routers）
    /static/uploads/** 上传的图片（引用卡片与缩略图直接 <img src> 取用）
    /docs              调试模式下开放 Swagger

依赖方向（开发文档 6.1）：main -> routers -> services -> agents/tools/rag -> config。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .dependency import shutdown, warm_up
from .routers import api_router, register_error_handlers
from .setting import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """启动预热 / 关闭释放。"""

    settings = get_settings()
    # 日志级别与 debug 解耦：默认 INFO（NFR-03）。DEBUG 会让 LangGraph 把整个
    # 检查点状态打进日志，需要时显式设 LOG_LEVEL=DEBUG。
    from .utils.text import setup_logging

    effective_level = setup_logging(settings.log_level)
    logger.info(
        "启动 %s v%s（log_level=%s, debug=%s）",
        settings.app_name,
        settings.app_version,
        effective_level,
        settings.debug,
    )

    # 待生效的知识包切换：导入/回滚时若索引目录被占用，会登记 pending.json，
    # 这里在绑定自检之前完成切换，保证"重启即生效"而不是让用户手动再点一次。
    # 首次部署引导：库里没有账号且设置了 BOOTSTRAP_ADMIN_PASSWORD 时创建管理员
    try:
        from .security.users import bootstrap_admin

        if await bootstrap_admin():
            logger.warning("已创建初始管理员账号；请尽快修改 BOOTSTRAP_ADMIN_PASSWORD")
    except Exception:  # noqa: BLE001 - 引导失败不应阻止服务启动
        logger.exception("创建初始管理员失败（可改用 scripts/create_user.py）")

    try:
        from .packaging import apply_pending_activation

        applied = apply_pending_activation(settings)
        if applied:
            logger.info("已应用待生效的知识包切换：%s", applied.get("active_version"))
    except Exception:  # noqa: BLE001 - 启动流程不因残留请求失败
        logger.exception("应用待生效知识包切换失败")

    report = await warm_up()
    if not report.ok:
        # 不阻止启动：健康检查会如实报 degraded（对齐开发文档 R7 的降级原则）
        logger.warning("服务以降级状态启动，详见 GET %s/health", settings.api_prefix)

    # 知识包版本三绑定自检：托管部署下，索引必须与已激活的包一致。
    # 未安装任何包（没有 active.json）时跳过，开发期仍可手搓索引。
    try:
        from .packaging import verify_binding

        binding = verify_binding(settings)
        if binding.get("managed"):
            active = binding.get("active") or {}
            logger.info(
                "知识包绑定正常：%s（%s），索引 %s 个切片",
                active.get("version"),
                active.get("package_id"),
                (binding.get("index") or {}).get("n_chunks", 0),
            )
    except Exception as exc:  # noqa: BLE001 - 统一转成启动期错误
        code = getattr(exc, "code", "PACKAGE_BINDING_ERROR")
        message = getattr(exc, "message", str(exc))
        if settings.package_strict:
            # 严格模式：宁可不启动，也不要拿错版本的索引回答客户
            raise RuntimeError(f"[{code}] {message}") from exc
        logger.warning("[%s] %s（package_strict=false，继续启动）", code, message)

    try:
        yield
    finally:
        await shutdown()
        logger.info("服务已停止")


def create_app() -> FastAPI:
    """构造应用（便于测试用 TestClient 复用）。"""

    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="半导体设备维护知识库智能问答系统 —— 后端接口",
        lifespan=lifespan,
        docs_url=settings.docs_url,
        redoc_url=None,
    )

    # 前端开发服务器（Vite，5173）跨域访问
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # SSE 需要的自定义头
        expose_headers=["X-Trace-Id"],
    )

    # 统一错误体（接口文档 §5）
    register_error_handlers(app)

    # 业务路由：chat（问答/会话/上传/反馈/健康）+ admin（入库/索引/切片）
    app.include_router(api_router, prefix=settings.api_prefix)

    # 上传图片的静态访问：引用卡片与原图预览走这里
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    app.mount(
        f"{settings.static_url_prefix}/uploads",
        StaticFiles(directory=str(upload_dir)),
        name="uploads",
    )

    return app


#: uvicorn 的 ASGI 入口
app = create_app()
