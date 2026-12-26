from __future__ import annotations

import uuid
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.enums import UserRole


class StoreBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class UserBase(BaseModel):
    # Plain str: EmailStr rejects .local (dev) domains as reserved special-use names.
    email: str = Field(min_length=3, max_length=255)
    full_name: str = ""
    role: UserRole = UserRole.STORE_STAFF
    store_id: Optional[uuid.UUID] = None


class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=128)
    # Personas the account may use. Empty = all active personas.
    allowed_persona_ids: List[uuid.UUID] = Field(default_factory=list)
    # Multi-store staff: all assigned stores. Falls back to [store_id] when empty.
    store_ids: List[uuid.UUID] = Field(default_factory=list)


class UserUpdate(BaseModel):
    full_name: Optional[str] = None
    role: Optional[UserRole] = None
    store_id: Optional[uuid.UUID] = None
    store_ids: Optional[List[uuid.UUID]] = None
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    allowed_persona_ids: Optional[List[uuid.UUID]] = None


class PersonaBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class UserRead(UserBase):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    is_active: bool
    created_at: datetime
    allowed_personas: List[PersonaBrief] = Field(default_factory=list)
    allowed_stores: List[StoreBrief] = Field(default_factory=list)
    store_ids: List[uuid.UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def _fill_store_ids(self) -> "UserRead":
        if self.store_ids:
            return self
        ids: list[uuid.UUID] = []
        if self.store_id:
            ids.append(self.store_id)
        for store in self.allowed_stores:
            if store.id not in ids:
                ids.append(store.id)
        self.store_ids = ids
        return self
