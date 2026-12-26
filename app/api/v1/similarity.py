from __future__ import annotations

from fastapi import APIRouter

from app.core.deps import CurrentUser
from app.schemas.similarity import SimilarityConfigRead
from app.services.similarity_service import get_config

router = APIRouter()


@router.get("/config", response_model=SimilarityConfigRead)
async def similarity_config(_current_user: CurrentUser) -> SimilarityConfigRead:
    """Describe embedding model, formula and comparison scope for operators."""
    return SimilarityConfigRead(**get_config())
