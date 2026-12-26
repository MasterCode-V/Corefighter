"""Paragraph-level similarity checking against the published corpus."""
from __future__ import annotations

import statistics
import uuid
from typing import Any, Iterable, List, Optional

from sqlalchemy import select

from app.core.config import settings
from app.integrations.openai_client import openai_client
from app.models import (
    Article,
    ArticleVersion,
    CorpusEmbedding,
    Purchase,
    PublishedCorpus,
    SimilarityResult,
    Store,
)
from app.services import text_utils
from app.services.article_template import effective_products

METHOD_VERSION = "paragraph_chunk_v2"
SEMANTIC_WEIGHT = 0.7
TEXT_WEIGHT = 0.3
TOP_K = 5
TEXT_COMPARE_TOP = 3
MIN_PARAGRAPH_CHARS = 24
LEGACY_ADMIN_EMAIL = "admin@corefighter.local"


def get_config() -> dict[str, Any]:
    return {
        "method": METHOD_VERSION,
        "embedding_model": settings.OPENAI_EMBEDDING_MODEL,
        "embedding_dimensions": settings.OPENAI_EMBEDDING_DIM,
        "threshold": settings.SIMILARITY_THRESHOLD,
        "threshold_note": "Scores below this value pass (lower = less similar).",
        "formula": f"{SEMANTIC_WEIGHT} × semantic + {TEXT_WEIGHT} × text",
        "semantic": {
            "description": "Per-paragraph embedding vs corpus chunks; article score = average of paragraph bests.",
            "distance": "pgvector cosine distance",
            "corpus_chunking": "paragraph-first, then max 900 chars with 120 char overlap",
        },
        "text": {
            "description": "RapidFuzz token_set_ratio on normalized paragraphs vs top corpus entries.",
            "aggregation": "max across compared paragraph pairs",
        },
        "excluded_from_comparison": [
            "HTML tags and attributes",
            "phone numbers, LINE URLs, dial CTAs",
            "store addresses and パワトレ定型フッター",
            "【買取速報】テンプレ行",
            "product name, manufacturer, model number, store name (per purchase)",
            "title, introduction, excerpt (body-only comparison)",
        ],
        "comparison_scope": "ArticleVersion.body (AI-written variable paragraphs only)",
        "high_similarity_paragraphs": (
            "Paragraphs scoring >= threshold are listed in repeated_sections "
            "and can be regenerated individually."
        ),
    }


def collect_remove_terms(purchase: Optional[Purchase], store: Optional[Store]) -> List[str]:
    terms: List[str] = []
    if store and store.name:
        terms.append(store.name)
    if purchase:
        cfg_label = (purchase.extra_info or {}).get("store_label", "")
        if cfg_label:
            terms.append(str(cfg_label))
        for product in effective_products(purchase):
            for key in ("manufacturer", "product_name", "model_number", "category"):
                value = (product.get(key) or "").strip()
                if value:
                    terms.append(value)
        for legacy in (purchase.manufacturer, purchase.product_name, purchase.model_number):
            if legacy:
                terms.append(legacy)
    return list(dict.fromkeys(t for t in terms if t))


def _build_chunk_plan(body_html: str, remove_terms: Iterable[str]) -> tuple[list[str], list[int]]:
    """Return (embedding_chunks, chunk_to_paragraph_index)."""
    raw_paragraphs = text_utils.extract_body_paragraphs(body_html)
    chunks: list[str] = []
    chunk_to_para: list[int] = []
    for para_idx, raw in enumerate(raw_paragraphs):
        if len(text_utils.strip_html(raw)) < MIN_PARAGRAPH_CHARS:
            continue
        normalized = text_utils.normalize(raw, remove_terms)
        for piece in text_utils.paragraph_chunks([normalized]):
            chunks.append(piece)
            chunk_to_para.append(para_idx)
    return chunks, chunk_to_para


