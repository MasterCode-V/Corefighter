"""Phase 3 NEWS generator API.

Task 1, construction-property articles: POST /news/runs starts a background
run and returns at once. The run list shows progress; finished drafts are
reviewed/edited here.

Task 2, staff blog from staff photos: POST /news/staff-blog makes an empty
draft, photos are added one request each, and .../staff-blog/generate lets
the AI look at the photos and write the draft in the chosen persona's voice.

Either kind is saved to WordPress (NEWS category) only when staff press
draft / publish.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Optional

from arq.connections import ArqRedis
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import and_, func, or_, select, text

from app.api.v1.purchases import MAX_IMAGE_BYTES, _sniff_image_content_type
from app.core.config import settings
from app.core.deps import CurrentUser, DBSession, get_arq, require_manager
from app.core.storage import storage
from app.enums import (
    JobStatus,
    JobType,
    NewsArticleStatus,
    NewsImageStatus,
    NewsKind,
    NewsRunStatus,
    PropertyHistoryStatus,
    UserRole,
)
from app.models import (
    ConstructionProperty,
    Job,
    NewsArticle,
    NewsPhotoPermission,
    NewsRun,
    Persona,
    Store,
    User,
)
from app.schemas.job import JobCreatedResponse
from app.schemas.news import (
    NewsArticleBrief,
    NewsArticlePage,
    NewsArticleRead,
    NewsArticleUpdate,
    NewsImageSelect,
    NewsPhoto,
    NewsRegenerate,
    NewsRunCounts,
    NewsRunCreate,
    NewsRunDetail,
    NewsRunRead,
    NewsWordpressRequest,
    PhotoPermissionCreate,
    PhotoPermissionRead,
    PropertyCreate,
    PropertyPage,
    PropertyRead,
    StaffBlogCreate,
    StaffBlogGenerate,
    StaffBlogSettings,
    StockSearchState,
    StockSummary,
)
from app.services import (
    article_template,
    job_service,
    news_matching,
    news_photos,
    news_sources,
    news_staff_images,
    news_staff_template,
    news_template,
)

router = APIRouter()
ArqDep = Annotated[ArqRedis, Depends(get_arq)]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _thumb(article: NewsArticle) -> Optional[str]:
    if article.kind == NewsKind.STAFF_BLOG:
        photos = article.photos or []
        return news_staff_template.thumb_url(photos[0]) if photos else None
    image = article.selected_image or {}
    if article.image_status != NewsImageStatus.SELECTED or not image:
        return None
    if image.get("kind") == "upload":
        return storage.public_url(image["storage_key"])
    return image.get("thumb_url") or image.get("url")


def _brief(article: NewsArticle) -> NewsArticleBrief:
    brief = NewsArticleBrief.model_validate(article)
    brief.property_name = (article.facts or {}).get("name") or (
        (article.facts or {}).get("candidate") or {}
    ).get("name", "")
    brief.thumb_url = _thumb(article)
    brief.photo_count = len(article.photos or [])
    return brief


async def _store_cfg(db, store_id: Optional[uuid.UUID]) -> dict:
    store = await db.get(Store, store_id) if store_id else None
    return article_template.resolve_config(store)


async def _read(db, article: NewsArticle) -> NewsArticleRead:
    out = NewsArticleRead.model_validate(article)
    brief = _brief(article)
    out.property_name, out.thumb_url = brief.property_name, brief.thumb_url
    out.photo_count = brief.photo_count
    if article.kind == NewsKind.STAFF_BLOG:
        photos = list(article.photos or [])
        used = set(news_staff_template.used_photo_ids(article.body_html, photos))
        out.photos = [
            NewsPhoto(
                id=photo["id"],
                url=news_staff_template.photo_url(photo),
                thumb_url=news_staff_template.thumb_url(photo),
                filename=photo.get("filename") or "",
                width=photo.get("width"),
                height=photo.get("height"),
                description=photo.get("description") or "",
                in_body=photo["id"] in used,
                html=news_staff_template.photo_block(photo),
            )
            for photo in photos
        ]
        switches = news_staff_template.options(article.facts)
        out.dial_footer, out.featured_photo = switches["dial_footer"], switches["featured_photo"]
        out.preview_html = news_staff_template.assemble(
            news_staff_template.local_body(article.body_html, photos), article.closing_line or "",
            dial_footer=switches["dial_footer"], cfg=await _store_cfg(db, article.store_id),
        )
        return out
    image_block = ""
    if article.image_status == NewsImageStatus.SELECTED and article.selected_image:
        image_block = news_template.image_html(
            article.selected_image, src=_thumb(article), alt=out.property_name
        )
    out.preview_html = news_template.assemble_html(
        article.body_html, day=news_sources.today_jst(), image_block=image_block,
        cfg=await _store_cfg(db, article.store_id),
    )
    return out


async def _get_article(db, article_id: uuid.UUID) -> NewsArticle:
    article = await db.get(NewsArticle, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="NEWS記事が見つかりません")
    return article


def _ensure_editable(article: NewsArticle) -> None:
    if article.status == NewsArticleStatus.GENERATING:
        raise HTTPException(status_code=409, detail="記事を作成中です。完了してから操作してください")
    if article.status == NewsArticleStatus.FAILED:
        raise HTTPException(status_code=400, detail="作成に失敗した記事は編集できません")


def _ensure_construction(article: NewsArticle) -> None:
    """Image search, the single article image and the source-based rewrite
    belong to building articles; a staff blog has its own photos and job."""
    if article.kind == NewsKind.STAFF_BLOG:
        raise HTTPException(status_code=400, detail="この操作はスタッフブログでは使えません")


async def _staff_blog(db, article_id: uuid.UUID, *, lock: bool = False) -> NewsArticle:
    """A staff-blog draft. ``lock``: hold its row until the transaction ends,
    so two requests cannot change its photo list at the same moment."""
    if lock:
        article = await db.get(NewsArticle, article_id, with_for_update=True, populate_existing=True)
    else:
        article = await db.get(NewsArticle, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="NEWS記事が見つかりません")
    if article.kind != NewsKind.STAFF_BLOG:
        raise HTTPException(status_code=400, detail="スタッフブログの記事ではありません")
    return article


async def _active_persona(db, persona_id: uuid.UUID) -> Persona:
    persona = await db.get(Persona, persona_id)
    if persona is None or not persona.is_active:
        raise HTTPException(status_code=400, detail="AI人格が見つかりません")
    return persona


async def _delete_stored(keys: list[str]) -> None:
    for key in keys:
        if not key:
            continue
        try:
            await storage.delete(key)
        except Exception:  # noqa: BLE001 - storage cleanup is best effort
            pass


async def _run_counts(db, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, NewsRunCounts]:
    counts: dict[uuid.UUID, NewsRunCounts] = {rid: NewsRunCounts() for rid in run_ids}
    if not run_ids:
        return counts
    rows = (
        await db.execute(
            select(NewsArticle.run_id, NewsArticle.status, func.count())
            .where(NewsArticle.run_id.in_(run_ids))
            .group_by(NewsArticle.run_id, NewsArticle.status)
        )
    ).all()
    for run_id, art_status, n in rows:
        setattr(counts[run_id], art_status.value.lower(), n)
    return counts


def _check_openai() -> None:
    if not settings.OPENAI_API_KEY or settings.OPENAI_API_KEY.startswith("sk-your"):
        raise HTTPException(status_code=400, detail="OPENAI_API_KEY が設定されていません（.env を確認してください）")


# --------------------------------------------------------------------------
# runs
# --------------------------------------------------------------------------
@router.post("/runs", response_model=NewsRunRead, status_code=status.HTTP_201_CREATED)
async def create_run(db: DBSession, current_user: CurrentUser, arq: ArqDep,
                     body: NewsRunCreate) -> NewsRunRead:
    """Start "research N properties and draft one article each" in the background."""
    _check_openai()
    if body.count > settings.NEWS_MAX_PER_RUN:
        raise HTTPException(status_code=400,
                            detail=f"一度に作成できるのは{settings.NEWS_MAX_PER_RUN}件までです")
    if body.store_id and await db.get(Store, body.store_id) is None:
        raise HTTPException(status_code=400, detail="店舗が見つかりません")
    run = NewsRun(
        kind=NewsKind.CONSTRUCTION,
        status=NewsRunStatus.QUEUED,
        requested_count=body.count,
        store_id=body.store_id,
        created_by=current_user.id,
        params={"note": (body.note or "").strip()} if body.note else {},
        progress={"stage": "queued", "message": "開始を待っています…"},
    )
    db.add(run)
    await db.flush()
    await job_service.create_job(
        db, arq, job_type=JobType.NEWS_RESEARCH, created_by=current_user.id,
        payload={"run_id": str(run.id)}, max_attempts=2,
    )
    await db.refresh(run)
    return NewsRunRead.model_validate(run)


@router.get("/runs", response_model=list[NewsRunRead])
async def list_runs(db: DBSession, current_user: CurrentUser,
                    limit: int = 20, offset: int = 0) -> list[NewsRunRead]:
    runs = (
        await db.execute(
            select(NewsRun).order_by(NewsRun.created_at.desc())
            .limit(min(max(limit, 1), 100)).offset(max(offset, 0))
        )
    ).scalars().all()
    counts = await _run_counts(db, [r.id for r in runs])
    out = []
    for run in runs:
        item = NewsRunRead.model_validate(run)
        item.counts = counts[run.id]
        out.append(item)
    return out


@router.get("/runs/{run_id}", response_model=NewsRunDetail)
async def get_run(db: DBSession, current_user: CurrentUser, run_id: uuid.UUID) -> NewsRunDetail:
    run = await db.get(NewsRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="実行データが見つかりません")
    articles = (
        await db.execute(
            select(NewsArticle).where(NewsArticle.run_id == run_id).order_by(NewsArticle.created_at)
        )
    ).scalars().all()
    # Not model_validate(run): ``articles`` would lazy-load the relationship
    # outside the async context.
    base = NewsRunRead.model_validate(run).model_dump(exclude={"counts"})
    return NewsRunDetail(
        **base,
        counts=(await _run_counts(db, [run.id]))[run.id],
        candidates=list(run.candidates or []),
        articles=[_brief(a) for a in articles],
        usage=await _run_usage(db, run.id),
    )


async def _run_usage(db, run_id: uuid.UUID) -> dict:
    """Tokens and web searches used by the run's jobs (for cost estimates)."""
    results = (
        await db.execute(select(Job.result).where(Job.payload["run_id"].astext == str(run_id)))
    ).scalars().all()
    by_model: dict[str, dict[str, int]] = {}
    searches = 0
    for result in results:
        usage = (result or {}).get("usage") or {}
        searches += int(usage.get("web_searches") or 0)
        for model, row in (usage.get("by_model") or {}).items():
            total = by_model.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "calls": 0})
            for key in total:
                total[key] += int(row.get(key) or 0)
    return {"by_model": by_model, "web_searches": searches}


