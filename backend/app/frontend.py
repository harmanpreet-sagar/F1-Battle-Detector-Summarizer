"""What is served at /: the exported dashboard, or a pointer to /api."""
from pathlib import Path
from typing import Optional
import logging

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)


def serve_root(app: FastAPI, directory: Optional[str]) -> None:
    """
    Mount the exported frontend at /, or redirect / to /api without one.

    Call this after every /api route is registered: routes match in order, so
    mounting last is what keeps a static file from shadowing the API.
    """
    if directory and Path(directory).is_dir():
        app.mount("/", StaticFiles(directory=directory, html=True), name="frontend")
        logger.info(f"Serving the frontend from {directory}")
        return

    if directory:
        logger.warning(f"FRONTEND_DIR={directory} does not exist; serving the API only")

    # Normal on Vercel, where the frontend is a separate project. A bare 404
    # at the backend's own URL would read as a broken deployment.
    async def to_api():
        return RedirectResponse("/api")

    app.add_api_route("/", to_api, include_in_schema=False, name="root_redirect")
