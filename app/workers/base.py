"""Core job dispatcher shared by all workers.

`process_job` is the single ARQ task. It loads the DB Job row (source of
truth), transitions its status following the unified flow (workflow 16),
dispatches to the correct handler and manages retries.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionFactory
from app.core.logging import get_logger
from app.enums import JobStatus, JobType, LogLevel
from app.models import Job
from app.workers.logging_service import write_log

logger = get_logger("worker")


def describe_error(exc: BaseException) -> str:
    """The error as staff should read it.

    A call that was retried and still failed arrives wrapped in tenacity's
    ``RetryError``, whose text names no cause; show the real error instead.
    """
    last = getattr(exc, "last_attempt", None)
    if last is not None:
        try:
            cause = last.exception()
        except Exception:  # noqa: BLE001 - not a finished attempt: keep the wrapper
            cause = None
        if cause is not None:
            exc = cause
    return f"{type(exc).__name__}: {exc}"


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
        JobType.NEWS_RESEARCH: handlers.handle_news_research,
        JobType.NEWS_ARTICLE: handlers.handle_news_article,
        JobType.NEWS_WORDPRESS: handlers.handle_news_wordpress,
        JobType.NEWS_STOCK: handlers.handle_news_stock,
        JobType.NEWS_STAFF_BLOG: handlers.handle_news_staff_blog,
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
    raw = describe_error(exc)  # the real error, not the retry wrapper
    root_text = f"{type(root).__name__} {getattr(root, 'code', '') or ''} {root}"

    if "insufficient_quota" in root_text or "credit_balance_exhausted" in root_text:
        return OPENAI_CREDIT_EXHAUSTED_MESSAGE, False
    if type(root).__name__ == "RateLimitError":
        return OPENAI_RATE_LIMIT_MESSAGE, True
    return raw, True


RUNNABLE = (JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RETRYING)

# How long to wait for a job row that is on the queue but not in the database yet.
JOB_ROW_WAIT_SECONDS = 10.0
JOB_ROW_POLL_SECONDS = 0.25


async def _load_job(db: AsyncSession, job_id: str) -> Job | None:
    """The job row, waiting a little if it is not visible yet.

    A job is put on the queue just before the transaction that creates its
    row commits (see ``job_service.create_job``), so a free worker can receive
    the id first. Giving up at once would drop the job for good: the row
    would stay QUEUED and its run would wait forever.
    """
    waited = 0.0
    while True:
        job = await db.get(Job, uuid.UUID(job_id))
        if job is not None:
            if waited:
                logger.info("Job %s became visible after %.2fs", job_id, waited)
            return job
        if waited >= JOB_ROW_WAIT_SECONDS:
            return None
        await db.rollback()  # end this read so the next one sees new commits
        await asyncio.sleep(JOB_ROW_POLL_SECONDS)
        waited += JOB_ROW_POLL_SECONDS


async def process_job(ctx: dict, job_id: str) -> dict:
    """ARQ entrypoint. `ctx` carries the arq redis pool for re-enqueue."""
    async with AsyncSessionFactory() as db:
        job = await _load_job(db, job_id)
        if job is None:
            logger.warning("Job %s not found", job_id)
            return {"status": "not_found"}

        if job.status == JobStatus.CANCELLED:
            logger.info("Job %s cancelled, skipping", job_id)
            return {"status": "cancelled"}

        if job.status not in RUNNABLE:
            # Running or finished already: a second delivery must not run it again.
            logger.info("Job %s is %s, skipping this delivery", job_id, job.status.value)
            return {"status": "skipped"}

        handler = await _get_handler(job.job_type)
        if handler is None:
            job.status = JobStatus.FAILED
            job.error = f"No handler for job type {job.job_type}"
            await db.commit()
            return {"status": "failed", "error": job.error}

        # Take the job in one statement: when the same id is delivered twice
        # at the same moment, only one delivery gets to run it.
        claimed = await db.scalar(
            update(Job)
            .where(Job.id == job.id, Job.status.in_(RUNNABLE))
            .values(status=JobStatus.RUNNING, attempts=Job.attempts + 1,
                    started_at=func.coalesce(Job.started_at, _now()))
            .returning(Job.id)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        if claimed is None:
            logger.info("Job %s was taken by another delivery, skipping", job_id)
            return {"status": "skipped"}
        await db.refresh(job)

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

        except asyncio.CancelledError:
            # arq cancels a job at its time limit and when the worker stops
            # (deploy, restart) and never runs it again. Settle the row now, or
            # it would stay RUNNING and its run or draft would wait forever.
            logger.warning("Job %s was interrupted (time limit or worker stopping)", job_id)
            await asyncio.shield(settle_interrupted(job_id, ctx.get("redis")))
            raise

        except Exception as exc:  # noqa: BLE001 - jobs must never crash the worker
            await db.rollback()
            job = await db.get(Job, uuid.UUID(job_id))
            raw_text = f"{type(exc).__name__}: {exc}"
            error_text, retryable = describe_job_error(exc)
            log_text = error_text if error_text == raw_text else f"{error_text} [{raw_text}]"
            logger.exception("Job %s (%s) failed: %s", job_id, job.job_type.value, raw_text)
            return await _settle_failure(
                db, job, error_text, ctx.get("redis"), retryable=retryable, log_text=log_text)


INTERRUPTED_ERROR = "処理が中断されました（制限時間を超えたか、ワーカーが再起動されました）"


async def _settle_failure(db: AsyncSession, job: Job, error_text: str, arq, *,
                          retryable: bool = True, log_text: str | None = None) -> dict:
    """After a failed attempt: queue the next one, or record the final failure."""
    job_id = str(job.id)
    log_text = log_text or error_text
    if retryable and job.attempts < job.max_attempts:
        job.status = JobStatus.RETRYING
        job.error = error_text
        await write_log(
            db, level=LogLevel.WARNING, category=job.job_type.value,
            message=f"Retrying ({job.attempts}/{job.max_attempts}): {log_text}",
            article_id=job.article_id, job_id=job.id,
        )
        await db.commit()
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


async def settle_interrupted(job_id: str, arq) -> dict:
    """Settle a job whose task died while its row says RUNNING.

    Uses its own session: the one the job was using may be in the middle of
    a statement.
    """
    async with AsyncSessionFactory() as db:
        job = await db.get(Job, uuid.UUID(job_id))
        if job is None or job.status != JobStatus.RUNNING:
            return {"status": "skipped"}
        try:
            return await _settle_failure(db, job, INTERRUPTED_ERROR, arq)
        except Exception:  # noqa: BLE001 - the sweep tries again later
            logger.exception("Could not settle interrupted job %s", job_id)
            return {"status": "error"}


# The sweep below only touches the NEWS jobs: a run or a draft that waits for
# a job nobody will ever run is stuck for good (no screen can restart it).
SWEPT_JOB_TYPES = (JobType.NEWS_RESEARCH, JobType.NEWS_ARTICLE, JobType.NEWS_STOCK, JobType.NEWS_WORDPRESS,
                   JobType.NEWS_STAFF_BLOG)
STALE_RUNNING_SECONDS = 15 * 60  # longer than the worker's job time limit (600 s)
STALE_QUEUED_SECONDS = 30 * 60   # longer than any healthy wait in the queue


async def sweep_stale_jobs(arq) -> dict:
    """Recover NEWS jobs that nothing is going to run.

    * RUNNING for longer than a job may run: its worker was killed (power
      loss, out of memory) before it could settle the row.
    * Waiting for a long time: the queue lost it (Redis restarted or wiped).

    Runs at worker start and every few minutes. Returns the counts.
    """
    now = _now()
    async with AsyncSessionFactory() as db:
        dead = (await db.execute(
            select(Job.id).where(
                Job.job_type.in_(SWEPT_JOB_TYPES), Job.status == JobStatus.RUNNING,
                Job.updated_at < now - timedelta(seconds=STALE_RUNNING_SECONDS)))).scalars().all()
        lost = (await db.execute(
            select(Job).where(
                Job.job_type.in_(SWEPT_JOB_TYPES),
                Job.status.in_((JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RETRYING)),
                Job.updated_at < now - timedelta(seconds=STALE_QUEUED_SECONDS)))).scalars().all()
        requeued = 0
        for job in lost:
            job.updated_at = now  # not again until another full wait has passed
            await db.commit()
            if arq is not None:
                await arq.enqueue_job("process_job", str(job.id))
                requeued += 1
    for job_id in dead:
        await settle_interrupted(str(job_id), arq)
    if dead or requeued:
        logger.warning("Job sweep: settled %s dead job(s), re-queued %s lost job(s)", len(dead), requeued)
    return {"dead": len(dead), "requeued": requeued}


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

    if job.job_type in {JobType.NEWS_RESEARCH, JobType.NEWS_ARTICLE, JobType.NEWS_WORDPRESS}:
        from app.workers.handlers.news import on_news_job_failed

        await on_news_job_failed(db, job)

    if job.job_type == JobType.NEWS_STAFF_BLOG:
        from app.workers.handlers.news_staff_blog import on_staff_blog_job_failed

        await on_staff_blog_job_failed(db, job)
