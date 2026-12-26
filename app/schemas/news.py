from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.enums import (
    NewsArticleStatus,
    NewsImageStatus,
    NewsKind,
    NewsRunStatus,
    PropertyHistoryStatus,
)


class NewsRunCreate(BaseModel):
    count: int = Field(ge=1, le=20, description="作成する記事数（物件数）")
    store_id: Optional[uuid.UUID] = Field(default=None, description="記事に付ける店舗タグ")
    note: Optional[str] = Field(default=None, max_length=500, description="検索の希望（任意）")


class NewsRunCounts(BaseModel):
    generating: int = 0
    draft: int = 0
    published: int = 0
    failed: int = 0


class NewsRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: NewsKind
    status: NewsRunStatus
    requested_count: int
    store_id: Optional[uuid.UUID]
    created_by: Optional[uuid.UUID]
    params: dict
    progress: dict
    error: Optional[str]
    created_at: datetime
    finished_at: Optional[datetime]
    counts: NewsRunCounts = NewsRunCounts()


class NewsArticleBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: Optional[uuid.UUID]
    kind: NewsKind
    status: NewsArticleStatus
    title: str
    store_id: Optional[uuid.UUID]
    property_id: Optional[uuid.UUID]
    image_status: NewsImageStatus
    checked_on: Optional[date]
    wordpress_post_id: Optional[int]
    published_url: Optional[str]
    error: Optional[str]
    created_at: datetime
    updated_at: datetime
    property_name: str = ""
    thumb_url: Optional[str] = None
    # Staff blog
    persona_id: Optional[uuid.UUID] = None
    photo_count: int = 0


class NewsPhoto(BaseModel):
    """One staff photo of a staff-blog draft, as the editor needs it."""

    id: str
    url: str = ""
    thumb_url: str = ""
    filename: str = ""
    width: Optional[int] = None
    height: Optional[int] = None
    description: str = ""   # what the AI saw in it (one line)
    in_body: bool = False   # shown in the article body right now
    html: str = ""          # the block to put into the body


class NewsRunDetail(NewsRunRead):
    candidates: list[dict] = []
    articles: list[NewsArticleBrief] = []
    # Summed from the run's jobs: {"by_model": {model: {input_tokens, output_tokens, calls}},
    #  "web_searches": n}
    usage: dict = {}


class NewsArticleRead(NewsArticleBrief):
    body_html: str
    excerpt: str
    facts: dict
    sources: list[dict]
    copy_check: dict
    image_candidates: list[dict]
    selected_image: Optional[dict]
    published_at: Optional[datetime]
    preview_html: str = ""
    # Staff blog
    photos: list[NewsPhoto] = Field(default_factory=list)
    staff_note: str = ""
    closing_line: str = ""
    dial_footer: bool = False      # put the dial / LINE block under the closing sentence
    featured_photo: bool = True    # use the first photo in the body as the eye-catch

    @field_validator("photos", mode="before")
    @classmethod
    def _photos_or_empty(cls, value):
        return value or []

    @field_validator("staff_note", "closing_line", mode="before")
    @classmethod
    def _text_or_empty(cls, value):
        return value or ""


class NewsArticlePage(BaseModel):
    items: list[NewsArticleBrief]
    total: int


class NewsArticleUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    body_html: Optional[str] = None
    excerpt: Optional[str] = Field(default=None, max_length=300)
    store_id: Optional[uuid.UUID] = None
    clear_store: bool = False
    # Staff blog only
    closing_line: Optional[str] = Field(default=None, max_length=300)
    staff_note: Optional[str] = Field(default=None, max_length=1000)
    persona_id: Optional[uuid.UUID] = None
    dial_footer: Optional[bool] = None
    featured_photo: Optional[bool] = None


class StaffBlogCreate(BaseModel):
    persona_id: Optional[uuid.UUID] = Field(default=None, description="記事を書くAI人格")
    store_id: Optional[uuid.UUID] = Field(default=None, description="記事に付ける店舗タグ")
    note: str = Field(default="", max_length=1000, description="写真では分からないこと（場所・出来事・人物名など）")


class StaffBlogGenerate(BaseModel):
    instruction: Optional[str] = Field(default=None, max_length=500, description="書き方の希望（任意）")
    persona_id: Optional[uuid.UUID] = None
    note: Optional[str] = Field(default=None, max_length=1000)


class StaffBlogSettings(BaseModel):
    max_photos: int
    max_photo_mb: int
    closing_default: str
    dial_footer: bool
    featured_photo: bool


class NewsImageSelect(BaseModel):
    """``candidate_id`` picks a candidate; null clears the image (画像未確定)."""

    candidate_id: Optional[str] = None


class NewsRegenerate(BaseModel):
    instruction: Optional[str] = Field(default=None, max_length=500)


class NewsWordpressRequest(BaseModel):
    publish: bool = False


class PropertyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    address: str
    municipality: str
    aliases: list[Any]
    official_url: str
    status: PropertyHistoryStatus
    source: str
    note: str
    post_url: str = ""
    first_article_id: Optional[uuid.UUID]
    created_at: datetime
    # Stock details: what the search found (type, summary, completion, sources, photos).
    candidate: dict[str, Any] = Field(default_factory=dict)
    checked_on: Optional[date] = None
    retry_after: Optional[date] = None


class PropertyPage(BaseModel):
    items: list[PropertyRead]
    total: int


class StockSearchState(BaseModel):
    """The search that fills the stock: is one running, and what the last one found."""

    running: bool = False
    automatic: bool = True  # a search starts by itself when few buildings are waiting
    last_finished_at: Optional[datetime] = None
    last_result: dict[str, Any] = Field(default_factory=dict)
    last_error: Optional[str] = None


class StockSummary(BaseModel):
    waiting: int   # can be written up now
    later: int     # work not started yet: back in the stock on their day
    used: int      # article written, or already on our NEWS
    rejected: int  # finished, outside the area, no source page...
    minimum: int   # below this many waiting, a search runs in the background
    search: StockSearchState


class PropertyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    address: str = Field(default="", max_length=300)
    municipality: str = Field(default="", max_length=120)
    aliases: list[str] = Field(default_factory=list)
    official_url: str = Field(default="", max_length=1000)
    note: str = Field(default="", max_length=500)


class PhotoPermissionCreate(BaseModel):
    site: str = Field(min_length=4, max_length=500, description="サイトのURLまたはドメイン")
    site_name: str = Field(default="", max_length=200)
    credit: str = Field(min_length=1, max_length=200, description="写真の下に表示する表記")
    terms: str = Field(default="", max_length=500, description="使用条件")
    granted_by: str = Field(min_length=1, max_length=200, description="許可をくれた方と連絡方法")
    granted_on: date


class PhotoPermissionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    domain: str
    site_name: str
    credit: str
    terms: str
    granted_by: str
    granted_on: date
    is_active: bool
