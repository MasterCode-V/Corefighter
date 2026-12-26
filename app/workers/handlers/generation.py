"""Workflows 5, 6 & 8: article generation, validation and regeneration.

Articles follow the buyersbox.co.jp format: a fixed H2 heading + red "thank
you" line, an AI-written casual body, and a fixed footer. The title is built
deterministically from the product fields; only the body comes from the AI.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.enums import (
    ArticleStatus,
    ImageType,
    JobType,
    PurchaseStatus,
    RegenerationScope,
    ValidationOutcome,
)
from app.integrations.openai_client import openai_client
from app.models import Article, ArticleVersion, Job, Purchase
from app.services import article_service, article_template
from app.services.article_template import effective_products
from app.services.prompt_builder import (
    build_buyersbox_system_prompt,
    build_buyersbox_user_prompt,
    scrub_redundant_contrast,
)
from app.services.similarity_service import find_similar_for_prompt
from app.services.validation import validate_article


def _main_image_url(purchase: Purchase) -> str | None:
    if not purchase.images:
        return None
    images = sorted(
        purchase.images,
        key=lambda i: (i.image_type != ImageType.ARTICLE, i.sort_order),
    )
    return images[0].url


async def _generate(db, job: Job, ctx, *, regeneration: bool) -> dict:
    article = await db.get(Article, job.article_id)
    if article is None:
        raise ValueError("記事が見つかりません")
    result = await db.execute(
        select(Purchase)
        .options(selectinload(Purchase.images), selectinload(Purchase.products))
        .where(Purchase.id == article.purchase_id)
    )
    purchase = result.scalar_one_or_none()
    if purchase is None:
        raise ValueError("買取データが見つかりません")

    if not regeneration:
        purchase.status = PurchaseStatus.GENERATION_RUNNING
        await db.commit()

    store, persona, rules = await article_service.load_generation_context(db, purchase)
    cfg = article_template.resolve_config(store)

    scope = None
    instruction = None
    previous_body = None
    target_section = None
    if regeneration:
        scope = RegenerationScope(job.payload.get("scope", RegenerationScope.FULL.value))
        instruction = job.payload.get("instruction")
        target_section = job.payload.get("target_section")
        if article.current_version_id:
            current = await db.get(ArticleVersion, article.current_version_id)
            previous_body = current.body if current else None

    # Pre-generation: surface similar past articles so the model avoids copying them.
    similar_articles: list[dict] = []
    if not regeneration:
        similar_articles = await find_similar_for_prompt(
            db, purchase, store, exclude_article_id=article.id
        )

    # ---- Build prompts (title is deterministic, body is AI-written) ----
    system_prompt = build_buyersbox_system_prompt(cfg, persona)
    user_prompt = build_buyersbox_user_prompt(
        cfg, purchase, rules,
        persona=persona,
        user_instructions=job.payload.get("user_instructions"),
        regeneration_instruction=instruction,
        previous_body=previous_body,
        regeneration_scope=scope if regeneration else None,
        target_section=target_section,
        similar_articles=similar_articles,
    )
    generated = await openai_client.generate_article(system_prompt, user_prompt)
    products = effective_products(purchase)
    primary = products[0] if products else {}
    extra_blob = " ".join(
        " ".join(
            str(x)
            for x in (
                p.get("manufacturer"),
                p.get("product_name"),
                p.get("model_number"),
                p.get("category"),
            )
            if x
        )
        for p in products
    )
    ai_body = scrub_redundant_contrast(
        generated.get("body", ""),
        category=primary.get("category") or purchase.category or "",
        product_name=primary.get("product_name") or purchase.product_name or "",
        extra_text=extra_blob,
    )

    title = article_template.build_title(cfg, purchase)
    heading = article_template.build_heading(cfg)
    product_line = article_template.build_product_line(cfg, purchase)
    rendered_html = article_template.assemble_html(
        cfg,
        heading,
        ai_body,
        main_image_url=_main_image_url(purchase),
        product_line=product_line,
    )

    # Live EXPERIENCE posts tag the store + maker; merge AI tags on top.
    # Location/area tags (札幌市東区 etc.) are stripped.
    tags = article_template.filter_content_tags(
        [
            *article_template.build_default_tags(cfg, purchase),
            *(generated.get("tag_suggestions", []) or []),
        ],
        cfg,
    )

    data = {
        "title": title,
        "introduction": cfg.get("persona_intro", ""),
        "headings": [{"heading": heading, "content": ""}],
        "body": ai_body,                 # variable part only (similarity target)
        "rendered_html": rendered_html,  # full article for WordPress / preview
        "excerpt": article_template.build_excerpt(
            cfg, purchase, ai_excerpt=generated.get("excerpt", ""),
        ),
        "category_suggestion": generated.get("category_suggestion") or purchase.category,
        "tag_suggestions": tags,
    }

    version = await article_service.create_version(
        db, article,
        data=data,
        generated_by_job_id=job.id,
        regeneration_scope=scope.value if scope else None,
        regeneration_instruction=instruction,
    )

    # ---- Validation (workflow 6) ----
    validation = validate_article(version, rules)
    version.validation_outcome = validation["outcome"]
    version.validation_result = validation
    outcome = ValidationOutcome(validation["outcome"])

    if outcome == ValidationOutcome.FAILED:
        # Validation issues are reported on the version; the article itself just
        # stays 下書き so staff can fix it in the editor.
        article.status = ArticleStatus.DRAFT
        purchase.status = PurchaseStatus.ARTICLE_READY
        await db.flush()
        return {"version_no": version.version_no, "validation": validation, "next": "needs_correction"}

    # Validation passed or warning -> start similarity check (workflow 7).
    article.status = ArticleStatus.DRAFT
    purchase.status = PurchaseStatus.ARTICLE_READY
    await db.flush()

    arq = (ctx or {}).get("redis")
    if arq is not None:
        from app.services import job_service
        await job_service.create_job(
            db, arq, job_type=JobType.SIMILARITY_CHECK,
            article_id=article.id, created_by=job.created_by,
        )

    return {
        "version_no": version.version_no,
        "title": title,
        "validation": validation,
        "next": "similarity_check",
    }


async def handle_article_generation(db, job: Job, ctx: dict | None = None) -> dict:
    return await _generate(db, job, ctx, regeneration=False)


async def handle_regeneration(db, job: Job, ctx: dict | None = None) -> dict:
    return await _generate(db, job, ctx, regeneration=True)
