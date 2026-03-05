from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from mie.logging import setup_logging
from mie.settings import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging("api", json_output=settings.log_json)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="MIE", version="0.1.0", lifespan=lifespan)

    from mie.api.routes import router

    app.include_router(router)
    return app


app = create_app()