async def _semantic_hits_batch(
    db,
    query_vectors: List[List[float]],
    *,
    exclude_article_id: Optional[uuid.UUID],
    top_k: int = TOP_K,
) -> tuple[list[float], list[dict]]:
    """One pgvector query per chunk; return best score per chunk + merged hit list."""
    if not query_vectors:
        return [], []

    per_vector_best: list[float] = []
    aggregate_hits: dict[str, dict] = {}

    for qvec in query_vectors:
        distance = CorpusEmbedding.embedding.cosine_distance(qvec).label("distance")
        stmt = (
            select(
                CorpusEmbedding.corpus_id,
                PublishedCorpus.title,
                PublishedCorpus.wordpress_post_id,
                distance,
            )
            .join(PublishedCorpus, PublishedCorpus.id == CorpusEmbedding.corpus_id)
            .order_by(distance)
            .limit(top_k)
        )
        if exclude_article_id:
            stmt = stmt.where(
                (PublishedCorpus.article_id.is_(None))
                | (PublishedCorpus.article_id != exclude_article_id)
            )
        rows = (await db.execute(stmt)).all()
        if not rows:
            per_vector_best.append(0.0)
            continue
        best = max(text_utils.cosine_to_percentage(float(dist)) for *_rest, dist in rows)
        per_vector_best.append(best)
        for corpus_id, title, wp_post_id, dist in rows:
            score = text_utils.cosine_to_percentage(float(dist))
            key = str(corpus_id)
            prev = aggregate_hits.get(key)
            if prev is None or score > prev["score"]:
                aggregate_hits[key] = {
                    "corpus_id": key,
                    "wordpress_post_id": wp_post_id,
                    "title": title,
                    "score": round(score, 4),
                }

    most_similar = sorted(aggregate_hits.values(), key=lambda x: x["score"], reverse=True)[:TOP_K]
    return per_vector_best, most_similar


def _corpus_paragraph_norms(corpus: PublishedCorpus, remove_terms: Iterable[str]) -> list[str]:
    paragraphs = text_utils.extract_body_paragraphs(corpus.content)
    if paragraphs:
        return [text_utils.normalize(p, remove_terms) for p in paragraphs]
    fallback = corpus.normalized_content or text_utils.normalize(corpus.content, remove_terms)
    return [fallback] if fallback else []


async def find_similar_for_prompt(
    db,
    purchase: Purchase,
    store: Optional[Store],
    *,
    exclude_article_id: Optional[uuid.UUID] = None,
    top_n: int = 3,
) -> List[dict]:
    remove_terms = collect_remove_terms(purchase, store)
    seed_parts = [
        purchase.category,
        purchase.product_name,
        purchase.manufacturer,
        purchase.model_number,
        store.name if store else None,
    ]
    for product in effective_products(purchase):
        seed_parts.extend([product.get("category"), product.get("product_name"), product.get("manufacturer")])
    seed = text_utils.normalize(" ".join(p for p in seed_parts if p), remove_terms)
    if not seed:
        return []

    vectors = await openai_client.embed([seed[:2000]])
    if not vectors:
        return []

    _, hits = await _semantic_hits_batch(db, vectors, exclude_article_id=exclude_article_id, top_k=top_n)
    if not hits:
        return []

    corpus_ids = [h["corpus_id"] for h in hits]
    corpus_rows = (
        await db.execute(select(PublishedCorpus).where(PublishedCorpus.id.in_(corpus_ids)))
    ).scalars().all()
    by_id = {str(c.id): c for c in corpus_rows}

    results: List[dict] = []
    for hit in hits:
        corpus = by_id.get(hit["corpus_id"])
        if not corpus:
            continue
        preview = " ".join(text_utils.extract_body_paragraphs(corpus.content)[:2])[:280]
        results.append(
            {
                "title": corpus.title,
                "score": hit["score"],
                "preview": preview,
                "note": "構成・表現の重複を避け、事実は今回の買取データのみを使うこと。",
            }
        )
    return results


