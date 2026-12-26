from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, List

from pydantic import BaseModel, ConfigDict


class SimilarityConfigRead(BaseModel):
    method: str
    embedding_model: str
    embedding_dimensions: int
    threshold: float
    threshold_note: str
    formula: str
    semantic: dict[str, Any]
    text: dict[str, Any]
    excluded_from_comparison: List[str]
    comparison_scope: str
    high_similarity_paragraphs: str


class SimilarityResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    article_id: uuid.UUID
    article_version_id: uuid.UUID
    similarity_score: float
    semantic_score: float
    text_score: float
    passed: bool
    most_similar: List[dict]
    repeated_sections: List[dict]
    created_at: datetime