# --------------------------------------------------------------------------
# articles
# --------------------------------------------------------------------------
@router.get("/articles", response_model=NewsArticlePage)
async def list_articles(
    db: DBSession,
    current_user: CurrentUser,
    status_filter: Optional[NewsArticleStatus] = None,
    run_id: Optional[uuid.UUID] = None,
    keyword: Optional[str] = None,
    kind: Optional[NewsKind] = None,
    limit: int = 30,
    offset: int = 0,
) -> NewsArticlePage:
    stmt = select(NewsArticle)
    if kind:
        stmt = stmt.where(NewsArticle.kind == kind)
    if status_filter:
        stmt = stmt.where(NewsArticle.status == status_filter)
    if run_id:
        stmt = stmt.where(NewsArticle.run_id == run_id)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(NewsArticle.title.ilike(like), NewsArticle.body_html.ilike(like)))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = (
        await db.execute(
            stmt.order_by(NewsArticle.updated_at.desc())
            .limit(min(max(limit, 1), 100)).offset(max(offset, 0))
        )
    ).scalars().all()
    return NewsArticlePage(items=[_brief(a) for a in rows], total=total)


@router.get("/articles/{article_id}", response_model=NewsArticleRead)
async def get_article(db: DBSession, current_user: CurrentUser,
                      article_id: uuid.UUID) -> NewsArticleRead:
    return await _read(db, await _get_article(db, article_id))


