"""FastAPI application assembly and lifecycle."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from solvex.routes import router
from solvex.storage import init_db

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="SolveX emergency alerts", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    app.mount("/victim", StaticFiles(directory=STATIC_DIR / "victim", html=True), name="victim")
    app.mount(
        "/dashboard",
        StaticFiles(directory=STATIC_DIR / "dashboard", html=True),
        name="dashboard",
    )
    return app


app = create_app()
