"""FastAPI application entry point."""

from pathlib import Path  # Зручна робота зі шляхами до папок і файлів

from fastapi import FastAPI  # Основний веб-фреймворк
from fastapi.middleware.cors import CORSMiddleware  # Дозволяє віджету звертатися до API з інших доменів/портів
from fastapi.responses import FileResponse  # Віддає HTML-сторінку тестування віджета напряму
from fastapi.staticfiles import StaticFiles  # Віддає статичні файли (CSS та JS) з папки app/static

from app.api.routes import router as api_router  # Маршрути API (/health, /chat, /sessions)
from app.config import get_settings  # Налаштування з .env

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    application = FastAPI(title=settings.app_name)

    # Дозволяємо CORS-запити (корисно, якщо віджет відкрито на окремому тестовому домені або порту).
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(api_router)

    # Підключаємо роздачу статичних файлів (widget.css, widget.js) за адресою /static/...
    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    def widget_demo_page() -> FileResponse:
        """Serve the standalone test HTML page with the floating Dataforest chat widget."""
        return FileResponse(STATIC_DIR / "index.html")

    return application


app = create_app()