async def compute_similarity(
    db,
    *,
    article: Article,
    version: ArticleVersion,
    purchase: Optional[Purchase],
    store: Optional[Store],
) -> dict[str, Any]:
    remove_terms = collect_remove_terms(purchase, store)
    body_html = version.body or ""
    raw_paragraphs = text_utils.extract_body_paragraphs(body_html)
    comparison_text = text_utils.normalize("\n".join(raw_paragraphs), remove_terms)
    chunks, chunk_to_para = _build_chunk_plan(body_html, remove_terms)

    semantic_score = 0.0
    text_score = 0.0
    most_similar: list[dict] = []
    repeated_sections: list[dict] = []
    high_paragraphs: list[dict] = []
    para_semantic: dict[int, float] = {}

    if chunks:
        vectors = await openai_client.embed(chunks)
        per_chunk_scores, most_similar = await _semantic_hits_batch(
            db, vectors, exclude_article_id=article.id
        )
        if per_chunk_scores:
            semantic_score = round(statistics.mean(per_chunk_scores), 4)
        for chunk_idx, para_idx in enumerate(chunk_to_para):
            score = per_chunk_scores[chunk_idx] if chunk_idx < len(per_chunk_scores) else 0.0
            para_semantic[para_idx] = max(para_semantic.get(para_idx, 0.0), score)

        top_corpus_ids = [m["corpus_id"] for m in most_similar[:TEXT_COMPARE_TOP]]
        corpus_rows: list[PublishedCorpus] = []
        if top_corpus_ids:
            corpus_rows = (
                await db.execute(
                    select(PublishedCorpus).where(PublishedCorpus.id.in_(top_corpus_ids))
                )
            ).scalars().all()
        corpus_norms = {str(c.id): _corpus_paragraph_norms(c, remove_terms) for c in corpus_rows}

        for idx, raw_p in enumerate(raw_paragraphs):
            if len(text_utils.strip_html(raw_p)) < MIN_PARAGRAPH_CHARS:
                continue
            norm_p = text_utils.normalize(raw_p, remove_terms)
            para_text = 0.0
            matched_title = None
            for corpus in corpus_rows:
                for other_norm in corpus_norms.get(str(corpus.id), []):
                    ts = text_utils.text_similarity(norm_p, other_norm)
                    if ts > para_text:
                        para_text = ts
                        matched_title = corpus.title

            para_sem = para_semantic.get(idx, 0.0)
            para_score = round(SEMANTIC_WEIGHT * para_sem + TEXT_WEIGHT * para_text, 4)
            text_score = max(text_score, para_text)

            overlaps: list[str] = []
            plain = text_utils.strip_html(raw_p)
            for corpus in corpus_rows:
                overlaps.extend(text_utils.sentence_overlap(plain, text_utils.strip_html(corpus.content)))
            if overlaps:
                repeated_sections.append(
                    {
                        "paragraph_index": idx,
                        "title": matched_title or (most_similar[0]["title"] if most_similar else ""),
                        "sentences": overlaps[:3],
                    }
                )
            if para_score >= settings.SIMILARITY_THRESHOLD:
                high_paragraphs.append(
                    {
                        "index": idx,
                        "score": para_score,
                        "semantic_score": round(para_sem, 4),
                        "text_score": round(para_text, 4),
                        "preview": plain[:160],
                        "matched_title": matched_title,
                    }
                )

    elif comparison_text:
        vectors = await openai_client.embed([comparison_text[:6000]])
        per_chunk_scores, most_similar = await _semantic_hits_batch(db, vectors, exclude_article_id=article.id)
        if per_chunk_scores:
            semantic_score = round(per_chunk_scores[0], 4)
        if most_similar:
            corpus_rows = (
                await db.execute(
                    select(PublishedCorpus).where(
                        PublishedCorpus.id.in_([m["corpus_id"] for m in most_similar[:TEXT_COMPARE_TOP]])
                    )
                )
            ).scalars().all()
            for corpus in corpus_rows:
                other_norm = corpus.normalized_content or text_utils.normalize(corpus.content, remove_terms)
                text_score = max(text_score, text_utils.text_similarity(comparison_text, other_norm))

    final_score = round(SEMANTIC_WEIGHT * semantic_score + TEXT_WEIGHT * text_score, 4)
    passed = final_score < settings.SIMILARITY_THRESHOLD

    if high_paragraphs:
        repeated_sections.insert(
            0,
            {
                "type": "high_similarity_paragraphs",
                "paragraphs": high_paragraphs,
                "method": METHOD_VERSION,
            },
        )

    return {
        "similarity_score": final_score,
        "semantic_score": round(semantic_score, 4),
        "text_score": round(text_score, 4),
        "passed": passed,
        "most_similar": most_similar,
        "repeated_sections": repeated_sections,
        "comparison_text_length": len(comparison_text),
        "paragraph_count": len(raw_paragraphs),
        "method": METHOD_VERSION,
    }


async def run_similarity_check(
    db,
    *,
    article: Article,
    version: ArticleVersion,
    purchase: Optional[Purchase],
    store: Optional[Store],
) -> SimilarityResult:
    payload = await compute_similarity(
        db, article=article, version=version, purchase=purchase, store=store
    )
    result = SimilarityResult(
        article_id=article.id,
        article_version_id=version.id,
        similarity_score=payload["similarity_score"],
        semantic_score=payload["semantic_score"],
        text_score=payload["text_score"],
        passed=payload["passed"],
        most_similar=payload["most_similar"],
        repeated_sections=payload["repeated_sections"],
    )
    db.add(result)
    version.similarity_score = payload["similarity_score"]
    article.latest_similarity_score = payload["similarity_score"]
    await db.flush()
    return result
