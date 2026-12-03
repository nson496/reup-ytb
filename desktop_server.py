"""Run the local API with a controllable graceful shutdown for desktop mode."""

from __future__ import annotations

import asyncio
import os
import uvicorn

from backend.main import app, desktop_shutdown_requested


async def _serve() -> None:
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=int(os.environ.get("PORT", "8000")),
            log_level="info",
        )
    )
    task = asyncio.create_task(server.serve())
    while not task.done():
        if desktop_shutdown_requested.is_set():
            server.should_exit = True
        await asyncio.sleep(0.1)
    await task


if __name__ == "__main__":
    asyncio.run(_serve())
