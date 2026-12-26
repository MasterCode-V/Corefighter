"""Resolve related-article cards for preview and WordPress publish."""
from __future__ import annotations

import uuid
from typing import Any, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.enums import ArticleStatus
from app.integrations.wordpress_client import WordPressClient, WordPressError
from app.models import Article


def normalize_related_items(rows: Optional[List[Any]], limit: int = 4) -> List[dict]:
    """Normalize stored / API related rows into plain dicts (max ``limit``)."""
    out: List[dict] = []
    seen_ids: set[int] = set()
    seen_links: set[str] = set()
    for row in rows or []:
        if isinstance(row, dict):
            data = row
        else:
            data = {
                "id": getattr(row, "id", None),
                "article_id": getattr(row, "article_id", None),
                "title": getattr(row, "title", "") or "",
                "link": getattr(row, "link", "") or "",
                "date": getattr(row, "date", "") or "",
                "thumbnail": getattr(row, "thumbnail", None),
                "score": getattr(row, "score", None),
            }
        title = (data.get("title") or "").strip()
        if not title:
            continue
        wp_id = data.get("id")
        try:
            wp_id_int = int(wp_id) if wp_id is not None else None
        except (TypeError, ValueError):
            wp_id_int = None
        link = (data.get("link") or "").strip()
        if wp_id_int and wp_id_int in seen_ids:
            continue
        if link and link in seen_links:
            continue
        if wp_id_int:
            seen_ids.add(wp_id_int)
        if link:
            seen_links.add(link)
        article_id = data.get("article_id")
        out.append(
            {
                "id": wp_id_int,
                "article_id": str(article_id) if article_id else None,
                "title": title,
                "link": link,
                "date": data.get("date") or "",
                "thumbnail": data.get("thumbnail"),
                "score": data.get("score"),
            }
        )
        if len(out) >= limit:
            break
    return out


async def _local_fill(
    db,
    article: Article,
    *,
    limit: int,
    already: List[dict],
) -> List[dict]:
    if limit <= 0:
        return []
    taken_links = {r["link"] for r in already if r.get("link")}
    taken_ids = {r["id"] for r in already if r.get("id")}
    stmt = (
        select(Article)
        .options(selectinload(Article.current_version))
        .where(
            Article.id != article.id,
            Article.status == ArticleStatus.PUBLISHED,
        )
        .order_by(Article.updated_at.desc())
        .limit(limit + 12)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    same = [a for a in rows if a.store_id == article.store_id]
    others = [a for a in rows if a.store_id != article.store_id]
    out: List[dict] = []
    for a in same + others:
        title = (a.current_version.title if a.current_version else "") or ""
        link = a.published_url or ""
        if not title.strip():
            continue
        if link and link in taken_links:
            continue
        if a.wordpress_post_id and a.wordpress_post_id in taken_ids:
            continue
        date = ""
        if a.published_at:
            date = a.published_at.isoformat()
        elif a.updated_at:
            date = a.updated_at.isoformat()
        item = {
            "id": a.wordpress_post_id,
            "article_id": str(a.id),
            "title": title.strip(),
            "link": link,
            "date": date,
            "thumbnail": None,
            "score": None,
        }
        out.append(item)
        if item["link"]:
            taken_links.add(item["link"])
        if item["id"]:
            taken_ids.add(item["id"])
        if len(out) >= limit:
            break
    return out


async def resolve_related_posts(
    db,
    article: Article,
    *,
    client: Optional[WordPressClient] = None,
    limit: int = 4,
    prefer_manual: bool = True,
) -> List[dict]:
    """Build up to ``limit`` related cards for preview / WP inject.

    Starts from manually saved selections (when present), then fills from
    YARPP and recent CORE FIGHTER published articles so WordPress always
    receives a full gallery (typically 4).
    """
    items: List[dict] = []
    if prefer_manual:
        items = normalize_related_items(article.related_posts, limit=limit)

    if len(items) < limit and article.wordpress_post_id and client is not None:
        try:
            raw = await client.get_related_posts(article.wordpress_post_id, limit=limit)
            yarpp = normalize_related_items(client.normalize_related(raw), limit=limit)
        except WordPressError:
            yarpp = []
        for row in yarpp:
            if len(items) >= limit:
                break
            if row.get("id") and any(r.get("id") == row["id"] for r in items):
                continue
            if row.get("link") and any(r.get("link") == row["link"] for r in items):
                continue
            items.append(row)

    if len(items) < limit:
        items.extend(
            await _local_fill(db, article, limit=limit - len(items), already=items)
        )
    return items[:limit]


async def ensure_related_for_publish(
    db,
    article: Article,
    client: WordPressClient,
    *,
    limit: int = 4,
) -> List[dict]:
    """Resolve related cards and persist when we auto-filled gaps."""
    items = await resolve_related_posts(
        db, article, client=client, limit=limit, prefer_manual=True
    )
    current = normalize_related_items(article.related_posts, limit=limit)
    if items and (
        len(current) < limit
        or [c.get("id") for c in current] != [i.get("id") for i in items]
    ):
        # Persist filled list so CF editor and next publish stay in sync.
        article.related_posts = items
    return items
