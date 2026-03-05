from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(title="MIE", version="0.1.0")

    from mie.api.routes import router

    app.include_router(router)
    return app


app = create_app()
