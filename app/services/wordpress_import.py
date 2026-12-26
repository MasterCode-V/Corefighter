"""Import published WordPress EXPERIENCE posts back into CF articles.

Used after a history wipe so the article list / dashboard can show posts that
still exist on buyersbox. Creates stub Purchase + Article + ArticleVersion
rows (product fields are best-effort from title/categories/tags).
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

import httpx
from dateutil import parser as date_parser
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import decrypt_secret
from app.core.storage import storage
from app.enums import ArticleStatus, ImageType, PurchaseStatus
from app.integrations.wordpress_client import WordPressClient
from app.models import (
    Article,
    ArticleVersion,
    Purchase,
    PurchaseImage,
    PurchaseProduct,
    Store,
    User,
    WordPressSite,
)
from app.services import text_utils
from app.services.wordpress_categories import EXPERIENCE_CATEGORY_ID, WORDPRESS_CATEGORIES

logger = get_logger("wordpress_import")

_CATEGORY_BY_ID = {row["id"]: row["name"] for row in WORDPRESS_CATEGORIES}


def _client(site: WordPressSite) -> WordPressClient:
    return WordPressClient(site.base_url, site.username, decrypt_secret(site.encrypted_app_password))


def _parse_wp_datetime(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = date_parser.parse(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _plain_title(post: dict) -> str:
    title = post.get("title") or {}
    if isinstance(title, dict):
        return text_utils.strip_html(title.get("rendered") or "").strip()
    return text_utils.strip_html(str(title or "")).strip()


def _html_content(post: dict) -> str:
    content = post.get("content") or {}
    if isinstance(content, dict):
        return (content.get("rendered") or "").strip()
    return str(content or "").strip()


def _store_tag_candidates(store: Store) -> set[str]:
    cfg = store.article_config or {}
    label = (cfg.get("label") or "").strip()
    names = {store.name.strip(), (store.code or "").strip()}
    if label:
        names.add(label)
        names.add(label if label.endswith("店") else f"{label}店")
    m = re.search(r"([\w一-龥ァ-ヶー]+店)$", store.name or "")
    if m:
        names.add(m.group(1))
    return {n for n in names if n}


def _build_store_index(stores: list[Store]) -> list[tuple[Store, set[str]]]:
    indexed: list[tuple[Store, set[str]]] = []
    for store in stores:
        tags = {t.lower() for t in _store_tag_candidates(store)}
        indexed.append((store, tags))
    indexed.sort(key=lambda item: -max((len(t) for t in item[1]), default=0))
    return indexed


def _resolve_store(
    *,
    tag_names: list[str],
    store_index: list[tuple[Store, set[str]]],
    fallback: Store,
    title: str,
) -> Store:
    haystacks = [*(t.lower() for t in tag_names), title.lower()]
    for store, candidates in store_index:
        for cand in candidates:
            if any(cand in h or h == cand for h in haystacks):
                return store
    return fallback


def _guess_category(category_ids: list[int]) -> str:
    for cid in category_ids:
        name = _CATEGORY_BY_ID.get(cid)
        if name and name not in {"EXPERIENCE", "NEWS", "その他"}:
            return name
    return ""


def _guess_product_name(title: str) -> str:
    t = title.strip()
    t = re.sub(r"^【[^】]*】", "", t).strip()
    t = re.sub(r"(を)?買取(しました|しました！|しました。|！|。)?$", "", t).strip()
    t = re.sub(r"(の)?買取実績$", "", t).strip()
    return t[:512] or title[:512]


async def _load_tag_map(client: WordPressClient) -> dict[int, str]:
    """Fetch tag id→name map (paginated)."""
    mapping: dict[int, str] = {}
    page = 1
    while page <= 20:
        try:
            rows = await client._request(  # noqa: SLF001
                "GET", f"/tags?per_page=100&page={page}&hide_empty=false"
            )
        except Exception:  # pragma: no cover
            break
        if not rows:
            break
        for row in rows:
            tid = row.get("id")
            name = row.get("name")
            if tid is not None and name:
                mapping[int(tid)] = str(name)
        if len(rows) < 100:
            break
        page += 1
    return mapping


def _tag_names_for(tag_map: dict[int, str], tag_ids: list[int]) -> list[str]:
    return [tag_map[tid] for tid in tag_ids if tid in tag_map]


async def _download_featured_image(
    db: AsyncSession,
    *,
    client: WordPressClient,
    purchase: Purchase,
    post: dict,
) -> Optional[PurchaseImage]:
    media_id = post.get("featured_media") or 0
    if not media_id:
        return None
    media = await client.get_media(int(media_id))
    if not media:
        return None
    source_url = media.get("source_url")
    if not source_url:
        return None
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
            resp = await http.get(source_url)
            resp.raise_for_status()
            data = resp.content
            content_type = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
    except Exception:
        logger.warning("Featured media download failed for WP #%s", post.get("id"), exc_info=True)
        return None

    path = urlparse(source_url).path
    filename = path.rsplit("/", 1)[-1] or f"wp-{media_id}.jpg"
    key = storage.build_key(f"purchases/{purchase.id}", filename)
    url = await storage.upload_bytes(key, data, content_type)
    image = PurchaseImage(
        purchase_id=purchase.id,
        image_type=ImageType.ARTICLE,
        storage_key=key,
        url=url,
        filename=filename,
        content_type=content_type,
        size=len(data),
        sort_order=0,
        wordpress_media_id=int(media_id),
    )
    db.add(image)
    return image


async def import_wordpress_articles(
    db: AsyncSession,
    *,
    created_by: Optional[uuid.UUID] = None,
    wordpress_site_id: Optional[uuid.UUID] = None,
    download_images: bool = True,
    sync_corpus: bool = True,
    max_posts: Optional[int] = None,
    only_corefighter_author: bool = True,
    include_drafts: bool = True,
) -> dict:
    """Pull EXPERIENCE posts from WP and recreate CF article rows.

    By default only imports posts authored by the WordPress Application
    Password user (corefighter-api), including published and draft posts.
    """
    sites_stmt = select(WordPressSite).where(WordPressSite.is_active.is_(True))
    if wordpress_site_id:
        sites_stmt = sites_stmt.where(WordPressSite.id == wordpress_site_id)
    sites = list((await db.execute(sites_stmt)).scalars().all())
    if not sites:
        raise ValueError("有効なWordPress接続がありません")

    # Same buyersbox URL is registered per store — fetch posts only once.
    by_url: dict[str, WordPressSite] = {}
    for site in sites:
        by_url.setdefault(site.base_url.rstrip("/"), site)
    fetch_sites = list(by_url.values())

    stores = list(
        (await db.execute(select(Store).where(Store.is_active.is_(True)).order_by(Store.sort_order)))
        .scalars()
        .all()
    )
    if not stores:
        raise ValueError("店舗がありません")
    store_index = _build_store_index(stores)
    store_by_id = {s.id: s for s in stores}

    if created_by is None:
        admin = (
            await db.execute(select(User).where(User.is_active.is_(True)).limit(1))
        ).scalar_one_or_none()
        created_by = admin.id if admin else None

    existing_ids = set(
        (
            await db.execute(
                select(Article.wordpress_post_id).where(Article.wordpress_post_id.is_not(None))
            )
        )
        .scalars()
        .all()
    )

    imported = 0
    skipped = 0
    failed = 0
    details: list[dict] = []
    author_id: Optional[int] = None
    author_slug: Optional[str] = None

    for site in fetch_sites:
        client = _client(site)
        fallback_store = store_by_id.get(site.store_id) or stores[0]
        tag_map = await _load_tag_map(client)
        if only_corefighter_author:
            me = await client._request("GET", "/users/me")  # noqa: SLF001
            author_id = int(me["id"])
            author_slug = str(me.get("slug") or me.get("name") or "corefighter-api")
            logger.info(
                "Importing only WP author id=%s slug=%s",
                author_id,
                author_slug,
            )
        page = 1
        use_author_name = False
        if only_corefighter_author and author_slug:
            # Probe whether author_name filter works (buyersbox rejects author=<id>).
            try:
                probe, _ = await client.list_posts(
                    status="publish",
                    page=1,
                    per_page=1,
                    categories=[EXPERIENCE_CATEGORY_ID],
                    author_name=author_slug,
                )
                use_author_name = True
                logger.info("Using author_name=%s filter (%s probe rows)", author_slug, len(probe))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "author_name filter unavailable (%s); will scan EXPERIENCE and filter by author id",
                    exc,
                )
        wp_statuses = ["publish"]
        if include_drafts:
            wp_statuses.append("draft")
        for wp_status in wp_statuses:
            page = 1
            while True:
                posts, total_pages = await client.list_posts(
                    status=wp_status,
                    page=page,
                    per_page=50,
                    categories=[EXPERIENCE_CATEGORY_ID] if wp_status == "publish" else None,
                    author_name=author_slug if use_author_name else None,
                )
                for post in posts:
                    if only_corefighter_author and author_id is not None:
                        if int(post.get("author") or 0) != author_id:
                            skipped += 1
                            continue
                    # Drafts may omit EXPERIENCE in the editor; keep CF drafts anyway.
                    if (
                        wp_status == "publish"
                        and EXPERIENCE_CATEGORY_ID not in (post.get("categories") or [])
                    ):
                        skipped += 1
                        continue
                    if max_posts is not None and imported >= max_posts:
                        await db.commit()
                        return {
                            "imported": imported,
                            "skipped": skipped,
                            "failed": failed,
                            "author_id": author_id,
                            "details": details,
                        }
                    wp_id = int(post.get("id") or 0)
                    if not wp_id:
                        continue
                    if wp_id in existing_ids:
                        skipped += 1
                        continue
                    try:
                        title = _plain_title(post)
                        html = _html_content(post)
                        body = text_utils.strip_html(html)
                        published_at = _parse_wp_datetime(post.get("date_gmt") or post.get("date"))
                        category_ids = [int(c) for c in (post.get("categories") or []) if c]
                        tag_ids = [int(t) for t in (post.get("tags") or []) if t]
                        tag_names = _tag_names_for(tag_map, tag_ids)
                        store = _resolve_store(
                            tag_names=tag_names,
                            store_index=store_index,
                            fallback=fallback_store,
                            title=title,
                        )
                        product_name = _guess_product_name(title)
                        category = _guess_category(category_ids)
                        article_status = (
                            ArticleStatus.PUBLISHED
                            if wp_status == "publish"
                            else ArticleStatus.DRAFT
                        )

                        purchase = Purchase(
                            store_id=store.id,
                            created_by=created_by,
                            status=PurchaseStatus.ARTICLE_READY,
                            purchase_method="店頭",
                            quantity=1,
                            quantity_unit="点",
                            product_name=product_name,
                            category=category or None,
                            manufacturer=None,
                            manual_notes="WordPressから再取り込み",
                            extra_info={
                                "imported_from_wordpress": True,
                                "wordpress_post_id": wp_id,
                                "wordpress_tags": tag_names,
                                "wordpress_author_id": post.get("author"),
                                "wordpress_status": wp_status,
                            },
                            ai_extraction={},
                        )
                        if published_at:
                            purchase.created_at = published_at
                            purchase.updated_at = published_at
                        db.add(purchase)
                        await db.flush()

                        db.add(
                            PurchaseProduct(
                                purchase_id=purchase.id,
                                sort_order=0,
                                product_name=product_name,
                                category=category or None,
                                quantity=1,
                                quantity_unit="点",
                            )
                        )

                        matched_site = next(
                            (
                                s
                                for s in sites
                                if s.store_id == store.id
                                and s.base_url.rstrip("/") == site.base_url.rstrip("/")
                            ),
                            site,
                        )

                        article = Article(
                            purchase_id=purchase.id,
                            store_id=store.id,
                            status=article_status,
                            wordpress_site_id=matched_site.id,
                            wordpress_post_id=wp_id,
                            published_url=post.get("link") if wp_status == "publish" else None,
                            published_at=published_at if wp_status == "publish" else None,
                            related_posts=[],
                        )
                        if published_at:
                            article.created_at = published_at
                            article.updated_at = published_at
                        db.add(article)
                        await db.flush()

                        version = ArticleVersion(
                            article_id=article.id,
                            version_no=1,
                            title=title,
                            body=body,
                            rendered_html=html,
                            excerpt="",
                            category_suggestion=category or None,
                            tag_suggestions=tag_names,
                            is_manual_edit=True,
                            regeneration_scope="WORDPRESS_IMPORT",
                        )
                        if published_at:
                            version.created_at = published_at
                            version.updated_at = published_at
                        db.add(version)
                        await db.flush()
                        article.current_version_id = version.id

                        if download_images:
                            await _download_featured_image(
                                db, client=client, purchase=purchase, post=post
                            )

                        if sync_corpus and wp_status == "publish":
                            from app.workers.handlers.wordpress import _upsert_corpus_entry

                            await _upsert_corpus_entry(
                                db,
                                matched_site,
                                wordpress_post_id=wp_id,
                                article_id=article.id,
                                title=title,
                                content=body,
                                published_at=published_at,
                            )

                        await db.commit()
                        existing_ids.add(wp_id)
                        imported += 1
                        details.append(
                            {
                                "wordpress_post_id": wp_id,
                                "article_id": str(article.id),
                                "store": store.name,
                                "status": article_status.value,
                                "title": title[:80],
                            }
                        )
                        logger.info(
                            "Imported WP #%s (%s) → %s (%s)",
                            wp_id,
                            wp_status,
                            article.id,
                            store.name,
                        )
                    except Exception as exc:  # noqa: BLE001
                        failed += 1
                        logger.exception("Import failed for WP #%s", wp_id)
                        details.append(
                            {
                                "wordpress_post_id": wp_id,
                                "error": f"{type(exc).__name__}: {exc}",
                            }
                        )
                        await db.rollback()
                        continue

                if page >= total_pages:
                    break
                page += 1

    return {
        "imported": imported,
        "skipped": skipped,
        "failed": failed,
        "author_id": author_id,
        "details": details[:100],
    }
