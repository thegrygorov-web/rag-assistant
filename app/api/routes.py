"""HTTP endpoints for the Dataforest RAG Assistant."""

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings

router = APIRouter()


@router.get("/health")
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:
    """Verify that the backend service is running and configuration loads cleanly."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "env": settings.app_env,
    }
