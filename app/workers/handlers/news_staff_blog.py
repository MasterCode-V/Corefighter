"""Phase 3 NEWS generator, task 2: the staff blog written from staff photos.

``NEWS_STAFF_BLOG`` (one per press of 作成 / 再作成):

1. look   the vision model writes down what the photos show. The record is
          kept on the draft, so a retry or a later rewrite does not pay for
          the photos again (unless the photos or the staff's note changed);
2. write  the text model writes the blog from that record and the staff's
          note, in the persona's voice and in the persona's kind of article
          (chatty diary, quiet column or flash report);
3. check  the text model lists what the article states that neither the
          record nor the note supports, and a word search finds sentences
          about the photo in place of the dish or the view it shows. One
          rewrite follows; what is still listed after it is shown to staff as
          a warning on the draft.

The excerpt is made of the body's first sentences (no AI text of its own).

The draft then waits for staff: nothing is published automatically. Sending
it to WordPress is the ``NEWS_WORDPRESS`` job, which gets the post's content
from ``wordpress_content`` below.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from openai import BadRequestError

from app.core.logging import get_logger
from app.core.storage import storage
from app.enums import NewsArticleStatus, NewsKind
from app.integrations.openai_client import AIRefused, UsageMeter, openai_client
from app.integrations.wordpress_client import WordPressClient
from app.models import Job, NewsArticle, Persona, WordPressSite
from app.services import news_sources, news_staff_images
from app.services import news_staff_prompts as prompts
from app.services import news_staff_template as template

logger = get_logger("news.staff_blog")

WRITER_TEMPERATURE = 0.75
WRITER_MAX_TOKENS = 2400
CHECK_MAX_TOKENS = 1600  # one row per place, time, person... in the article

NO_PHOTOS = "写真がありません。写真を追加してから作成してください"
PHOTO_REFUSED = "AIがこの写真を解析できませんでした。写真を変えるか、枚数を減らしてお試しください"
PHOTO_UNREADABLE = "AIが写真の内容を読み取れませんでした。写真を変えるか、もう一度お試しください"


class StaffBlogProblem(ValueError):
    """Asking again would not help (no photo, a photo the AI will not read).
    The message is shown to staff on the draft."""


# How a failed job's error reads for staff. First match wins.
_FRIENDLY = (
    (("insufficient_quota", "billing"), "OpenAIの利用枠（残高）が不足しています"),
    (("RateLimitError",), "AIサービスが混み合っています。時間をおいて再度お試しください"),
    (("AuthenticationError", "PermissionDeniedError"), "OpenAIのAPIキーを確認してください"),
    (("APIConnectionError", "APITimeoutError", "ConnectError", "ConnectTimeout", "ReadTimeout",
      "TimeoutError", "InternalServerError"),
     "AIサービスに接続できませんでした。時間をおいて再度お試しください"),
)


def friendly_error(error: Optional[str]) -> str:
    text = (error or "").strip()
    for needles, message in _FRIENDLY:
        if any(needle in text for needle in needles):
            return message
    return text[:300] or "原因不明のエラー"


def _previous_status(job: Job) -> NewsArticleStatus:
    try:
        return NewsArticleStatus(job.payload.get("previous_status") or "DRAFT")
    except ValueError:
        return NewsArticleStatus.DRAFT


async def _load(db, job: Job) -> NewsArticle:
    article_id = job.payload.get("news_article_id")
    article = await db.get(NewsArticle, uuid.UUID(article_id)) if article_id else None
    if article is None:
        raise ValueError("NEWS記事が見つかりません")
    if article.kind != NewsKind.STAFF_BLOG:
        raise ValueError("スタッフブログの記事ではありません")
    return article


# --------------------------------------------------------------------------
# NEWS_STAFF_BLOG
# --------------------------------------------------------------------------
async def handle_news_staff_blog(db, job: Job, ctx: dict | None = None) -> dict:
    article = await _load(db, job)
    if article.status != NewsArticleStatus.GENERATING:
        # Settled already (an earlier attempt wrote the draft or gave it back).
        return {"news_article_id": str(article.id), "skipped": True}
    meter = UsageMeter()
    try:
        result = await _write_draft(db, article, job, meter)
    except StaffBlogProblem as exc:
        article.status = _previous_status(job)
        article.error = str(exc)
        await db.commit()
        return {"news_article_id": str(article.id), "failed": True, "error": str(exc),
                "usage": meter.summary()}
    return {"news_article_id": str(article.id), **result, "usage": meter.summary()}


async def _analysis(db, article: NewsArticle, photos: list[dict], note: str,
                    meter: UsageMeter) -> tuple[dict, bool]:
    """What the photos show: ``(record, reused)``. The same set of photos
    with the same staff note is looked at only once. The note is part of the
    key because the vision model reads it too: after staff correct or remove
    a note, nothing of the old one may live on in the record."""
    facts = dict(article.facts or {})
    ids = [photo["id"] for photo in photos]
    saved = facts.get("analysis") or {}
    if saved.get("photo_ids") == ids and saved.get("photos") and (saved.get("note") or "") == note:
        return saved, True

    images: list[bytes] = []
    for photo in photos:
        data = await storage.download_bytes(photo["storage_key"])
        try:
            images.append(await asyncio.to_thread(news_staff_images.ai_copy, data))
        except news_staff_images.PhotoError as exc:
            name = photo.get("filename") or "写真"
            raise StaffBlogProblem(f"「{name}」を読み込めませんでした。削除して入れ直してください") from exc
    try:
        raw = await openai_client.vision_json(
            prompts.LOOK_SYSTEM, prompts.look_prompt(len(photos), note),
            images, ["image/jpeg"] * len(images), meter=meter)
        analysis = prompts.clean_analysis(raw, ids)
    except AIRefused as exc:
        raise StaffBlogProblem(PHOTO_REFUSED) from exc
    except BadRequestError as exc:
        logger.warning("Staff blog %s: the photos were rejected: %s", article.id, exc)
        raise StaffBlogProblem(PHOTO_REFUSED) from exc
    except prompts.AnswerError as exc:
        raise StaffBlogProblem(PHOTO_UNREADABLE) from exc

    analysis["note"] = note
    for photo, row in zip(photos, analysis["photos"]):
        photo["description"] = row["subject"] or row["description"][:80]
        photo["alt"] = row["alt"] or row["subject"]
    facts["analysis"] = analysis
    article.photos = photos  # reassigned so SQLAlchemy sees the JSONB change
    article.facts = facts
    # Saved at once: if a later step fails, the retry must not pay for the
    # photos a second time.
    await db.commit()
    return analysis, False


async def _ask_writer(system: str, prompt: str, photo_count: int, meter: UsageMeter, *,
                      persona_name: str = "", closing: str = "", opener: str = "") -> dict:
    raw = await openai_client.chat_json(
        system, prompt, temperature=WRITER_TEMPERATURE, max_tokens=WRITER_MAX_TOKENS, meter=meter)
    return prompts.clean_draft(raw, photo_count, greeting_name=persona_name, notice=closing, opener=opener)


async def _check(analysis: dict, note: str, draft: dict, today: date, meter: UsageMeter) -> list[dict]:
    raw = await openai_client.chat_json(
        prompts.CHECK_SYSTEM, prompts.check_prompt(analysis, note, draft, today=today),
        temperature=0.0, max_tokens=CHECK_MAX_TOKENS, meter=meter)
    return prompts.clean_problems(raw, draft, analysis, note)


async def _write_draft(db, article: NewsArticle, job: Job, meter: UsageMeter) -> dict:
    photos = [dict(photo) for photo in (article.photos or [])]
    if not photos:
        raise StaffBlogProblem(NO_PHOTOS)
    persona = await db.get(Persona, article.persona_id) if article.persona_id else None
    note = (article.staff_note or "").strip()
    instruction = (job.payload.get("instruction") or "").strip()
    today = news_sources.today_jst()
    closing = template.default_closing()

    analysis, reused = await _analysis(db, article, photos, note, meter)

    system = prompts.write_system(persona)
    style = prompts.article_type(persona)   # diary, column or flash report
    shape = {"persona_name": (persona.name or "") if persona else "", "closing": closing,
             "opener": prompts.SOKUHOU_OPENER if style == "sokuhou" else ""}
    draft = await _ask_writer(
        system,
        prompts.write_prompt(analysis, note, today=today, closing=closing, instruction=instruction, style=style),
        len(photos), meter, **shape)
    problems = await _check(analysis, note, draft, today, meter)
    about_photo = prompts.photo_talk(draft, analysis, note=note, instruction=instruction)
    short = prompts.too_short(draft, len(photos), style)
    rewrites = 0
    if problems or about_photo or short:
        rewrites = 1
        # The first draft is not kept, so this line is the only way to see later
        # why an article took five AI calls and not three.
        logger.info("Staff blog %s is written again: not in the materials %s; about the photo %s; %d characters%s",
                    article.id, [p["phrase"] for p in problems], about_photo, prompts.body_chars(draft),
                    " (too short)" if short else "")
        try:
            second: Optional[dict] = await _ask_writer(
                system,
                prompts.write_prompt(analysis, note, today=today, closing=closing, instruction=instruction,
                                     previous=draft, problems=problems, about_photo=about_photo, too_short=short,
                                     style=style),
                len(photos), meter, **shape)
        except prompts.AnswerError:
            second = None  # keep the first draft; what was found in it is shown to staff
        if second is not None:
            draft = second
            problems = await _check(analysis, note, draft, today, meter)
            about_photo = prompts.photo_talk(draft, analysis, note=note, instruction=instruction)
    listed = {problem["phrase"] for problem in problems}
    warnings = problems + [{"phrase": sentence, "reason": prompts.PHOTO_TALK_REASON}
                           for sentence in about_photo if sentence not in listed]

    article.title = draft["title"] or f"スタッフブログ（{today.month}/{today.day}）"
    article.body_html = template.build_body(draft["blocks"], photos)
    article.excerpt = draft["excerpt"]  # the body's own first sentences, not a text of the model's
    article.closing_line = prompts.closing_or_default(draft["closing"], closing)
    facts = dict(article.facts or {})
    facts.update({
        "warnings": warnings,
        "hints": analysis.get("unknown") or [],
        "instruction": instruction,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    article.facts = facts
    article.status = _previous_status(job)
    article.error = None
    await db.flush()
    return {"photos": len(photos), "analysis_reused": reused, "rewrites": rewrites,
            "warnings": len(warnings)}


async def on_staff_blog_job_failed(db, job: Job) -> None:
    """Called by the dispatcher when the job has used all its attempts: the
    draft goes back to staff with the reason, photos and note untouched."""
    article_id = job.payload.get("news_article_id")
    article = await db.get(NewsArticle, uuid.UUID(article_id)) if article_id else None
    if article is None or article.status != NewsArticleStatus.GENERATING:
        return
    article.status = _previous_status(job)
    article.error = f"記事の作成に失敗しました：{friendly_error(job.error)}"


# --------------------------------------------------------------------------
# NEWS_WORDPRESS for a staff blog
# --------------------------------------------------------------------------
async def _ensure_wp_photo(db, article: NewsArticle, index: int, site: WordPressSite,
                           client: WordPressClient) -> dict:
    """Upload one photo once per site; later saves reuse the media id."""
    photos = [dict(photo) for photo in (article.photos or [])]
    photo = photos[index]
    cached = photo.get("wp") or {}
    if cached.get("id") and cached.get("site_id") == str(site.id) and cached.get("url"):
        return cached
    data = await storage.download_bytes(photo["storage_key"])
    content_type = photo.get("content_type") or "image/jpeg"
    ext = {"image/png": "png", "image/gif": "gif", "image/webp": "webp"}.get(content_type, "jpg")
    media = await client.upload_media(
        data, f"staff-blog-{str(article.id)[:8]}-{index + 1}.{ext}", content_type)
    info = {**template.media_info(media), "site_id": str(site.id)}
    if not info["url"]:
        raise ValueError("WordPressへの画像アップロードに失敗しました（URLが返りませんでした）")
    photo["wp"] = info
    photos[index] = photo
    article.photos = photos  # reassigned so SQLAlchemy sees the JSONB change
    # Saved at once: if a later step fails, the retry must reuse this upload
    # instead of putting the same picture into the media library again.
    await db.commit()
    return info


async def wordpress_content(db, article: NewsArticle, site: WordPressSite, client: WordPressClient,
                            cfg: dict) -> tuple[str, Optional[int]]:
    """The post's content and, when the draft asks for it, the media id of
    its eye-catch (the first photo in the body). Only photos that are in the
    body are uploaded."""
    used = template.used_photo_ids(article.body_html, list(article.photos or []))
    media: dict[str, dict] = {}
    for index, photo in enumerate(list(article.photos or [])):
        if photo["id"] in used:
            media[photo["id"]] = await _ensure_wp_photo(db, article, index, site, client)
    body = template.render_body(
        article.body_html, list(article.photos or []),
        lambda photo: template.wp_photo_tag(photo, media[photo["id"]]))
    switches = template.options(article.facts)
    content = template.assemble(
        body, article.closing_line, dial_footer=switches["dial_footer"], cfg=cfg)
    featured = media[used[0]]["id"] if switches["featured_photo"] and used else None
    return content, featured
