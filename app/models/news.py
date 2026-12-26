"""Phase 3 NEWS drafts (category NEWS on buyersbox), kept apart from the
EXPERIENCE pipeline: an EXPERIENCE ``Article`` must belong to a purchase,
while a NEWS draft comes from research (Task 1) or staff photos (Task 2).

* ``NewsRun``               one "generate N articles" request, tracked in the
                            background so staff can leave the page.
* ``NewsArticle``           one draft: body, facts, sources (with 確認日),
                            image candidates and WordPress state.
* ``ConstructionProperty``  every building the research has judged: the stock
                            waiting to be written up (STOCK / LATER), those
                            already adopted (USED) and those that cannot be
                            used (REJECTED). Nothing is searched for or checked
                            twice, even when the name is spelled differently.
* ``NewsPhotoPermission``   sites whose owner allowed us to use their photos.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import List, Optional

from sqlalchemy import Boolean, Date, DateTime, Enum as SAEnum, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.enums import (
    NewsArticleStatus,
    NewsImageStatus,
    NewsKind,
    NewsRunStatus,
    PropertyHistoryStatus,
)
from app.models.base import Base, TimestampMixin, UUIDMixin


def _str_enum(enum_cls, name: str) -> SAEnum:
    # VARCHAR-backed so new states never need ALTER TYPE.
    return SAEnum(enum_cls, name=name, native_enum=False, length=32)


class NewsRun(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "news_runs"

    kind: Mapped[NewsKind] = mapped_column(
        _str_enum(NewsKind, "news_kind"), default=NewsKind.CONSTRUCTION, nullable=False
    )
    status: Mapped[NewsRunStatus] = mapped_column(
        _str_enum(NewsRunStatus, "news_run_status"),
        default=NewsRunStatus.QUEUED, nullable=False, index=True,
    )
    requested_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    store_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("stores.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)

    # Free-form request options (e.g. a staff note for the research prompt).
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    # {"stage": str, "message": str} for the run list.
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Every candidate the research step looked at and what happened to it.
    candidates: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    articles: Mapped[List["NewsArticle"]] = relationship(back_populates="run")


class ConstructionProperty(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "construction_properties"

    name: Mapped[str] = mapped_column(String(512), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    address: Mapped[str] = mapped_column(String(512), default="")
    normalized_address: Mapped[str] = mapped_column(String(512), default="", index=True)
    municipality: Mapped[str] = mapped_column(String(128), default="")
    # Other spellings seen for the same property (e.g. （仮称）… / 新築工事).
    aliases: Mapped[list] = mapped_column(JSONB, default=list)
    official_url: Mapped[str] = mapped_column(String(1024), default="")
    status: Mapped[PropertyHistoryStatus] = mapped_column(
        _str_enum(PropertyHistoryStatus, "property_history_status"),
        default=PropertyHistoryStatus.RESERVED, nullable=False, index=True,
    )
    # research | manual | news_post (found already covered on our NEWS)
    source: Mapped[str] = mapped_column(String(32), default="research")
    note: Mapped[str] = mapped_column(Text, default="")
    # Our NEWS post about this building (existing post, or the published draft).
    post_url: Mapped[str] = mapped_column(String(1024), default="", server_default="")
    first_article_id: Mapped[Optional[uuid.UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    # What the search found, kept so the article can be written later without
    # searching again: summary fields, ``sources`` (verified page records) and
    # ``photos`` (pictures of the building on those pages: text and image are a set).
    candidate: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    checked_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)   # sources last verified
    retry_after: Mapped[Optional[date]] = mapped_column(Date, nullable=True)  # LATER: usable from this day


class NewsArticle(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "news_articles"

    run_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("news_runs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[NewsKind] = mapped_column(
        _str_enum(NewsKind, "news_kind"), default=NewsKind.CONSTRUCTION, nullable=False
    )
    status: Mapped[NewsArticleStatus] = mapped_column(
        _str_enum(NewsArticleStatus, "news_article_status"),
        default=NewsArticleStatus.GENERATING, nullable=False, index=True,
    )
    store_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("stores.id", ondelete="SET NULL"), nullable=True
    )
    property_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("construction_properties.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)

    title: Mapped[str] = mapped_column(String(512), default="")
    # Editable part between the fixed greeting and the dial footer (HTML).
    body_html: Mapped[str] = mapped_column(Text, default="")
    excerpt: Mapped[str] = mapped_column(Text, default="")

    # ---- staff blog (kind = STAFF_BLOG) ----
    # The AI persona whose voice the blog is written in.
    persona_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("personas.id", ondelete="SET NULL"), nullable=True
    )
    # Staff photos, in upload order: [{id, storage_key, content_type, filename,
    #   width, height, size, description, wp: {id, url, width, height, site_id}}]
    photos: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # What the photos cannot tell (place, event, names), typed in by staff.
    staff_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Last sentence of the post (「本日も3店舗9時に…」), kept apart from the body so
    # staff can change it for a holiday or different opening hours.
    closing_line: Mapped[str] = mapped_column(Text, default="", server_default="")

    # Confirmed property facts: name, address, structure, floors, units, ...
    facts: Mapped[dict] = mapped_column(JSONB, default=dict)
    # [{url, title, publisher, checked_at, verified, note}]
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    checked_on: Mapped[Optional[date]] = mapped_column(Date, nullable=True)  # 確認日
    # Sentences that closely match a source page (copy check).
    copy_check: Mapped[dict] = mapped_column(JSONB, default=dict)

    image_status: Mapped[NewsImageStatus] = mapped_column(
        _str_enum(NewsImageStatus, "news_image_status"),
        default=NewsImageStatus.UNDECIDED, nullable=False,
    )
    # [{id, url, thumb_url, page_url, title, creator, license, license_url,
    #   license_version, provider, query}]
    image_candidates: Mapped[list] = mapped_column(JSONB, default=list)
    # Chosen image: a candidate copy or a staff upload, plus its credit.
    selected_image: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    wordpress_site_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("wordpress_sites.id", ondelete="SET NULL"), nullable=True
    )
    wordpress_post_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    published_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    run: Mapped[Optional["NewsRun"]] = relationship(back_populates="articles")


class NewsPhotoPermission(UUIDMixin, TimestampMixin, Base):
    """The record of a permission staff obtained; photos of a site are offered
    only while an active row exists. Revoked rows stay as evidence."""

    __tablename__ = "news_photo_permissions"

    domain: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    site_name: Mapped[str] = mapped_column(String(200), default="")
    credit: Mapped[str] = mapped_column(String(200), nullable=False)  # 写真提供：○○
    terms: Mapped[str] = mapped_column(Text, default="")
    granted_by: Mapped[str] = mapped_column(String(200), nullable=False)  # who said yes, and how
    granted_on: Mapped[date] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
