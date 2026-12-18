from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request
from starlette.responses import HTMLResponse

WEB_ROOT = Path(__file__).resolve().parent / "web"


def create_app() -> FastAPI:
    app = FastAPI(title="hf-pull")
    templates = Jinja2Templates(directory=str(WEB_ROOT / "templates"))
    app.mount(
        "/vendor",
        StaticFiles(directory=str(WEB_ROOT / "vendor")),
        name="vendor",
    )
    app.mount(
        "/static",
        StaticFiles(directory=str(WEB_ROOT / "static")),
        name="static",
    )

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        # Starlette: TemplateResponse(request, name, context=None)
        return templates.TemplateResponse(request, "index.html")

    return app