@router.put("/articles/{article_id}", response_model=NewsArticleRead)
async def update_article(db: DBSession, current_user: CurrentUser, article_id: uuid.UUID,
                         body: NewsArticleUpdate) -> NewsArticleRead:
    """Save staff edits. Published posts are re-sent with the WordPress buttons."""
    article = await _get_article(db, article_id)
    _ensure_editable(article)
    staff_blog = article.kind == NewsKind.STAFF_BLOG
    if body.title is not None:
        title = body.title.replace("\n", " ").strip()
        # A staff blog has no title until the AI has written it.
        if not title and not (staff_blog and not (article.body_html or "").strip()):
            raise HTTPException(status_code=400, detail="タイトルを入力してください")
        article.title = title
    if staff_blog:
        if body.closing_line is not None:
            article.closing_line = body.closing_line.strip()
        if body.staff_note is not None:
            article.staff_note = body.staff_note.strip()
        if body.persona_id is not None:
            article.persona_id = (await _active_persona(db, body.persona_id)).id
        if body.dial_footer is not None or body.featured_photo is not None:
            facts = dict(article.facts or {})
            if body.dial_footer is not None:
                facts["dial_footer"] = body.dial_footer
            if body.featured_photo is not None:
                facts["featured_photo"] = body.featured_photo
            article.facts = facts  # reassigned so SQLAlchemy sees the JSONB change
    if body.body_html is not None:
        article.body_html = body.body_html
    if body.excerpt is not None:
        article.excerpt = body.excerpt.strip()
    if body.clear_store:
        article.store_id = None
    elif body.store_id is not None:
        if await db.get(Store, body.store_id) is None:
            raise HTTPException(status_code=400, detail="店舗が見つかりません")
        article.store_id = body.store_id
    await db.commit()
    await db.refresh(article)
    return await _read(db, article)


