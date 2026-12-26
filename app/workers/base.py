"""Core job dispatcher shared by all workers.

`process_job` is the single ARQ task. It loads the DB Job row (source of
truth), transitions its status following the unified flow (workflow 16),
dispatches to the correct handler and manages retries.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionFactory
from app.core.logging import get_logger
from app.enums import JobStatus, JobType, LogLevel
from app.models import Job
from app.workers.logging_service import write_log

logger = get_logger("worker")


async def _get_handler(job_type: JobType):
    # Imported lazily to avoid circular imports at module load.
    from app.workers import handlers

    return {
        JobType.IMAGE_ANALYSIS: handlers.handle_image_analysis,
        JobType.ARTICLE_GENERATION: handlers.handle_article_generation,
        JobType.REGENERATION: handlers.handle_regeneration,
        JobType.SIMILARITY_CHECK: handlers.handle_similarity_check,
        JobType.WORDPRESS_DRAFT: handlers.handle_wordpress_draft,
        JobType.WORDPRESS_UPDATE: handlers.handle_wordpress_update,
        JobType.WORDPRESS_PUBLISH: handlers.handle_wordpress_publish,
        JobType.WORDPRESS_SYNC: handlers.handle_wordpress_sync,
        JobType.WORDPRESS_IMPORT: handlers.handle_wordpress_import,
    }.get(job_type)


def _now() -> datetime:
    return datetime.now(timezone.utc)


OPENAI_CREDIT_EXHAUSTED_MESSAGE = (
    "AI（OpenAI）のAPI利用クレジットの残高が切れています。"
    "OpenAIの請求設定でクレジットを追加してから、再度お試しください。"
)
OPENAI_RATE_LIMIT_MESSAGE = (
    "AI（OpenAI）へのアクセスが一時的に集中しています。"
    "しばらく時間をおいてから、再度お試しください。"
)


def _root_exception(exc: BaseException) -> BaseException:
    """Unwrap tenacity RetryError / exception chains to the original error."""
    seen: set[int] = set()
    current: BaseException = exc
    while id(current) not in seen:
        seen.add(id(current))
        last_attempt = getattr(current, "last_attempt", None)
        if last_attempt is not None:
            try:
                inner = last_attempt.exception()
            except Exception:  # noqa: BLE001
                inner = None
            if inner is not None:
                current = inner
                continue
        if current.__cause__ is not None:
            current = current.__cause__
            continue
        break
    return current


def describe_job_error(exc: BaseException) -> tuple[str, bool]:
    """Return (staff-facing error text, should_retry)."""
    root = _root_exception(exc)
    raw = f"{type(exc).__name__}: {exc}"
    root_text = f"{type(root).__name__} {getattr(root, 'code', '') or ''} {root}"

    if "insufficient_quota" in root_text or "credit_balance_exhausted" in root_text:
        return OPENAI_CREDIT_EXHAUSTED_MESSAGE, False
    if type(root).__name__ == "RateLimitError":
        return OPENAI_RATE_LIMIT_MESSAGE, True
    return raw, True


async def process_job(ctx: dict, job_id: str) -> dict:
    """ARQ entrypoint. `ctx` carries the arq redis pool for re-enqueue."""
    async with AsyncSessionFactory() as db:
        job = await db.get(Job, uuid.UUID(job_id))
        if job is None:
            logger.warning("Job %s not found", job_id)
            return {"status": "not_found"}

        if job.status == JobStatus.CANCELLED:
            logger.info("Job %s cancelled, skipping", job_id)
            return {"status": "cancelled"}

        handler = await _get_handler(job.job_type)
        if handler is None:
            job.status = JobStatus.FAILED
            job.error = f"No handler for job type {job.job_type}"
            await db.commit()
            return {"status": "failed", "error": job.error}

        job.status = JobStatus.RUNNING
        job.attempts += 1
        job.started_at = job.started_at or _now()
        await db.commit()

        try:
            result = await handler(db, job, ctx)
            job.status = JobStatus.COMPLETED
            job.result = result or {}
            job.finished_at = _now()
            await write_log(
                db, level=LogLevel.INFO, category=job.job_type.value,
                message=f"{job.job_type.value} completed",
                article_id=job.article_id, job_id=job.id,
            )
            await db.commit()
            logger.info("Job %s (%s) completed", job_id, job.job_type.value)
            return {"status": "completed", "result": result}

        except Exception as exc:  # noqa: BLE001 - jobs must never crash the worker
            await db.rollback()
            job = await db.get(Job, uuid.UUID(job_id))
            raw_text = f"{type(exc).__name__}: {exc}"
            error_text, retryable = describe_job_error(exc)
            log_text = error_text if error_text == raw_text else f"{error_text} [{raw_text}]"
            logger.exception("Job %s (%s) failed: %s", job_id, job.job_type.value, raw_text)

            if retryable and job.attempts < job.max_attempts:
                job.status = JobStatus.RETRYING
                job.error = error_text
                await write_log(
                    db, level=LogLevel.WARNING, category=job.job_type.value,
                    message=f"Retrying ({job.attempts}/{job.max_attempts}): {log_text}",
                    article_id=job.article_id, job_id=job.id,
                )
                await db.commit()
                arq = ctx.get("redis")
                if arq is not None:
                    await arq.enqueue_job(
                        "process_job", job_id,
                        _defer_by=settings.JOB_RETRY_DELAY_SECONDS,
                    )
                return {"status": "retrying", "attempt": job.attempts}

            job.status = JobStatus.FAILED
            job.error = error_text
            job.finished_at = _now()
            await _on_final_failure(db, job)
            await write_log(
                db, level=LogLevel.ERROR, category=job.job_type.value,
                message=f"Job failed permanently: {log_text}",
                article_id=job.article_id, job_id=job.id,
            )
            await db.commit()
            return {"status": "failed", "error": error_text}


async def _on_final_failure(db: AsyncSession, job: Job) -> None:
    """Apply entity-level failure states.

    A failed WordPress job leaves the article in 下書き so it can simply be
    retried; the failure itself is recorded on the job and in the activity log.
    """
    from app.enums import PurchaseStatus
    from app.models import Purchase

    if job.job_type in {JobType.IMAGE_ANALYSIS, JobType.ARTICLE_GENERATION} and job.purchase_id:
        purchase = await db.get(Purchase, job.purchase_id)
        if purchase:
            purchase.status = PurchaseStatus.FAILED
