"""Dedicated isolated WebSub Callback Listener.

Runs on a dedicated port (default: 8001) for Cloudflare Quick Tunnel / HTTPS webhook traffic.
Exposes ONLY:
  - GET  /api/webhook/websub (Google Hub verification handshake & reachability probes)
  - POST /api/webhook/websub (Google Hub Atom XML push notifications + HMAC validation)
  - GET  /healthz (Minimal health check for tunnel status)

Every other path returns HTTP 404 Not Found to prevent any management API, settings,
database, files, or sensitive operations from ever being exposed to the Internet.
"""
import logging
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.core.config import settings
from backend.api.webhook import router as webhook_router

logger = logging.getLogger("yt2tiktok.websub_server")

websub_app = FastAPI(
    title="WebSub Callback Receiver",
    description="Isolated listener for YouTube WebSub callbacks. Exposed via Cloudflare Quick Tunnel on port 8001.",
    version=settings.APP_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# Minimal health check for tunnel and probe verification
@websub_app.get("/healthz")
def websub_health():
    return {
        "status": "healthy",
        "service": "websub_receiver",
        "port": settings.WEBSUB_PORT,
        "app_version": settings.APP_VERSION
    }

# Include WebSub router (/api/webhook/websub)
websub_app.include_router(webhook_router)

# Custom 404 handler: Informs external callers that this port is strictly restricted to WebSub
@websub_app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        logger.warning(
            f"Blocked unauthorized Internet access attempt on WebSub port {settings.WEBSUB_PORT}: "
            f"{request.method} {request.url.path} from {request.client.host if request.client else 'unknown'}"
        )
        return JSONResponse(
            status_code=404,
            content={
                "detail": "Not Found. This port (WebSub Listener) is restricted to YouTube WebSub callbacks only."
            }
        )
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
