import os
import sys
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from urllib.parse import urlparse

from backend.core.config import settings, load_persisted_settings
from backend.core.security import hash_password
from backend.database import engine, Base, SessionLocal
from backend.migrations import run_safe_migrations
from backend.models.database_models import User
from backend.api import auth, channels, videos, settings as settings_api, system, webhook, tiktok_oauth, genlogin
from backend.services.queue_worker import queue_worker
from backend.services.poller_scheduler import poller_scheduler
from backend.services.tiktok_verifier import tiktok_verification_worker

import re

_SECRET_QUERY_RE = re.compile(r"([?&](?:key|token|access_token|refresh_token)=)[^&\s'\"]+", re.IGNORECASE)


def redact_secrets(text: str) -> str:
    return _SECRET_QUERY_RE.sub(r"\1<redacted>", text)


class SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(redact_secrets(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: (redact_secrets(v) if isinstance(v, str) else v) for k, v in record.args.items()}
        return True


# Setup structured logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
for _handler in logging.getLogger().handlers:
    _handler.addFilter(SecretRedactingFilter())
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("yt2tiktok")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Initialize database tables
    logger.info("Initializing database schema...")
    Base.metadata.create_all(bind=engine)
    run_safe_migrations(engine)

    # Initialize default admin user & load persistent settings from SQLite
    db = SessionLocal()
    try:
        load_persisted_settings(db)
        admin_user = db.query(User).filter(User.username == settings.ADMIN_USERNAME).first()
        if not admin_user:
            logger.info(f"Initializing default user '{settings.ADMIN_USERNAME}'...")
            admin_user = User(
                username=settings.ADMIN_USERNAME,
                password_hash=hash_password(settings.DEFAULT_ADMIN_PASSWORD)
            )
            db.add(admin_user)
            db.commit()
    finally:
        db.close()

    is_testing = os.getenv("TESTING") == "1" or "pytest" in sys.modules

    # Start WebSub callback listener on WEBSUB_PORT (default 8001) for Cloudflare Tunnel
    websub_server = None
    websub_task = None
    if not is_testing:
        try:
            import uvicorn
            from backend.websub_server import websub_app
            websub_config = uvicorn.Config(
                websub_app,
                host=settings.WEBSUB_HOST,
                port=settings.WEBSUB_PORT,
                log_level="warning",
                access_log=False
            )
            websub_server = uvicorn.Server(websub_config)
            websub_task = asyncio.create_task(websub_server.serve())
            logger.info(f"Dual-Port Security: WebSub callback listener started on {settings.WEBSUB_HOST}:{settings.WEBSUB_PORT}")
        except Exception as exc:
            logger.error(f"Failed to start isolated WebSub server on port {settings.WEBSUB_PORT}: {exc}")

        # Start 24/7 background workers
        logger.info("Starting background workers (QueueWorker & PollerScheduler)...")
        queue_worker.start()
        poller_scheduler.start()
        tiktok_verification_worker.start()

    yield

    # Shutdown
    if not is_testing:
        logger.info("Shutting down background workers...")
        queue_worker.stop()
        poller_scheduler.stop()
        tiktok_verification_worker.stop()
        if websub_server and websub_task:
            websub_server.should_exit = True
            try:
                await asyncio.wait_for(websub_task, timeout=3.0)
            except Exception:
                pass

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    lifespan=lifespan
)

# Host and Origin protection middleware: blocks external hostnames (e.g. *.trycloudflare.com)
# mistakenly pointed to the management port 8000, and prevents untrusted cross-origin requests.
class LocalHostAndOriginProtectionMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        host_header = request.headers.get("host", "")
        host = host_header.split(":")[0].lower()
        allowed_hosts = {"127.0.0.1", "localhost", "testserver"}

        if host and host not in allowed_hosts:
            logger.warning(
                f"BLOCKED external host access attempt on management port: Host='{host_header}', "
                f"Path='{request.url.path}', Client='{request.client.host if request.client else 'unknown'}'"
            )
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "Truy cập bị từ chối: Cổng quản trị 8000 chỉ cho phép truy cập cục bộ từ localhost/127.0.0.1. "
                              "Nếu bạn đang sử dụng Cloudflare Tunnel, tuyệt đối không được trỏ tunnel vào cổng 8000! "
                              "Hãy trỏ tunnel vào cổng WebSub 8001: cloudflared tunnel --url http://127.0.0.1:8001"
                }
            )

        origin = request.headers.get("origin")
        if origin:
            try:
                parsed_origin = urlparse(origin)
                origin_host = parsed_origin.hostname.lower() if parsed_origin.hostname else ""
                if origin_host not in allowed_hosts:
                    logger.warning(f"BLOCKED untrusted Origin '{origin}' on management port.")
                    return JSONResponse(
                        status_code=403,
                        content={"detail": f"Truy cập bị từ chối: Origin '{origin}' không được tin cậy."}
                    )
            except Exception:
                return JSONResponse(status_code=403, content={"detail": "Origin header không hợp lệ."})

        return await call_next(request)

app.add_middleware(LocalHostAndOriginProtectionMiddleware)

# CORS setup: Strictly limited to localhost for local-first security
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        f"http://localhost:{settings.PORT}",
        f"http://127.0.0.1:{settings.PORT}",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API routers
app.include_router(auth.router)
app.include_router(channels.router)
app.include_router(videos.router)
app.include_router(settings_api.router)
app.include_router(system.router)
app.include_router(webhook.router)
app.include_router(tiktok_oauth.router)
app.include_router(genlogin.router)

# Mount frontend static directory
frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
static_dir = frontend_dir / "static"
os.makedirs(static_dir, exist_ok=True)

if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

@app.get("/")
def serve_index():
    index_file = frontend_dir / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "Frontend index.html not found"}

@app.get("/healthz")
def health_check():
    return {
        "status": "healthy",
        "service": "management_api",
        "app_name": settings.APP_NAME,
        "app_version": settings.APP_VERSION,
        "management_port": settings.PORT,
        "websub_port": settings.WEBSUB_PORT,
        "webhook_base_url": settings.WEBHOOK_BASE_URL,
        "dry_run": settings.EFFECTIVE_DRY_RUN
    }