@router.put("/articles/{article_id}/image", response_model=NewsArticleRead)
async def select_image(db: DBSession, current_user: CurrentUser, article_id: uuid.UUID,
                       body: NewsImageSelect) -> NewsArticleRead:
    """Pick a licensed candidate, or clear the image (画像未確定)."""
    article = await _get_article(db, article_id)
    _ensure_construction(article)
    _ensure_editable(article)
    if body.candidate_id is None:
        article.selected_image = None
        article.image_status = NewsImageStatus.UNDECIDED
    else:
        candidate = next(
            (c for c in (article.image_candidates or []) if c.get("id") == body.candidate_id), None
        )
        if candidate is None:
            raise HTTPException(status_code=404, detail="画像候補が見つかりません")
        if news_sources.is_image_blocked(candidate.get("url", "")) or news_sources.is_image_blocked(
            candidate.get("page_url", "")
        ):
            raise HTTPException(status_code=400, detail="このサイトの画像は使用できません")
        if candidate.get("permitted") and await news_photos.permission_of(db, candidate) is None:
            raise HTTPException(status_code=400, detail="このサイトの写真の使用許可は取り消されています")
        article.selected_image = {"kind": "candidate", **candidate}
        article.image_status = NewsImageStatus.SELECTED
    await db.commit()
    await db.refresh(article)
    return await _read(db, article)


@router.post("/articles/{article_id}/image-search", response_model=NewsArticleRead)
async def research_images(db: DBSession, current_user: CurrentUser,
                          article_id: uuid.UUID) -> NewsArticleRead:
    """Search the licensed image sources again (e.g. after a provider was busy)."""
    article = await _get_article(db, article_id)
    _ensure_construction(article)
    _ensure_editable(article)
    candidates, errors = await news_photos.collect(db, article.facts or {}, article.sources or [])
    if not candidates and errors:
        raise HTTPException(status_code=503, detail="画像検索が混雑しています。時間をおいて再度お試しください")
    article.image_candidates = candidates
    article.facts = {**(article.facts or {}), "image_search_errors": errors}
    await db.commit()
    await db.refresh(article)
    return await _read(db, article)


@router.post("/articles/{article_id}/image-upload", response_model=NewsArticleRead)
async def upload_image(
    db: DBSession,
    current_user: CurrentUser,
    article_id: uuid.UUID,
    file: UploadFile = File(...),
    credit: str = Form(default=""),
) -> NewsArticleRead:
    """Staff photo (e.g. taken at the site). ``credit`` is shown under it."""
    article = await _get_article(db, article_id)
    _ensure_construction(article)
    _ensure_editable(article)
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="画像ファイルが空です")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="画像は15MB以下にしてください")
    content_type = _sniff_image_content_type(data, file.content_type)
    filename = file.filename or "news.jpg"
    key = storage.build_key(f"news/{article.id}", filename if "." in filename else f"{filename}.jpg")
    await storage.upload_bytes(key, data, content_type)
    article.selected_image = {
        "kind": "upload",
        "storage_key": key,
        "content_type": content_type,
        "filename": filename,
        "credit": credit.strip()[:200],
        "title": "スタッフ撮影",
    }
    article.image_status = NewsImageStatus.SELECTED
    await db.commit()
    await db.refresh(article)
    return await _read(db, article)


@router.post("/articles/{article_id}/regenerate", response_model=JobCreatedResponse,
             status_code=status.HTTP_202_ACCEPTED)
async def regenerate_article(db: DBSession, current_user: CurrentUser, arq: ArqDep,
                             article_id: uuid.UUID, body: NewsRegenerate) -> JobCreatedResponse:
    """Rewrite the body from the stored facts (sources re-checked, no new search)."""
    _check_openai()
    article = await _get_article(db, article_id)
    _ensure_construction(article)
    _ensure_editable(article)
    if article.status == NewsArticleStatus.PUBLISHED:
        raise HTTPException(status_code=400, detail="公開済みの記事は再生成できません（本文を直接編集してください）")
    previous = article.status.value
    article.status = NewsArticleStatus.GENERATING
    await db.flush()
    job = await job_service.create_job(
        db, arq, job_type=JobType.NEWS_ARTICLE, created_by=current_user.id,
        payload={
            "run_id": None,
            "news_article_id": str(article.id),
            "mode": "rewrite",
            "previous_status": previous,
            "instruction": (body.instruction or "").strip(),
        },
        max_attempts=2,
    )
    return JobCreatedResponse(job_id=job.id, job_type=job.job_type, status=job.status)


@router.post("/articles/{article_id}/wordpress", response_model=JobCreatedResponse,
             status_code=status.HTTP_202_ACCEPTED)
async def send_to_wordpress(db: DBSession, current_user: CurrentUser, arq: ArqDep,
                            article_id: uuid.UUID, body: NewsWordpressRequest) -> JobCreatedResponse:
    """Save as a WordPress draft (publish=false) or publish to NEWS (publish=true)."""
    article = await _get_article(db, article_id)
    _ensure_editable(article)
    if not (article.title or "").strip() or not (article.body_html or "").strip():
        raise HTTPException(status_code=400, detail="タイトルと本文を入力してください")
    job = await job_service.create_job(
        db, arq, job_type=JobType.NEWS_WORDPRESS, created_by=current_user.id,
        payload={"news_article_id": str(article.id), "publish": body.publish},
    )
    return JobCreatedResponse(job_id=job.id, job_type=job.job_type, status=job.status)


