"""Analyze corpus/article pairs and suggest a similarity threshold.

Usage:
  python -m scripts.calibrate_similarity
"""
from __future__ import annotations

import asyncio
import statistics

from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionFactory, engine
from app.core.logging import get_logger
from app.models import PublishedCorpus
from app.services import text_utils

logger = get_logger("calibrate_similarity")


async def calibrate() -> None:
    async with AsyncSessionFactory() as db:
        rows = (
            await db.execute(
                select(PublishedCorpus.title, PublishedCorpus.content, PublishedCorpus.normalized_content)
                .order_by(PublishedCorpus.created_at.desc())
                .limit(200)
            )
        ).all()

    if len(rows) < 2:
        logger.warning("Not enough corpus rows (%s) for calibration.", len(rows))
        return

    scores: list[float] = []
    for i, left in enumerate(rows):
        left_norm = left.normalized_content or text_utils.normalize(left.content)
        left_paras = text_utils.extract_body_paragraphs(left.content)
        for right in rows[i + 1 : i + 6]:
            right_norm = right.normalized_content or text_utils.normalize(right.content)
            text_score = text_utils.text_similarity(left_norm, right_norm)
            para_scores = []
            for lp in left_paras[:4]:
                ln = text_utils.normalize(lp)
                for rp in text_utils.extract_body_paragraphs(right.content)[:4]:
                    para_scores.append(text_utils.text_similarity(ln, text_utils.normalize(rp)))
            para_score = max(para_scores) if para_scores else text_score
            blended = round(0.7 * para_score + 0.3 * text_score, 4)
            scores.append(blended)

    if not scores:
        return

    p50 = statistics.median(scores)
    p75 = statistics.quantiles(scores, n=4)[2]
    p90 = statistics.quantiles(scores, n=10)[8]
    current = settings.SIMILARITY_THRESHOLD

    logger.info("Calibration on %s corpus pair samples", len(scores))
    logger.info("Current threshold: %.2f", current)
    logger.info("Median pair score: %.2f", p50)
    logger.info("75th percentile: %.2f", p75)
    logger.info("90th percentile: %.2f", p90)
    logger.info(
        "Suggested warn threshold (between median and p75): %.2f",
        round((p50 + p75) / 2, 2),
    )


if __name__ == "__main__":
    asyncio.run(calibrate())
