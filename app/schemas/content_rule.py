from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.enums import ContentRuleType


class ContentRuleBase(BaseModel):
    rule_type: ContentRuleType
    value: str = Field(..., min_length=1, max_length=4000)
    note: str = ""
    store_id: Optional[uuid.UUID] = None


class ContentRuleCreate(ContentRuleBase):
    pass


class ContentRuleUpdate(BaseModel):
    value: Optional[str] = Field(None, min_length=1, max_length=4000)
    note: Optional[str] = None
    is_active: Optional[bool] = None


class ContentRuleRead(ContentRuleBase):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    is_active: bool
    created_at: datetime