@router.delete("/articles/{article_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_article(db: DBSession, current_user: CurrentUser, article_id: uuid.UUID) -> None:
    """Delete a draft. Its property stays in the history (release it there)."""
    article = await _get_article(db, article_id)
    if article.status == NewsArticleStatus.GENERATING:
        raise HTTPException(status_code=409, detail="作成中の記事は削除できません")
    if article.status == NewsArticleStatus.PUBLISHED and current_user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="公開済みの記事を削除できるのは管理者のみです")
    image = article.selected_image or {}
    stored = [image["storage_key"]] if image.get("kind") == "upload" and image.get("storage_key") else []
    for photo in article.photos or []:
        stored += [photo.get("storage_key") or "", photo.get("thumb_key") or ""]
    if article.property_id:
        prop = await db.get(ConstructionProperty, article.property_id)
        if prop is not None and prop.first_article_id == article.id:
            prop.first_article_id = None
    await db.delete(article)
    await db.commit()
    await _delete_stored(stored)


# --------------------------------------------------------------------------
# staff blog (articles written from staff photos)
# --------------------------------------------------------------------------
@router.get("/staff-blog/settings", response_model=StaffBlogSettings)
async def staff_blog_settings(current_user: CurrentUser) -> StaffBlogSettings:
    return StaffBlogSettings(
        max_photos=settings.NEWS_STAFF_BLOG_MAX_PHOTOS,
        max_photo_mb=MAX_IMAGE_BYTES // (1024 * 1024),
        closing_default=news_staff_template.default_closing(),
        dial_footer=settings.NEWS_STAFF_BLOG_DIAL_FOOTER,
        featured_photo=settings.NEWS_STAFF_BLOG_FEATURED_PHOTO,
    )


@router.post("/staff-blog", response_model=NewsArticleRead, status_code=status.HTTP_201_CREATED)
async def create_staff_blog(db: DBSession, current_user: CurrentUser,
                            body: StaffBlogCreate) -> NewsArticleRead:
    """An empty staff-blog draft. Photos are added next, then the AI writes it."""
    persona_id = (await _active_persona(db, body.persona_id)).id if body.persona_id else None
    if body.store_id and await db.get(Store, body.store_id) is None:
        raise HTTPException(status_code=400, detail="店舗が見つかりません")
    article = NewsArticle(
        kind=NewsKind.STAFF_BLOG,
        status=NewsArticleStatus.DRAFT,
        store_id=body.store_id,
        persona_id=persona_id,
        created_by=current_user.id,
        title="",
        body_html="",
        excerpt="",
        staff_note=body.note.strip(),
        closing_line="",
        photos=[],
        facts={},
        sources=[],
        copy_check={},
        image_candidates=[],
    )
    db.add(article)
    await db.commit()
    await db.refresh(article)
    return await _read(db, article)


@router.post("/articles/{article_id}/photos", response_model=NewsArticleRead)
async def add_staff_photo(db: DBSession, current_user: CurrentUser, article_id: uuid.UUID,
                          file: UploadFile = File(...)) -> NewsArticleRead:
    """Add one staff photo (one request per photo: the upload limit is per request).

    The photo is stored upright, without its metadata (a phone photo says
    where it was taken) and scaled down.
    """
    limit = settings.NEWS_STAFF_BLOG_MAX_PHOTOS
    too_many = HTTPException(status_code=400, detail=f"写真は{limit}枚までです")
    article = await _staff_blog(db, article_id)
    _ensure_editable(article)
    if len(article.photos or []) >= limit:
        raise too_many
    await db.commit()  # nothing to save: do not keep a transaction open during the upload

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="画像ファイルが空です")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="画像は15MB以下にしてください")
    try:
        photo = await asyncio.to_thread(news_staff_images.normalize, data)
    except news_staff_images.PhotoError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    key = storage.build_key(f"news/{article_id}", f"photo.{photo.ext}")
    thumb_key = f"{key.rsplit('.', 1)[0]}_t.jpg"
    await storage.upload_bytes(key, photo.data, photo.content_type)
    await storage.upload_bytes(thumb_key, photo.thumb, "image/jpeg")

    # Checked again with the row locked: another upload may have finished meanwhile.
    try:
        article = await _staff_blog(db, article_id, lock=True)
        _ensure_editable(article)
        photos = list(article.photos or [])
        if len(photos) >= limit:
            raise too_many
    except HTTPException:
        await db.rollback()
        await _delete_stored([key, thumb_key])
        raise
    photos.append({
        "id": uuid.uuid4().hex[:12],
        "storage_key": key,
        "thumb_key": thumb_key,
        "content_type": photo.content_type,
        "filename": (file.filename or "")[:200],
        "width": photo.width,
        "height": photo.height,
        "size": len(photo.data),
        "description": "",
        "alt": "",
    })
    article.photos = photos  # reassigned so SQLAlchemy sees the JSONB change
    await db.commit()
    await db.refresh(article)
    return await _read(db, article)


