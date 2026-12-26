from __future__ import annotations

import uuid
from typing import Sequence

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import CurrentUser, DBSession, require_admin
from app.core.security import hash_password
from app.enums import UserRole
from app.models import Persona, Store, User
from app.schemas.user import UserCreate, UserRead, UserUpdate

router = APIRouter()


async def _resolve_personas(db: AsyncSession, persona_ids: Sequence[uuid.UUID]) -> list[Persona]:
    if not persona_ids:
        return []
    result = await db.execute(select(Persona).where(Persona.id.in_(list(persona_ids))))
    personas = list(result.scalars().all())
    missing = set(persona_ids) - {p.id for p in personas}
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不明なAIペルソナです: {', '.join(str(m) for m in missing)}",
        )
    return personas


async def _resolve_stores(db: AsyncSession, store_ids: Sequence[uuid.UUID]) -> list[Store]:
    if not store_ids:
        return []
    # Preserve caller order while deduping.
    ordered: list[uuid.UUID] = []
    for sid in store_ids:
        if sid not in ordered:
            ordered.append(sid)
    result = await db.execute(select(Store).where(Store.id.in_(ordered)))
    found = {s.id: s for s in result.scalars().all()}
    missing = [sid for sid in ordered if sid not in found]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不明な店舗です: {', '.join(str(m) for m in missing)}",
        )
    return [found[sid] for sid in ordered]


def _normalize_store_ids(
    *,
    role: UserRole,
    store_id: uuid.UUID | None,
    store_ids: Sequence[uuid.UUID] | None,
) -> list[uuid.UUID]:
    if role == UserRole.ADMIN:
        return []
    ids = list(store_ids or [])
    if not ids and store_id:
        ids = [store_id]
    if not ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="スタッフ／店舗管理者アカウントには所属店舗を1つ以上指定してください",
        )
    return ids


@router.get("", response_model=list[UserRead], dependencies=[Depends(require_admin)])
async def list_users(db: DBSession) -> list[User]:
    result = await db.execute(select(User).order_by(User.created_at.desc()))
    return list(result.scalars().all())


@router.post("", response_model=UserRead, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_admin)])
async def create_user(db: DBSession, body: UserCreate) -> User:
    exists = await db.execute(select(User).where(User.email == body.email))
    if exists.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="このメールアドレスは既に登録されています")
    store_ids = _normalize_store_ids(
        role=body.role, store_id=body.store_id, store_ids=body.store_ids
    )
    stores = await _resolve_stores(db, store_ids)
    user = User(
        email=body.email,
        full_name=body.full_name,
        role=body.role,
        store_id=stores[0].id if stores else None,
        hashed_password=hash_password(body.password),
    )
    user.allowed_personas = await _resolve_personas(db, body.allowed_persona_ids)
    user.allowed_stores = stores
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


@router.get("/{user_id}", response_model=UserRead, dependencies=[Depends(require_admin)])
async def get_user(db: DBSession, user_id: uuid.UUID) -> User:
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ユーザーが見つかりません")
    return user


@router.patch("/{user_id}", response_model=UserRead, dependencies=[Depends(require_admin)])
async def update_user(db: DBSession, user_id: uuid.UUID, body: UserUpdate) -> User:
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ユーザーが見つかりません")
    data = body.model_dump(exclude_unset=True)
    if "password" in data and data["password"]:
        user.hashed_password = hash_password(data.pop("password"))
    else:
        data.pop("password", None)
    if "allowed_persona_ids" in data:
        persona_ids = data.pop("allowed_persona_ids") or []
        user.allowed_personas = await _resolve_personas(db, persona_ids)

    next_role = data.get("role", user.role)
    if next_role == UserRole.ADMIN:
        data.pop("store_id", None)
        data.pop("store_ids", None)
        user.store_id = None
        user.allowed_stores = []
    elif "store_ids" in data or "store_id" in data:
        raw_ids = data.pop("store_ids", None)
        raw_primary = data.pop("store_id", user.store_id)
        store_ids = _normalize_store_ids(
            role=next_role, store_id=raw_primary, store_ids=raw_ids
        )
        stores = await _resolve_stores(db, store_ids)
        user.store_id = stores[0].id if stores else None
        user.allowed_stores = stores
    else:
        data.pop("store_id", None)
        data.pop("store_ids", None)

    for key, value in data.items():
        setattr(user, key, value)
    await db.commit()
    await db.refresh(user)
    return user


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None,
               dependencies=[Depends(require_admin)])
async def delete_user(db: DBSession, current_user: CurrentUser, user_id: uuid.UUID) -> None:
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ユーザーが見つかりません")
    if user.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ログイン中のアカウントは削除できません",
        )
    await db.delete(user)
    await db.commit()
