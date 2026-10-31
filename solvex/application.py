"""FastAPI application assembly and lifecycle."""

from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError

from solvex.routes import router
from solvex.security import load_client_keys, validate_security_settings
from solvex.storage import close_db, init_db

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if load_client_keys():
        validate_security_settings()
        logger.info("Signed client authentication is enabled.")
    else:
        logger.warning("SOLVEX_CLIENT_KEYS is not configured; API mutation authentication is disabled.")
    init_db()
    try:
        yield
    finally:
        close_db()


def create_app() -> FastAPI:
    app = FastAPI(
        title="SolveX emergency alerts",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json",
    )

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

    raw_origins = os.environ.get("SOLVEX_ALLOWED_ORIGINS", "*")
    allowed_origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]
    if not allowed_origins:
        raise RuntimeError("SOLVEX_ALLOWED_ORIGINS must contain at least one origin")
    if "*" in allowed_origins:
        logger.warning("CORS allows all origins; restrict SOLVEX_ALLOWED_ORIGINS before deployment.")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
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
    app.mount(
        "/hospital",
        StaticFiles(directory=STATIC_DIR / "hospital", html=True),
        name="hospital-dashboard",
    )
    return app


app = create_app()