@router.delete("/articles/{article_id}/photos/{photo_id}", response_model=NewsArticleRead)
async def delete_staff_photo(db: DBSession, current_user: CurrentUser, article_id: uuid.UUID,
                             photo_id: str) -> NewsArticleRead:
    """Remove a photo from the draft and from its body."""
    article = await _staff_blog(db, article_id, lock=True)
    _ensure_editable(article)
    photos = list(article.photos or [])
    photo = next((p for p in photos if p.get("id") == photo_id), None)
    if photo is None:
        raise HTTPException(status_code=404, detail="写真が見つかりません")
    article.photos = [p for p in photos if p.get("id") != photo_id]
    article.body_html = news_staff_template.remove_photo(article.body_html or "", photo)
    await db.commit()
    await db.refresh(article)
    await _delete_stored([photo.get("storage_key") or "", photo.get("thumb_key") or ""])
    return await _read(db, article)


@router.post("/articles/{article_id}/staff-blog/generate", response_model=JobCreatedResponse,
             status_code=status.HTTP_202_ACCEPTED)
async def generate_staff_blog(db: DBSession, current_user: CurrentUser, arq: ArqDep,
                              article_id: uuid.UUID, body: StaffBlogGenerate) -> JobCreatedResponse:
    """Let the AI look at the photos and write (or write again) the draft."""
    _check_openai()
    article = await _staff_blog(db, article_id, lock=True)
    _ensure_editable(article)
    if article.status == NewsArticleStatus.PUBLISHED:
        raise HTTPException(status_code=400, detail="公開済みの記事は再作成できません（本文を直接編集してください）")
    if not article.photos:
        raise HTTPException(status_code=400, detail="写真を1枚以上追加してください")
    if body.persona_id is not None:
        article.persona_id = (await _active_persona(db, body.persona_id)).id
    if body.note is not None:
        article.staff_note = body.note.strip()
    previous = article.status.value
    article.status = NewsArticleStatus.GENERATING
    article.error = None
    await db.flush()
    job = await job_service.create_job(
        db, arq, job_type=JobType.NEWS_STAFF_BLOG, created_by=current_user.id,
        payload={
            "news_article_id": str(article.id),
            "previous_status": previous,
            "instruction": (body.instruction or "").strip(),
        },
        max_attempts=2,
    )
    return JobCreatedResponse(job_id=job.id, job_type=job.job_type, status=job.status)


# --------------------------------------------------------------------------
# photo permissions (sites that allowed us to use their photos)
# --------------------------------------------------------------------------
@router.get("/photo-permissions", response_model=list[PhotoPermissionRead])
async def list_photo_permissions(db: DBSession, current_user: CurrentUser) -> list[PhotoPermissionRead]:
    rows = (await db.execute(
        select(NewsPhotoPermission).order_by(NewsPhotoPermission.granted_on.desc()))).scalars().all()
    return [PhotoPermissionRead.model_validate(r) for r in rows]


@router.post("/photo-permissions", response_model=PhotoPermissionRead, status_code=status.HTTP_201_CREATED)
async def save_photo_permission(
    db: DBSession,
    body: PhotoPermissionCreate,
    current_user: Annotated[User, Depends(require_manager)],
) -> PhotoPermissionRead:
    """Record a permission the owner gave (a site already listed is updated)."""
    try:
        domain = news_photos.site_domain(body.site)
    except news_photos.PhotoPermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    credit, granted_by = body.credit.strip(), body.granted_by.strip()
    if not credit or not granted_by:
        raise HTTPException(status_code=400, detail="表記と、許可をくれた方を入力してください")
    if body.granted_on > news_sources.today_jst():
        raise HTTPException(status_code=400, detail="許可日が未来の日付です")
    row = await db.scalar(select(NewsPhotoPermission).where(NewsPhotoPermission.domain == domain))
    if row is None:
        row = NewsPhotoPermission(domain=domain)
        db.add(row)
    row.site_name = body.site_name.strip()
    row.credit, row.granted_by, row.granted_on = credit, granted_by, body.granted_on
    row.terms = body.terms.strip()
    row.is_active = True
    row.created_by = current_user.id
    await db.commit()
    await db.refresh(row)
    return PhotoPermissionRead.model_validate(row)


@router.post("/photo-permissions/{permission_id}/revoke", response_model=PhotoPermissionRead)
async def revoke_photo_permission(
    db: DBSession,
    permission_id: uuid.UUID,
    current_user: Annotated[User, Depends(require_manager)],
) -> PhotoPermissionRead:
    """Stop using a site's photos. The record stays; published posts are not changed."""
    row = await db.get(NewsPhotoPermission, permission_id)
    if row is None:
        raise HTTPException(status_code=404, detail="登録が見つかりません")
    row.is_active = False
    await db.commit()
    await db.refresh(row)
    return PhotoPermissionRead.model_validate(row)


