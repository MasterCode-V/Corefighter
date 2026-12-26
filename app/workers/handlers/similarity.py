"""Workflow 7: similarity-check worker (paragraph-level, body-only)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models import Article, ArticleVersion, Job, Purchase, Store
from app.services.similarity_service import run_similarity_check


async def handle_similarity_check(db, job: Job, ctx: dict | None = None) -> dict:
    article = await db.get(Article, job.article_id)
    if article is None:
        raise ValueError("記事が見つかりません")
    version = await db.get(ArticleVersion, article.current_version_id) if article.current_version_id else None
    if version is None:
        raise ValueError("記事に現行バージョンがありません")

    purchase = (
        await db.execute(
            select(Purchase)
            .options(selectinload(Purchase.products), selectinload(Purchase.images))
            .where(Purchase.id == article.purchase_id)
        )
    ).scalar_one_or_none()
    store = await db.get(Store, article.store_id)

    result = await run_similarity_check(
        db,
        article=article,
        version=version,
        purchase=purchase,
        store=store,
    )
    return {
        "similarity_score": result.similarity_score,
        "semantic_score": result.semantic_score,
        "text_score": result.text_score,
        "passed": result.passed,
        "most_similar": result.most_similar,
        "repeated_sections": result.repeated_sections,
    }
