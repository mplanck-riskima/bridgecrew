"""FastAPI application — monitoring dashboard backend."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import scheduler as sched
from app import ticket_dispatch
from app.config import settings
from app.middleware.user_auth import require_auth
from app.routers import activity, auth, costs, features, maintainers, notice, orders, projects, prompts, ticket_intake, tickets, whatsapp

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


log = logging.getLogger(__name__)


async def _recover_ticket_dispatches() -> None:
    try:
        await ticket_dispatch.recover_pending_dispatches()
    except Exception:
        log.exception("Ticket dispatch recovery failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    sched.start()
    recovery = None
    try:
        # Background task: Mongo may be slow or down at boot; never block startup.
        recovery = asyncio.create_task(_recover_ticket_dispatches())
    except Exception:
        log.exception("Could not start ticket dispatch recovery")
    try:
        yield
    finally:
        if recovery is not None and not recovery.done():
            recovery.cancel()
        sched.stop()


app = FastAPI(title="BridgeCrew Dashboard", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health():
    """Health check endpoint — no auth required."""
    return {"status": "ok"}


# Public auth endpoint (no require_auth dependency)
app.include_router(auth.router, prefix="/api")
# Public WhatsApp webhook (authenticated by X-Hub-Signature-256 / verify token)
app.include_router(whatsapp.router, prefix="/api")

# External notice endpoint — authenticated by its own dedicated NOTICE_API_KEY
app.include_router(notice.router, prefix="/api")

# External ticket intake — authenticated by its own dedicated TICKET_API_KEY
app.include_router(ticket_intake.router, prefix="/api")

# Dashboard + bot API routes — protected by require_auth
_auth = [Depends(require_auth)]
app.include_router(projects.router, prefix="/api", dependencies=_auth)
app.include_router(features.router, prefix="/api", dependencies=_auth)
app.include_router(costs.router, prefix="/api", dependencies=_auth)
app.include_router(prompts.router, prefix="/api", dependencies=_auth)
app.include_router(orders.router, prefix="/api", dependencies=_auth)
app.include_router(maintainers.router, prefix="/api", dependencies=_auth)
app.include_router(activity.router, prefix="/api", dependencies=_auth)
app.include_router(tickets.router, prefix="/api", dependencies=_auth)

# Serve frontend static files in production
if STATIC_DIR.exists():
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str) -> FileResponse:
        file_path = STATIC_DIR / full_path
        if file_path.is_file():
            return FileResponse(str(file_path))
        return FileResponse(str(STATIC_DIR / "index.html"))