# --------------------------------------------------------------------------
# property history
# --------------------------------------------------------------------------
@router.get("/properties", response_model=PropertyPage)
async def list_properties(
    db: DBSession,
    current_user: CurrentUser,
    keyword: Optional[str] = None,
    status_filter: Optional[PropertyHistoryStatus] = None,
    limit: int = 50,
    offset: int = 0,
) -> PropertyPage:
    stmt = select(ConstructionProperty)
    if status_filter:
        stmt = stmt.where(ConstructionProperty.status == status_filter)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(
            ConstructionProperty.name.ilike(like),
            ConstructionProperty.address.ilike(like),
            ConstructionProperty.normalized_name.ilike(f"%{news_matching.normalize_name(keyword)}%"),
        ))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = (
        await db.execute(
            stmt.order_by(ConstructionProperty.created_at.desc())
            .limit(min(max(limit, 1), 200)).offset(max(offset, 0))
        )
    ).scalars().all()
    return PropertyPage(items=[PropertyRead.model_validate(r) for r in rows], total=total)


# --------------------------------------------------------------------------
# building stock
# --------------------------------------------------------------------------
_SEARCHING = (JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING)


async def _stock_search_running(db) -> bool:
    # A job "running" for longer than a job can run is dead (its worker was
    # killed); it must not block the button for ever.
    from app.workers.handlers.news import stock_search_active

    return bool(await db.scalar(select(func.count()).select_from(Job).where(stock_search_active())))


@router.get("/stock", response_model=StockSummary)
async def stock_summary(db: DBSession, current_user: CurrentUser) -> StockSummary:
    """How many buildings are waiting, and the state of the search that fills the stock."""
    today = news_sources.today_jst()
    prop = ConstructionProperty
    due = or_(prop.retry_after.is_(None), prop.retry_after <= today)
    rows = (await db.execute(
        select(prop.status, and_(prop.status == PropertyHistoryStatus.LATER, due).label("due"),
               func.count()).group_by(prop.status, "due"))).all()
    counts = {"waiting": 0, "later": 0, "used": 0, "rejected": 0}
    for row_status, is_due, n in rows:
        if row_status == PropertyHistoryStatus.STOCK or is_due:
            counts["waiting"] += n
        elif row_status == PropertyHistoryStatus.LATER:
            counts["later"] += n
        elif row_status == PropertyHistoryStatus.REJECTED:
            counts["rejected"] += n
        elif row_status in (PropertyHistoryStatus.USED, PropertyHistoryStatus.RESERVED):
            counts["used"] += n
    last = (await db.execute(
        select(Job).where(Job.job_type == JobType.NEWS_STOCK, Job.status.notin_(_SEARCHING))
        .order_by(Job.created_at.desc()).limit(1))).scalar_one_or_none()
    result = dict(last.result or {}) if last is not None else {}
    result.pop("log", None)
    return StockSummary(
        **counts,
        minimum=settings.NEWS_STOCK_MIN,
        search=StockSearchState(
            running=await _stock_search_running(db),
            automatic=settings.NEWS_STOCK_MIN > 0,
            last_finished_at=last.finished_at if last is not None else None,
            last_result=result,
            last_error=last.error if last is not None and last.status == JobStatus.FAILED else None,
        ),
    )


@router.post("/stock/search", response_model=JobCreatedResponse, status_code=status.HTTP_202_ACCEPTED)
async def search_stock(
    db: DBSession,
    arq: ArqDep,
    current_user: Annotated[User, Depends(require_manager)],
) -> JobCreatedResponse:
    """Search the web for buildings under construction now and add them to the stock."""
    _check_openai()
    from app.workers.handlers.news import NEWS_HISTORY_LOCK

    # Under the lock, so a double click cannot start two (paid) searches.
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    if await _stock_search_running(db):
        raise HTTPException(status_code=409, detail="物件の検索はすでに実行中です。終わるまでお待ちください")
    job = await job_service.create_job(
        db, arq, job_type=JobType.NEWS_STOCK, created_by=current_user.id,
        payload={"auto": False}, max_attempts=1,
    )
    return JobCreatedResponse(job_id=job.id, job_type=job.job_type, status=job.status)


@router.post("/properties/{property_id}/exclude", response_model=PropertyRead)
async def exclude_property(
    db: DBSession,
    property_id: uuid.UUID,
    current_user: Annotated[User, Depends(require_manager)],
) -> PropertyRead:
    """Take a waiting building out of the stock (it is not searched for again either)."""
    prop = await db.get(ConstructionProperty, property_id)
    if prop is None:
        raise HTTPException(status_code=404, detail="物件が見つかりません")
    if prop.status not in (PropertyHistoryStatus.STOCK, PropertyHistoryStatus.LATER):
        raise HTTPException(status_code=409, detail="ストックで待機中の物件だけ除外できます")
    prop.status = PropertyHistoryStatus.REJECTED
    prop.note = "担当者が除外しました"
    prop.retry_after = None
    await db.commit()
    await db.refresh(prop)
    return PropertyRead.model_validate(prop)


