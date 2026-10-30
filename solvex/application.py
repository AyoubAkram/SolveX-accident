"""FastAPI application assembly and lifecycle."""

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError

from solvex.routes import router
from solvex.storage import close_db, init_db

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    try:
        yield
    finally:
        close_db()


def create_app() -> FastAPI:
    app = FastAPI(title="SolveX emergency alerts", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(PyMongoError)
    async def mongo_error_handler(_, exc: PyMongoError):
        logger.error("MongoDB request failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={
                "detail": {
                    "code": "database_unavailable",
                    "message": "The alert database is temporarily unavailable.",
                }
            },
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    app.mount("/victim", StaticFiles(directory=STATIC_DIR / "victim", html=True), name="victim")
    app.mount("/shared", StaticFiles(directory=STATIC_DIR / "shared"), name="shared")
    app.mount(
        "/motion-detector",
        StaticFiles(directory=STATIC_DIR / "victim", html=True),
        name="motion-detector",
    )
    app.mount(
        "/detection",
        StaticFiles(directory=STATIC_DIR / "victim", html=True),
        name="detection",
    )
    app.mount(
        "/dashboard",
        StaticFiles(directory=STATIC_DIR / "dashboard", html=True),
        name="dashboard",
    )
    return app


app = create_app()
