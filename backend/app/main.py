"""
The FastAPI application: `app.main:app`.

This file only assembles it. The endpoints are in routes.py, and where their
data comes from is in modes.py.
"""
from contextlib import asynccontextmanager, suppress
from typing import Optional
import asyncio
import logging
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import config
from app.frontend import serve_root
from app.modes import Mode, choose_mode
from app.openf1_client import openf1_client
from app.routes import VERSION, api

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL),
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run the mode's background jobs while the server is up."""
    mode = app.state.mode
    logger.info(f"Starting {type(mode).__name__} (DATA_MODE={mode.name})")
    tasks = [asyncio.create_task(job) for job in mode.background_jobs()]

    yield

    logger.info("Shutting down background tasks...")
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    await openf1_client.close()


async def server_timing(request, call_next):
    """
    The app's own time on each request, as a Server-Timing header.

    From outside, a request on Vercel is mostly network and routing. The first
    request on an instance is marked, since a cold start's indexing lands there.
    """
    state = request.app.state
    first, state.served_first_request = not state.served_first_request, True
    start = time.perf_counter()
    response = await call_next(request)
    timing = f"app;dur={(time.perf_counter() - start) * 1000:.1f}"
    response.headers["Server-Timing"] = timing + (', first;desc="first request on this instance"' if first else "")
    return response


def create_app(mode: Mode, frontend_dir: Optional[str] = None) -> FastAPI:
    """The whole app, serving from the given mode."""
    app = FastAPI(
        title="F1 Battle Detector API",
        description="F1 race replay that ranks the hottest on-track battles",
        version=VERSION,
        lifespan=lifespan,
        # Everything lives under /api, docs included, so that the container
        # can serve the frontend at / from the same origin.
        docs_url="/api/docs",
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.mode = mode
    app.state.served_first_request = False

    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ORIGINS,
        allow_origin_regex=config.CORS_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.middleware("http")(server_timing)

    app.include_router(api)
    serve_root(app, frontend_dir)
    return app


app = create_app(choose_mode(config.DATA_MODE, config.DEMO_STATELESS), config.FRONTEND_DIR)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