@router.post("/properties/{property_id}/stock", response_model=PropertyRead)
async def return_property_to_stock(
    db: DBSession,
    property_id: uuid.UUID,
    current_user: Annotated[User, Depends(require_manager)],
) -> PropertyRead:
    """Put a building back in the stock so a later run can write about it."""
    prop = await db.get(ConstructionProperty, property_id)
    if prop is None:
        raise HTTPException(status_code=404, detail="物件が見つかりません")
    if prop.status == PropertyHistoryStatus.RESERVED:
        raise HTTPException(status_code=409, detail="記事を作成中の物件は変更できません")
    if not (prop.candidate or {}).get("sources"):
        raise HTTPException(status_code=400,
                            detail="この物件には検索時の情報が保存されていないため、ストックに戻せません")
    drafts = await db.scalar(
        select(func.count()).select_from(NewsArticle).where(
            NewsArticle.property_id == prop.id,
            NewsArticle.status.in_([NewsArticleStatus.GENERATING, NewsArticleStatus.DRAFT])))
    if drafts:
        # Otherwise the next run would write a second draft about it.
        raise HTTPException(status_code=409,
                            detail="この物件の下書きが残っています。下書きを公開または削除してから、ストックに戻してください")
    prop.status = PropertyHistoryStatus.STOCK
    prop.retry_after = None
    prop.note = ""
    # A fresh start: neither earlier draft errors nor what the search once said
    # about the work (着工前) is held against it. The draft job checks the pages.
    prop.candidate = {k: v for k, v in (prop.candidate or {}).items()
                      if k not in ("failures", "construction_status")}
    await db.commit()
    await db.refresh(prop)
    return PropertyRead.model_validate(prop)


@router.post("/properties", response_model=PropertyRead, status_code=status.HTTP_201_CREATED)
async def create_property(db: DBSession, current_user: CurrentUser, body: PropertyCreate) -> PropertyRead:
    """Register a property already covered (e.g. a manual article) so runs skip it."""
    from app.workers.handlers.news import load_history

    key = news_matching.PropertyKey(body.name.strip(), body.address.strip(), body.aliases)
    sure, _maybes = news_matching.find_duplicate(key, await load_history(db))
    if sure:
        raise HTTPException(status_code=409, detail=f"既に履歴にあります：{sure[1]}")
    prop = ConstructionProperty(
        name=body.name.strip(),
        normalized_name=news_matching.normalize_name(body.name),
        address=body.address.strip(),
        normalized_address=news_matching.normalize_address(body.address),
        municipality=body.municipality.strip(),
        aliases=[a.strip() for a in body.aliases if a.strip()],
        official_url=body.official_url.strip(),
        note=body.note.strip(),
        status=PropertyHistoryStatus.USED,
        source="manual",
        created_by=current_user.id,
    )
    db.add(prop)
    await db.commit()
    await db.refresh(prop)
    return PropertyRead.model_validate(prop)


@router.post("/properties/{property_id}/release", response_model=PropertyRead)
async def release_property(
    db: DBSession,
    property_id: uuid.UUID,
    current_user: Annotated[User, Depends(require_manager)],
) -> PropertyRead:
    """Allow a property to be picked again by future runs."""
    prop = await db.get(ConstructionProperty, property_id)
    if prop is None:
        raise HTTPException(status_code=404, detail="履歴が見つかりません")
    if prop.status == PropertyHistoryStatus.RESERVED:
        raise HTTPException(status_code=409, detail="記事を作成中の物件は解除できません")
    if prop.status in (PropertyHistoryStatus.STOCK, PropertyHistoryStatus.LATER):
        raise HTTPException(status_code=409,
                            detail="ストックで待機中の物件は解除できません（外す場合は「対象外にする」を使ってください）")
    prop.status = PropertyHistoryStatus.RELEASED
    await db.commit()
    await db.refresh(prop)
    return PropertyRead.model_validate(prop)


@router.post("/properties/{property_id}/restore", response_model=PropertyRead)
async def restore_property(
    db: DBSession,
    property_id: uuid.UUID,
    current_user: Annotated[User, Depends(require_manager)],
) -> PropertyRead:
    """Undo a release: exclude the property from future runs again."""
    prop = await db.get(ConstructionProperty, property_id)
    if prop is None:
        raise HTTPException(status_code=404, detail="履歴が見つかりません")
    if prop.status != PropertyHistoryStatus.RELEASED:
        raise HTTPException(status_code=409, detail="解除済みの物件だけ「紹介済み」に戻せます")
    prop.status = PropertyHistoryStatus.USED
    await db.commit()
    await db.refresh(prop)
    return PropertyRead.model_validate(prop)
