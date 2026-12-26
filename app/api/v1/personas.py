from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_, select

from app.core.deps import CurrentUser, DBSession, accessible_store_ids, require_manager
from app.enums import UserRole
from app.models import Persona
from app.schemas.persona import PersonaCreate, PersonaRead, PersonaUpdate

router = APIRouter()


@router.get("", response_model=list[PersonaRead])
async def list_personas(
    db: DBSession, current_user: CurrentUser, include_inactive: bool = False
) -> list[Persona]:
    stmt = select(Persona)
    if not include_inactive:
        stmt = stmt.where(Persona.is_active.is_(True))
    if current_user.role != UserRole.ADMIN:
        allowed_stores = accessible_store_ids(current_user) or set()
        if allowed_stores:
            stmt = stmt.where(
                or_(Persona.store_id.is_(None), Persona.store_id.in_(allowed_stores))
            )
        # An explicit allowlist on the account narrows this further.
        allowed = [p.id for p in current_user.allowed_personas]
        if allowed:
            stmt = stmt.where(Persona.id.in_(allowed))
    result = await db.execute(stmt.order_by(Persona.created_at))
    return list(result.scalars().all())


@router.post("", response_model=PersonaRead, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_manager)])
async def create_persona(db: DBSession, body: PersonaCreate) -> Persona:
    persona = Persona(**body.model_dump())
    db.add(persona)
    await db.commit()
    await db.refresh(persona)
    return persona


@router.get("/{persona_id}", response_model=PersonaRead)
async def get_persona(db: DBSession, persona_id: uuid.UUID) -> Persona:
    persona = await db.get(Persona, persona_id)
    if not persona:
        raise HTTPException(status_code=404, detail="AIペルソナが見つかりません")
    return persona


@router.patch("/{persona_id}", response_model=PersonaRead,
              dependencies=[Depends(require_manager)])
async def update_persona(db: DBSession, persona_id: uuid.UUID, body: PersonaUpdate) -> Persona:
    persona = await db.get(Persona, persona_id)
    if not persona:
        raise HTTPException(status_code=404, detail="AIペルソナが見つかりません")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(persona, key, value)
    await db.commit()
    await db.refresh(persona)
    return persona


@router.delete("/{persona_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None,
               dependencies=[Depends(require_manager)])
async def delete_persona(db: DBSession, persona_id: uuid.UUID) -> None:
    persona = await db.get(Persona, persona_id)
    if not persona:
        raise HTTPException(status_code=404, detail="AIペルソナが見つかりません")
    await db.delete(persona)
    await db.commit()
