"""Phase 3 NEWS generator, Task 1: articles about buildings under construction.

Jobs:

* ``NEWS_STOCK``     fills the building stock: web-searches for buildings under
  construction in 道央, drops ones already known (name/address matching + an
  AI tie-break), verifies each candidate's source pages server-side and saves
  every building it judged. Only those whose pages show that work has begun
  and is not finished (``news_status``) wait in the stock, together with the
  pictures found on their pages. Buildings not started yet come back later;
  the rest are kept with the reason (finished, outside 道央, no source,
  already on our NEWS) so no later search looks at them again. Queued by the
  button on the stock screen, and automatically when few buildings are waiting.
* ``NEWS_RESEARCH``  (one per run) takes N buildings from the stock at random
  and queues one ``NEWS_ARTICLE`` job per building. Only when the stock is
  short (or staff gave a note) it searches first, with the same code as
  ``NEWS_STOCK``. When a draft fails (its sources vanished, the building turns
  out to be finished or covered already) another building takes its place.
* ``NEWS_ARTICLE``   researches one property in depth, re-verifies sources,
  checks again that it is under construction, compares numeric facts with the
  fetched pages, looks for licensed image candidates, writes the draft and
  runs a copy check against the sources.
  ``mode="rewrite"`` re-writes from the stored facts without new research.
* ``NEWS_WORDPRESS`` saves a draft or publishes to the NEWS category (also
  for the staff blog, whose own job lives in ``news_staff_blog.py``).

Nothing is ever published automatically: drafts wait for staff review.
"""
from __future__ import annotations

import asyncio
import re
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import and_, func, or_, select, text

from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import decrypt_secret
from app.core.storage import storage
from app.enums import (
    JobStatus,
    JobType,
    NewsArticleStatus,
    NewsImageStatus,
    NewsKind,
    NewsRunStatus,
    PropertyHistoryStatus,
)
from app.integrations.openai_client import UsageMeter, openai_client
from app.integrations.wordpress_client import WordPressClient
from app.models import ConstructionProperty, Job, NewsArticle, NewsRun, Store, WordPressSite
from app.services import (
    article_template,
    job_service,
    news_area,
    news_existing,
    news_images,
    news_photos,
    news_matching,
    news_prompts,
    news_sources,
    news_status,
    news_template,
    text_utils,
)
from app.services.news_matching import PropertyKey

logger = get_logger("news")

# pg_advisory_xact_lock key: serializes "check history → reserve" across runs.
NEWS_HISTORY_LOCK = 73_510_001
MAX_SEARCH_ROUNDS = 4  # each looks at another CANDIDATE_FOCUSES entry; stops early once enough
# When drafts fail and the stock is empty, search again for the shortfall.
MAX_TOPUPS = 2
MAX_STOCK_PHOTOS = 8
LATER_DAYS = 60          # "not started yet" with no known start month: look again after this
# Why a building cannot be written about now (the run's log shows these words).
FINISHED, NOT_STARTED, NO_END = "竣工済み", "着工前", "竣工時期を確認できず"
MAX_STOCK_FAILURES = 2   # a building whose draft keeps crashing is set aside
ACTIVE_JOB_STATES = (JobStatus.PENDING, JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING)
SEARCH_BUDGET_SECONDS = 300  # no new search round after this: a job may run 600 s at most
STALE_JOB_SECONDS = 30 * 60  # an "active" job this old is dead (the sweep settles it)


class TemporaryProblem(RuntimeError):
    """Something outside failed for now (a page did not load, the AI did not
    answer). It says nothing about the building being written about."""


# How ``job.error`` starts when the failure is not the building's fault: the
# AI service, the network, the database, or the job being cut off.
_OUTSIDE_ERRORS = (
    "TemporaryProblem", "RateLimitError", "APIConnectionError", "APITimeoutError", "APIStatusError",
    "InternalServerError", "AuthenticationError", "PermissionDeniedError", "ConnectError",
    "ConnectTimeout", "ReadTimeout", "ReadError", "PoolTimeout", "RemoteProtocolError", "TimeoutError",
    "ConnectionError", "OSError", "OperationalError", "InterfaceError", "処理が中断されました",
)


def outside_error(error: Optional[str]) -> bool:
    return (error or "").startswith(_OUTSIDE_ERRORS)

# Facts the writer may use, in display order (the UI shows the same keys).
FACT_FIELDS = (
    "name", "address", "municipality", "nearest_station", "access", "building_type",
    "structure", "floors", "basement_floors", "units", "site_area", "total_floor_area",
    "developer", "designer", "contractor", "construction_start", "completion", "opening", "progress",
)
# Facts cross-checked against the text of the verified source pages.
NUMERIC_FACTS = {"floors": "階", "basement_floors": "階", "units": "戸|室|部屋|区画|床"}
AREA_FACTS = {"site_area": "敷地", "total_floor_area": "延"}  # 建築面積 is neither of them


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _s(value, limit: int = 300) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "、".join(str(v) for v in value if v)
    value = str(value).strip()
    return "" if value.lower() == "null" else value[:limit]


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------
async def _load_run(db, job: Job) -> NewsRun:
    run_id = job.payload.get("run_id")
    run = await db.get(NewsRun, uuid.UUID(run_id)) if run_id else None
    if run is None:
        raise ValueError("NEWS生成の実行データが見つかりません")
    return run


async def _load_article(db, job: Job) -> NewsArticle:
    article_id = job.payload.get("news_article_id")
    article = await db.get(NewsArticle, uuid.UUID(article_id)) if article_id else None
    if article is None:
        raise ValueError("NEWS記事が見つかりません")
    return article


async def _progress(db, run: NewsRun, stage: str, message: str) -> None:
    run.progress = {"stage": stage, "message": message}
    await db.commit()


async def load_history(db) -> list[PropertyKey]:
    """Every building already judged (waiting, used or set aside), newest first.

    Only those an admin released are left out, so they can be found again."""
    await db.flush()
    rows = (
        await db.execute(
            select(ConstructionProperty)
            .where(ConstructionProperty.status != PropertyHistoryStatus.RELEASED)
            .order_by(ConstructionProperty.created_at.desc())
        )
    ).scalars().all()
    return [PropertyKey(r.name, r.address or "", list(r.aliases or []), ref=r) for r in rows]


def _evidence(value) -> dict:
    """The sentence the AI points at as proof that work has begun: ``{quote, url}``."""
    value = value if isinstance(value, dict) else {"quote": value}
    return {"quote": _s(value.get("quote"), 300), "url": _s(value.get("url"), 1000)}


def _clean_candidate(item) -> Optional[dict]:
    if not isinstance(item, dict):
        return None
    given = _s(item.get("name"))
    name = news_status.without_kind(given)
    if not name:
        return None
    official = _s(item.get("official_url"), 1000)
    evidence = _evidence(item.get("start_evidence"))
    # Models do not always use the requested key; accept the usual variants.
    raw: list = [evidence["url"], official]  # only the first few are read
    for key in ("source_urls", "sources", "urls", "source_url", "url", "references", "reference_urls"):
        value = item.get(key)
        for entry in value if isinstance(value, list) else [value]:
            raw.append(entry.get("url") if isinstance(entry, dict) else entry)
    urls: list[str] = []
    for url in raw:
        url = _s(url, 1000)
        if url.startswith(("http://", "https://")) and url not in urls:
            urls.append(url)
    return {
        "name": name,
        "aliases": [a for a in (given, *(_s(x) for x in (item.get("aliases") or []))) if a and a != name][:5],
        "address": _s(item.get("address")),
        "municipality": _s(item.get("municipality"), 120),
        "building_type": _s(item.get("building_type"), 120),
        "summary": _s(item.get("summary"), 500),
        "progress": _s(item.get("progress"), 300),
        "construction_start": _s(item.get("construction_start"), 120),
        "completion": _s(item.get("completion"), 120),
        "opening": _s(item.get("opening"), 120),
        "contractor": _s(item.get("contractor"), 120),
        "construction_status": _s(item.get("construction_status"), 40),
        "start_evidence": evidence,
        "official_url": official if official.startswith(("http://", "https://")) else "",
        "source_urls": urls[:6],
    }


def _start_day(start_text: Optional[str], today) -> Optional[date]:
    """First day of a start month that is still ahead, else None."""
    start = news_status.earliest_month(start_text)
    if start and news_status.months_ahead(start, today) > 0:
        return date(start[0], start[1], 1)
    return None


def _verdict(facts: dict, state: news_status.WorkState, today) -> tuple[str, str, Optional[date]]:
    """``(reason, note for staff, day to look again)``; no reason = write about it now."""
    if state.finished:
        return FINISHED, state.finished, None
    start = _start_day(facts.get("construction_start"), today)
    if start:
        return NOT_STARTED, f"まだ着工していません（着工 {facts['construction_start']}）", start
    if not state.started:
        return (NOT_STARTED, "工事が始まっていることを参照元で確認できませんでした",
                today + timedelta(days=LATER_DAYS))
    if not state.end_known:
        return NO_END, "竣工時期を確認できませんでした（完成済みの可能性があります）", None
    return "", "", None


def _key(candidate: dict) -> PropertyKey:
    return PropertyKey(candidate["name"], candidate.get("address", ""),
                       candidate.get("aliases") or [], ref=candidate)


def _summary(key: PropertyKey) -> dict:
    return {"name": key.name, "aliases": list(key.aliases), "address": key.address}


def _log(candidate: dict, outcome: str, reason: str) -> dict:
    sources = [s.get("url") for s in candidate.get("sources", [])] or candidate.get("source_urls", [])
    return {
        "name": candidate.get("name"),
        "address": candidate.get("address"),
        "outcome": outcome,  # adopted | skipped | spare (= saved to the stock)
        "reason": reason,
        "sources": sources[:4],
    }


def _public_candidate(cand: dict) -> dict:
    """Candidate dict without internal ``_`` keys and fetched sources."""
    return {k: v for k, v in cand.items() if not k.startswith("_") and k != "sources"}


async def _ai_same_property(pairs: list[tuple[dict, dict]], meter: UsageMeter) -> list[bool]:
    """Tie-break ambiguous pairs. Unknown answers count as "same" (safe side)."""
    if not pairs:
        return []
    verdict: dict[int, bool] = {}
    try:
        data = await openai_client.chat_json(
            news_prompts.SAME_PROPERTY_SYSTEM,
            news_prompts.same_property_prompt(pairs),
            temperature=0,
            max_tokens=1200,
            meter=meter,
        )
        for row in data.get("results") or []:
            if isinstance(row, dict) and "id" in row:
                verdict[int(row["id"])] = bool(row.get("same"))
    except Exception:  # noqa: BLE001
        logger.warning("Same-property check failed; treating ambiguous pairs as duplicates",
                       exc_info=True)
    return [verdict.get(i, True) for i in range(len(pairs))]


def _citations_for(candidate: dict, citations: list[dict]) -> list[str]:
    """Citation URLs whose title mentions the candidate's name."""
    names = [news_matching.normalize_name(n) for n in [candidate["name"], *candidate.get("aliases", [])]]
    names = [n for n in names if len(n) >= 4]
    out = []
    for cite in citations:
        title = news_matching.normalize_for_search(cite.get("title", ""))
        if any(n in title for n in names):
            out.append(cite["url"])
    return out


async def _arq(ctx: Optional[dict]):
    if ctx and ctx.get("redis") is not None:
        return ctx["redis"]
    from app.core.redis import get_arq_pool

    return await get_arq_pool()


async def _enqueue_article(db, ctx, article: NewsArticle, created_by, **payload) -> None:
    await job_service.create_job(
        db, await _arq(ctx),
        job_type=JobType.NEWS_ARTICLE,
        created_by=created_by,
        payload={
            "run_id": str(article.run_id) if article.run_id else None,
            "news_article_id": str(article.id),
            **payload,
        },
    )


async def finalize_run(db, run_id: Optional[uuid.UUID]) -> None:
    """Close a WRITING run once none of its drafts is still generating."""
    if not run_id:
        return
    await db.flush()
    run = await db.get(NewsRun, run_id)
    if run is None:
        return
    await db.refresh(run)
    # A run closed as PARTIAL / FAILED is looked at again: a replacement draft
    # can finish after another draft's job has already closed the run.
    reopened = run.status in (NewsRunStatus.PARTIAL, NewsRunStatus.FAILED)
    if run.status != NewsRunStatus.WRITING and not reopened:
        return
    rows = (
        await db.execute(
            select(NewsArticle.status, func.count())
            .where(NewsArticle.run_id == run_id)
            .group_by(NewsArticle.status)
        )
    ).all()
    counts = {status: n for status, n in rows}
    if counts.get(NewsArticleStatus.GENERATING):
        return
    produced = counts.get(NewsArticleStatus.DRAFT, 0) + counts.get(NewsArticleStatus.PUBLISHED, 0)
    if produced >= run.requested_count:
        status = NewsRunStatus.COMPLETED
    elif produced:
        status = NewsRunStatus.PARTIAL
    else:
        status = NewsRunStatus.FAILED
    if reopened:
        rank = {NewsRunStatus.FAILED: 0, NewsRunStatus.PARTIAL: 1, NewsRunStatus.COMPLETED: 2}
        if rank[status] <= rank[run.status]:
            return  # nothing new; a closed run only ever moves up
        if status == NewsRunStatus.COMPLETED:
            run.error = None
    run.status = status
    if produced < run.requested_count and not run.error:
        # Show the reason of a draft that failed (e.g. the AI service refused).
        run.error = await db.scalar(
            select(NewsArticle.error).where(
                NewsArticle.run_id == run_id, NewsArticle.status == NewsArticleStatus.FAILED,
                NewsArticle.error.is_not(None)).order_by(NewsArticle.updated_at.desc()).limit(1)
        ) or ("記事を作成できませんでした" if not produced else None)
    run.finished_at = _now()
    run.progress = {"stage": "done", "message": f"{produced}件の下書きを作成しました"}
    await db.commit()


STUCK_RUN_SECONDS = 10 * 60  # an open run this long without a job for it is stuck
STUCK_RUN_ERROR = "処理が中断されました（もう一度お試しください）"


async def close_stuck_runs(db) -> int:
    """Close runs that no job is working on any more. Returns how many.

    Every step of a run hands over to a job; when a hand-over is lost (the
    worker died between saving and queueing, the queue was wiped) the run
    would show 「作成中」 for ever. Its unfinished drafts are failed, their
    buildings go back to the stock, and the run ends with what it has.
    """
    now = _now()
    alive = and_(Job.status.in_(ACTIVE_JOB_STATES),
                 Job.updated_at >= now - timedelta(seconds=STALE_JOB_SECONDS))
    runs = (await db.execute(
        select(NewsRun).where(
            NewsRun.status.in_((NewsRunStatus.QUEUED, NewsRunStatus.RESEARCHING, NewsRunStatus.WRITING)),
            NewsRun.updated_at < now - timedelta(seconds=STUCK_RUN_SECONDS)))).scalars().all()
    closed = 0
    for run in runs:
        busy = await db.scalar(
            select(func.count()).select_from(Job).where(
                Job.job_type.in_((JobType.NEWS_RESEARCH, JobType.NEWS_ARTICLE)), alive,
                Job.payload["run_id"].astext == str(run.id)))
        if busy:
            continue
        await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
        await db.refresh(run)
        if run.status not in (NewsRunStatus.QUEUED, NewsRunStatus.RESEARCHING, NewsRunStatus.WRITING):
            await db.commit()
            continue
        drafts = (await db.execute(
            select(NewsArticle).where(NewsArticle.run_id == run.id,
                                      NewsArticle.status == NewsArticleStatus.GENERATING))).scalars().all()
        run.params = {**(run.params or {}), "topup_pending": 0}
        run.status = NewsRunStatus.WRITING
        run.error = run.error or STUCK_RUN_ERROR
        for article in drafts:
            prop = await db.get(ConstructionProperty, article.property_id) if article.property_id else None
            await _fail_article(db, article, prop, STUCK_RUN_ERROR, count=False)  # commits
        await db.commit()
        await finalize_run(db, run.id)
        logger.warning("Run %s had no job left: closed it (%s unfinished draft(s))", run.id, len(drafts))
        closed += 1
    return closed


# --------------------------------------------------------------------------
# building stock
# --------------------------------------------------------------------------
def _waiting(today):
    """Stock rows a run may take: STOCK, and LATER once its day has come."""
    prop = ConstructionProperty
    return or_(
        prop.status == PropertyHistoryStatus.STOCK,
        and_(prop.status == PropertyHistoryStatus.LATER,
             or_(prop.retry_after.is_(None), prop.retry_after <= today)),
    )


async def stock_count(db, today=None) -> int:
    await db.flush()
    return int(await db.scalar(
        select(func.count()).select_from(ConstructionProperty)
        .where(_waiting(today or news_sources.today_jst()))) or 0)


def _stock_photos(checks) -> list[dict]:
    """Pictures of the building on its verified pages: text and image are a set."""
    photos: list[dict] = []
    seen: set[str] = set()
    for check in checks:
        for photo in check.photo_items:
            url = photo.get("url") or ""
            if not url or url in seen or news_sources.is_image_blocked(url):
                continue
            seen.add(url)
            photos.append({"url": url, "alt": photo.get("alt", ""), "page_url": check.url,
                           "publisher": check.publisher, "no_reuse": check.no_reuse})
    return sorted(photos, key=news_photos.view_rank)[:MAX_STOCK_PHOTOS]


def _new_property(cand: dict, status: PropertyHistoryStatus, *, created_by, today,
                  note: str = "") -> ConstructionProperty:
    waiting = status in (PropertyHistoryStatus.STOCK, PropertyHistoryStatus.LATER)
    return ConstructionProperty(
        name=cand["name"],
        normalized_name=news_matching.normalize_name(cand["name"]),
        address=cand.get("address", ""),
        normalized_address=news_matching.normalize_address(cand.get("address", "")),
        municipality=cand.get("municipality", ""),
        aliases=cand.get("aliases", []),
        official_url=cand.get("official_url", ""),
        status=status,
        source="research",
        note=note,
        created_by=created_by,
        candidate={**_public_candidate(cand), "sources": cand.get("sources", []),
                   "photos": cand.get("photos", [])},
        checked_on=today if waiting else None,
        retry_after=cand.get("_retry_after") if status == PropertyHistoryStatus.LATER else None,
    )


def _may_renew(prop) -> bool:
    """A waiting building nobody has shown to be under construction yet."""
    return isinstance(prop, ConstructionProperty) and (
        prop.status == PropertyHistoryStatus.LATER
        or (prop.status == PropertyHistoryStatus.STOCK and not (prop.candidate or {}).get("start_proof")))


async def _renew(db, cand: dict, created_by, today) -> Optional[ConstructionProperty]:
    """Put better information about a waiting building into its row (None = too late)."""
    prop = await db.get(ConstructionProperty, cand["_renews"], populate_existing=True)
    if not _may_renew(prop):
        return None
    names = [prop.name, *(prop.aliases or []), *cand.get("aliases", [])]
    better = _new_property({**cand, "address": cand.get("address") or prop.address},
                           PropertyHistoryStatus.STOCK, created_by=created_by, today=today)
    for column in ("name", "normalized_name", "address", "normalized_address", "municipality",
                   "official_url", "status", "note", "candidate", "checked_on", "retry_after"):
        setattr(prop, column, getattr(better, column))
    prop.aliases = [n for n in dict.fromkeys(names) if n != prop.name][:10]
    await db.flush()
    return prop


async def _save_judged(db, judged: list[tuple[dict, PropertyHistoryStatus, str]],
                       covered: list[tuple[dict, str, str]], created_by, today) -> list[tuple]:
    """Write one search round to the table. Returns the ``judged`` entries that
    were new (or renewed a waiting row), each with its row; a building another
    job saved meanwhile is left out."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    history = await load_history(db)
    saved: list[tuple] = []
    for cand, status, note in judged:
        if cand.get("_renews"):
            prop = await _renew(db, cand, created_by, today) if status == PropertyHistoryStatus.STOCK else None
            if prop is not None:
                history.append(PropertyKey(prop.name, prop.address, prop.aliases, ref=prop))
                saved.append((cand, status, note, prop))
            continue
        if news_matching.find_duplicate(_key(cand), history)[0]:
            continue
        prop = _new_property(cand, status, created_by=created_by, today=today, note=note)
        db.add(prop)
        await db.flush()
        history.append(PropertyKey(prop.name, prop.address, prop.aliases, ref=prop))
        saved.append((cand, status, note, prop))
    await _record_covered(db, covered, created_by, history)
    await db.commit()  # also releases the advisory lock
    return saved


async def refill_stock(db, *, created_by, meter: UsageMeter, need: int = 0, target: int = 0,
                       rounds: int = MAX_SEARCH_ROUNDS, note: Optional[str] = None, seed: int = 0,
                       log: Optional[list] = None, on_progress=None) -> dict:
    """Search the web for buildings under construction and save every one judged.

    Buildings whose pages show that they are under construction join the
    stock. The others are kept with the reason (not started, finished, outside
    道央, no source page, already on our NEWS) so no later search has to look
    at them again. Stops after ``need`` usable buildings
    when a run is waiting, else after ``target``, and after ``rounds`` at most.
    """
    today = news_sources.today_jst()
    log = log if log is not None else []
    goal = max(need or target, 1)
    started = time.monotonic()
    stats = {"added": [], "later": 0, "rejected": 0, "covered": 0, "known": 0, "rounds": 0}
    seen: list[PropertyKey] = []
    site = await news_existing.site_for(db)
    covered_titles = await _recent_titles(site)
    focuses = news_prompts.CANDIDATE_FOCUSES

    async def say(stage: str, message: str) -> None:
        if on_progress is not None:
            await on_progress(stage, message)

    for round_no in range(1, rounds + 1):
        stats["rounds"] = round_no
        history = await load_history(db)
        ask = min(max((goal - len(stats["added"])) * 2 + 3, 8), 20)
        exclude = [k.name for k in history] + [k.name for k in seen]
        # A staff note ("ホテル中心で" etc.) decides the focus instead.
        focus = None if note else focuses[(seed + round_no - 1) % len(focuses)]
        data, citations = await openai_client.web_research(
            news_prompts.candidate_instructions(),
            news_prompts.candidate_prompt(ask, exclude, note, today, covered_titles, focus),
            meter=meter, query=news_prompts.candidate_query(focus or note, today, seed // len(focuses) + round_no),
        )
        raw = data.get("candidates") if isinstance(data, dict) else None
        cited = list(dict.fromkeys(c["url"] for c in citations))
        logger.info("Stock search round %s: %s candidates, %s citations", round_no,
                    len(raw or []), len(cited))

        judged: list[tuple[dict, PropertyHistoryStatus, str]] = []
        covered: list[tuple[dict, str, str]] = []  # (candidate, post url, post title)

        # 1) deterministic duplicate filter
        fresh: list[tuple[dict, list]] = []
        for item in raw or []:
            cand = _clean_candidate(item)
            if not cand:
                continue
            cand["_round"] = round_no
            key = _key(cand)
            sure_run, maybes_run = news_matching.find_duplicate(key, seen)
            if sure_run:
                # Already judged in an earlier round: drop without a second log line.
                if sure_run[0].ref.get("_round") == round_no:
                    log.append(_log(cand, "skipped", f"検索結果内で重複：{sure_run[1]}"))
                continue
            sure, maybes = news_matching.find_duplicate(key, history)
            seen.append(key)
            cand["_begun"] = (not news_status.not_begun(cand["construction_status"])
                              and not _start_day(cand["construction_start"], today))
            if sure and cand["_begun"] and _may_renew(sure[0].ref):
                # Waiting because its start was never confirmed: this answer may do so.
                cand["_renews"], maybes = sure[0].ref.id, []
            elif sure:
                stats["known"] += 1
                log.append(_log(cand, "skipped", f"登録済みの物件と重複：{sure[1]}"))
                continue
            outside = news_area.outside_doo(cand["municipality"], cand["address"])
            if outside:
                judged.append((cand, PropertyHistoryStatus.REJECTED, f"道央エリア外（{outside}）"))
                continue
            done = news_status.finished_reason(
                cand["construction_status"], cand["completion"], cand["progress"], today, cand["opening"])
            if done:
                judged.append((cand, PropertyHistoryStatus.REJECTED, done))
                continue
            own_posts = [u for u in cand["source_urls"]
                         if news_sources.is_own_domain(u) and "/news/" in u]
            if own_posts:
                log.append(_log(cand, "skipped", f"自社NEWSで紹介済み：{own_posts[0]}"))
                covered.append((cand, own_posts[0], ""))
                continue
            cand["source_urls"] = [u for u in cand["source_urls"] if not news_sources.is_own_domain(u)]
            cand["source_urls"] = list(dict.fromkeys(cand["source_urls"] + _citations_for(cand, citations)))
            fresh.append((cand, maybes + maybes_run))

        # 2) AI tie-break for look-alike names
        pairs, owners = [], []
        for idx, (cand, maybes) in enumerate(fresh):
            for other, _reason in maybes:
                pairs.append((_summary(_key(cand)), _summary(other)))
                owners.append((idx, other))
        duplicate_of: dict[int, PropertyKey] = {}
        for (idx, other), same in zip(owners, await _ai_same_property(pairs, meter)):
            if same and idx not in duplicate_of:
                duplicate_of[idx] = other
        candidates = []
        for idx, (cand, _maybes) in enumerate(fresh):
            if idx in duplicate_of and cand["_begun"] and _may_renew(duplicate_of[idx].ref):
                cand["_renews"] = duplicate_of[idx].ref.id
                candidates.append(cand)
            elif idx in duplicate_of:
                stats["known"] += 1
                log.append(_log(cand, "skipped", f"AI判定で同一物件：{duplicate_of[idx].name}"))
            else:
                candidates.append(cand)

        # 2b) already written up in our own NEWS (hand-written posts included)?
        if site is not None and candidates:
            await say("existing", f"{len(candidates)}件の候補を自社NEWSの掲載済み記事と照合しています…")
            limiter = asyncio.Semaphore(4)

            async def check_existing(cand: dict):
                async with limiter:
                    return await news_existing.find_covered(site, cand, meter)

            hits = await asyncio.gather(*(check_existing(c) for c in candidates))
            remaining = []
            for cand, hit in zip(candidates, hits):
                if hit and hit[1] == news_existing.CHECK_FAILED:
                    # The AI did not answer: not saved, a later search asks again.
                    log.append(_log(cand, "skipped", f"{hit[1]}（次回の検索で再確認します）"))
                elif hit:
                    post, why = hit
                    log.append(_log(cand, "skipped", f"自社NEWSで紹介済み：{post.label()} {post.link}（{why}）"))
                    covered.append((cand, post.link, post.title))
                else:
                    remaining.append(cand)
            candidates = remaining

        # 3) verify each candidate's source pages server-side; the pictures on
        #    those pages are kept with the text (text and image are a set)
        await say("verify", f"{len(candidates)}件の候補について参照元ページを確認しています…")
        semaphore = asyncio.Semaphore(4)

        async def verify(cand: dict):
            async with semaphore:
                names = [cand["name"], *cand["aliases"]]
                if cand["source_urls"]:
                    return await news_sources.check_sources(cand["source_urls"], names, cand["address"], limit=4)
                # No address in the answer: try the pages it cites. They are about
                # other buildings too, so only this one's full name counts.
                return [r for r in await news_sources.check_sources(cited, names, "") if r.matched_on == "名称"]

        checks = await asyncio.gather(*(verify(c) for c in candidates))
        confirmed: list[tuple[dict, list]] = []
        for cand, results in zip(candidates, checks):
            if any(r.verified for r in results):
                confirmed.append((cand, results))
            elif not cand["source_urls"] or any(r.unread for r in results):
                # No address in the answer, or a page that did not load (time-out,
                # site down, access refused): that says nothing about the
                # building. Not saved, so a later search can check it again.
                cand["sources"] = [r.as_record() for r in results]
                log.append(_log(cand, "skipped", ("参照元ページを読み込めませんでした" if cand["source_urls"]
                                                  else "参照元のページが分かりませんでした") + "（次回の検索で再確認します）"))
            else:
                cand["sources"] = [r.as_record() for r in results]
                judged.append((cand, PropertyHistoryStatus.REJECTED, "参照元ページで物件名・所在地を確認できませんでした"))

        # 3b) is it under construction now? The pages decide, not the AI
        async def judge(cand: dict, results: list) -> Optional[news_status.WorkState]:
            """The state of the work; None when it could not be looked up this time."""
            def read(status: str) -> news_status.WorkState:
                return news_status.judge(cand, results, [cand["name"], *cand["aliases"]], today,
                                         status=status, quotes=[cand["start_evidence"]])

            state = read(cand["construction_status"])
            if _verdict(cand, state, today)[0] != NO_END:
                return state
            # Work has begun but no page says until when: one more search.
            if time.monotonic() - started > SEARCH_BUDGET_SECONDS:
                return None
            async with semaphore:
                status = await _look_up_end(cand, results, today, meter)
            return None if status is None else read(status or cand["construction_status"])

        if confirmed:
            await say("verify", f"{len(confirmed)}件の候補が工事中かどうかを確認しています…")
        states = await asyncio.gather(*(judge(cand, results) for cand, results in confirmed))
        for (cand, results), state in zip(confirmed, states):
            cand["sources"] = [r.as_record() for r in results]
            if state is None:
                log.append(_log(cand, "skipped", "竣工時期を調べられませんでした（次回の検索で再確認します）"))
                continue
            cand["photos"] = _stock_photos([r for r in results if r.verified])
            why, message, look_again = _verdict(cand, state, today)
            if not why:
                cand["start_proof"] = state.started
                judged.append((cand, PropertyHistoryStatus.STOCK, ""))
            elif why == NOT_STARTED:
                cand["_retry_after"] = look_again
                judged.append((cand, PropertyHistoryStatus.LATER, message))
            else:
                judged.append((cand, PropertyHistoryStatus.REJECTED, message))

        # 4) save everything this round judged
        stats["covered"] += len(covered)
        saved = await _save_judged(db, judged, covered, created_by, today)
        for cand in (c for c, _status, _why in judged if c.get("_renews") and not any(c is row[0] for row in saved)):
            stats["known"] += 1
            log.append(_log(cand, "skipped", "登録済みの物件と重複（工事中であることは今回も確認できませんでした）"))
        for cand, status, reason, prop in saved:
            if status == PropertyHistoryStatus.STOCK:
                stats["added"].append(prop.id)
                log.append(_log(cand, "spare", "待機中の物件の情報を更新（工事中であることを確認）" if cand.get("_renews")
                                else "ストックに保存"))
            else:
                stats["later" if status == PropertyHistoryStatus.LATER else "rejected"] += 1
                log.append(_log(cand, "skipped", reason))

        if len(stats["added"]) >= goal:
            break
        if time.monotonic() - started > SEARCH_BUDGET_SECONDS:
            logger.info("Stock search: stopping after round %s, the time budget is used up", round_no)
            break
        if round_no < rounds:
            await say("research", f"{len(stats['added'])}件をストックに追加。さらに候補を検索しています…")
    return stats


async def _review_stock(db, today) -> None:
    """Set aside waiting buildings whose dates have moved on while they waited.

    Reads only what is saved, so it costs nothing. A building the search called
    着工前 waits for its start month (or ``LATER_DAYS``); when that day has come
    its draft job looks at the pages again. The caller holds ``NEWS_HISTORY_LOCK``.
    """
    await db.flush()
    rows = (await db.execute(select(ConstructionProperty).where(_waiting(today)))).scalars().all()
    for row in rows:
        cand = row.candidate or {}
        done = news_status.finished_reason(cand.get("construction_status"), cand.get("completion"),
                                           cand.get("progress"), today, cand.get("opening"))
        start = _start_day(cand.get("construction_start"), today)
        if done:
            row.status, row.note = PropertyHistoryStatus.REJECTED, done
        elif start or (row.status == PropertyHistoryStatus.STOCK and not cand.get("start_proof")
                       and news_status.not_begun(cand.get("construction_status"))):
            _reason, row.note, row.retry_after = _verdict(cand, news_status.WorkState(), today)
            row.status = PropertyHistoryStatus.LATER
    await db.flush()


async def _pick_stock(db, count: int, today, preferred: Iterable[uuid.UUID] = (),
                      exclude: Iterable[uuid.UUID] = ()) -> list[ConstructionProperty]:
    """``count`` waiting buildings in random order: ``preferred`` ids first, then
    those known to be under construction, then those whose start was awaited.

    The caller holds ``NEWS_HISTORY_LOCK``.
    """
    await _review_stock(db, today)
    rows = list((await db.execute(
        select(ConstructionProperty).where(_waiting(today)).order_by(func.random())
    )).scalars().all())
    first, skip = set(preferred), set(exclude)
    rows.sort(key=lambda row: (row.id not in first, row.status != PropertyHistoryStatus.STOCK))  # stable
    return [row for row in rows if row.id not in skip][:count]


def _log_put(log: list[dict], entry: dict) -> None:
    """Add ``entry``, replacing an earlier line about the same building."""
    for idx in range(len(log) - 1, -1, -1):
        if log[idx].get("name") == entry.get("name"):
            log[idx] = entry
            return
    log.append(entry)


def _stock_log(prop: ConstructionProperty, outcome: str, reason: str) -> dict:
    return _log({"name": prop.name, "address": prop.address,
                 "sources": (prop.candidate or {}).get("sources", [])}, outcome, reason)


def stock_search_active():
    """SQL condition: a stock search job that is really waiting or running."""
    return and_(Job.job_type == JobType.NEWS_STOCK, Job.status.in_(ACTIVE_JOB_STATES),
                Job.updated_at >= _now() - timedelta(seconds=STALE_JOB_SECONDS))


async def _maybe_refill(db, ctx, created_by) -> bool:
    """Queue a background search when few buildings are waiting.

    Not more often than once per ``NEWS_STOCK_REFILL_HOURS``: a search that
    finds little must not be repeated after every run.
    """
    if settings.NEWS_STOCK_MIN <= 0 or await stock_count(db) >= settings.NEWS_STOCK_MIN:
        return False
    # Under the lock: two runs ending together must not both queue a search.
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    since = _now() - timedelta(hours=settings.NEWS_STOCK_REFILL_HOURS)
    recent = await db.scalar(
        select(func.count()).select_from(Job).where(
            Job.job_type == JobType.NEWS_STOCK,
            or_(stock_search_active(), Job.created_at >= since),
        )
    )
    if recent:
        await db.commit()
        return False
    await job_service.create_job(
        db, await _arq(ctx), job_type=JobType.NEWS_STOCK, created_by=created_by,
        payload={"auto": True}, max_attempts=1,
    )
    logger.info("Stock is low: queued a background search")
    return True


# --------------------------------------------------------------------------
# NEWS_STOCK
# --------------------------------------------------------------------------
async def handle_news_stock(db, job: Job, ctx: dict | None = None) -> dict:
    """Search for buildings and add them to the stock (the button on the stock
    screen, or queued automatically when few are waiting)."""
    meter = UsageMeter()
    log: list[dict] = []
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    await _review_stock(db, news_sources.today_jst())
    await db.commit()
    stats = await refill_stock(
        db, created_by=job.created_by, meter=meter, target=settings.NEWS_STOCK_REFILL_TARGET,
        seed=job.id.int, log=log,
    )
    return {
        "added": len(stats["added"]),
        "later": stats["later"],
        "rejected": stats["rejected"],
        "covered": stats["covered"],
        "known": stats["known"],
        "rounds": stats["rounds"],
        "waiting": await stock_count(db),
        "log": log[:100],
        "usage": meter.summary(),
    }


# --------------------------------------------------------------------------
# NEWS_RESEARCH
# --------------------------------------------------------------------------
async def handle_news_research(db, job: Job, ctx: dict | None = None) -> dict:
    run = await _load_run(db, job)
    topup = int(job.payload.get("topup") or 0)

    # A retry after the reservation step must not pick (and pay) again.
    existing = (
        await db.execute(select(NewsArticle).where(NewsArticle.run_id == run.id))
    ).scalars().all()
    already = (run.params or {}).get("topup_job") == str(job.id) if topup else bool(existing)
    if already:
        await _requeue_orphans(db, ctx, run, existing)
        return {"articles": len(existing), "note": "already researched"}

    wanted = topup or run.requested_count
    note = (run.params or {}).get("note")
    today = news_sources.today_jst()
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    await _review_stock(db, today)  # so the count below holds only buildings that can be used
    run.status = NewsRunStatus.RESEARCHING
    run.error = None
    await _progress(db, run, "stock", "ストックから物件を選んでいます…")  # also releases the lock

    meter = UsageMeter()
    found: list[dict] = []  # what this job's own search judged
    preferred: list[uuid.UUID] = []
    searched = None
    need = 0
    have = await stock_count(db, today)
    if note or have < wanted:
        # Not enough waiting (or staff asked for something special): search now.
        need = wanted if note else wanted - have
        await _progress(db, run, "research",
                        f"不足分（{need}件）の物件をWeb検索しています…" if (topup or have)
                        else "建設中の物件をWeb検索しています…")

        async def say(stage: str, message: str) -> None:
            await _progress(db, run, stage, message)

        searched = await refill_stock(
            db, created_by=run.created_by, meter=meter, need=need, note=note,
            seed=run.id.int + topup, log=found, on_progress=say,
        )
        if note:
            preferred = searched["added"]

    # Take the buildings under a lock so two runs cannot pick the same one,
    # then create one draft per building.
    await _progress(db, run, "reserve", "物件を紹介履歴に登録しています…")
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    # The search may have taken minutes: drafts of this run can have been
    # dropped or replaced meanwhile, so work from the row as it is now.
    await db.refresh(run)
    log: list[dict] = list(run.candidates or []) if topup else []
    for entry in found:
        _log_put(log, entry)
    articles: list[NewsArticle] = []
    for prop in await _pick_stock(db, wanted, today, preferred):
        articles.append(await _reserve_stock(db, run, prop, today))
        _log_put(log, _stock_log(prop, "adopted", "採用"))

    params = dict(run.params or {})
    if topup:
        params["topup_job"] = str(job.id)
    run.params = params
    if topup:
        _topup_done(run, topup)
    # Fewer than asked although enough were (or looked) waiting: another run
    # took them, or some turned out finished. Look for the rest once; when the
    # search itself came up short, searching again right away would not help.
    missing = wanted - len(articles)
    extra = 0
    if (missing > 0 and not topup and (searched is None or len(searched["added"]) >= need)
            and int((run.params or {}).get("topups") or 0) < MAX_TOPUPS):
        extra = missing
        run.params = {**(run.params or {}), "topups": int((run.params or {}).get("topups") or 0) + 1,
                      "topup_pending": int((run.params or {}).get("topup_pending") or 0) + extra}
    pending = int((run.params or {}).get("topup_pending") or 0)
    run.candidates = log
    if pending:
        # Another search for this run is on its way: it closes the run.
        run.status = NewsRunStatus.RESEARCHING
        run.progress = {"stage": "research", "message": f"不足分（{pending}件）の物件を追加で検索します…"}
    elif articles:
        run.status = NewsRunStatus.WRITING
        run.progress = {"stage": "writing", "message": f"{len(articles)}件の記事を作成しています…"}
    elif topup:
        run.status = NewsRunStatus.WRITING  # let finalize_run close it with the drafts it has
    else:
        run.status = NewsRunStatus.FAILED
        run.error = ("新しく紹介できる建設中の物件が見つかりませんでした"
                     "（紹介済みと重複、または工事中であることを参照元で確認できない候補のみでした）")
        run.finished_at = _now()
        run.progress = {"stage": "done", "message": "候補が見つかりませんでした"}
    await db.commit()  # also releases the advisory lock

    for article in articles:
        await _enqueue_article(db, ctx, article, run.created_by)
    if extra:
        await job_service.create_job(
            db, await _arq(ctx), job_type=JobType.NEWS_RESEARCH, created_by=run.created_by,
            payload={"run_id": str(run.id), "topup": extra}, max_attempts=2,
        )
        logger.info("Run %s: picked %s of %s, researching %s more", run.id, len(articles), wanted, extra)
    if topup and not articles and not pending:
        await finalize_run(db, run.id)
    await _maybe_refill(db, ctx, run.created_by)
    return {"articles": len(articles), "candidates": len(log), "topup": topup,
            "searched": bool(searched), "usage": meter.summary()}


async def _requeue_orphans(db, ctx, run: NewsRun, articles: list[NewsArticle]) -> None:
    """Queue drafts left GENERATING without a job (enqueue failed mid-way)."""
    for article in articles:
        if article.status != NewsArticleStatus.GENERATING:
            continue
        has_job = await db.scalar(
            select(func.count()).select_from(Job).where(
                Job.job_type == JobType.NEWS_ARTICLE,
                Job.payload["news_article_id"].astext == str(article.id),
            )
        )
        if not has_job:
            await _enqueue_article(db, ctx, article, run.created_by)


async def _recent_titles(site: Optional[news_existing.NewsSite]) -> list[str]:
    if site is None:
        return []
    try:
        return await site.recent_titles()
    except Exception as exc:  # noqa: BLE001 - only a hint for the search prompt
        logger.warning("Could not load recent NEWS titles: %s", exc)
        return []


async def _reserve_stock(db, run: NewsRun, prop: ConstructionProperty, today) -> NewsArticle:
    """Take a waiting building for ``run`` and create its GENERATING draft.

    The caller holds ``NEWS_HISTORY_LOCK``.
    """
    saved = dict(prop.candidate or {})
    candidate = {k: v for k, v in saved.items() if k not in ("sources", "photos", "failures")}
    candidate.update(name=prop.name, address=prop.address or candidate.get("address", ""),
                     aliases=list(prop.aliases or []))
    prop.status = PropertyHistoryStatus.RESERVED
    article = NewsArticle(
        run_id=run.id,
        kind=NewsKind.CONSTRUCTION,
        status=NewsArticleStatus.GENERATING,
        store_id=run.store_id,
        property_id=prop.id,
        created_by=run.created_by,
        title=prop.name,
        facts={"candidate": candidate},
        sources=saved.get("sources", []),
        checked_on=today,
    )
    db.add(article)
    await db.flush()
    return article


async def _record_covered(db, covered: list[tuple[dict, str, str]], created_by,
                          history: Optional[list[PropertyKey]] = None) -> None:
    """Put buildings found on our NEWS into the history so later runs skip them
    without searching again. The caller holds ``NEWS_HISTORY_LOCK``."""
    if not covered:
        return
    history = history if history is not None else await load_history(db)
    for cand, link, title in covered:
        if news_matching.find_duplicate(_key(cand), history)[0]:
            continue
        prop = ConstructionProperty(
            name=cand["name"],
            normalized_name=news_matching.normalize_name(cand["name"]),
            address=cand.get("address", ""),
            normalized_address=news_matching.normalize_address(cand.get("address", "")),
            municipality=cand.get("municipality", ""),
            aliases=cand.get("aliases", []),
            official_url=cand.get("official_url", ""),
            status=PropertyHistoryStatus.USED,
            source="news_post",
            note=f"自社NEWSで紹介済み：{title}" if title else "自社NEWSで紹介済み",
            post_url=link,
            created_by=created_by,
        )
        db.add(prop)
        await db.flush()
        history.append(PropertyKey(prop.name, prop.address, prop.aliases, ref=prop))


def _update_log(run: NewsRun, name: str, outcome: str, reason: str) -> None:
    log = [dict(e) for e in (run.candidates or [])]
    for entry in reversed(log):
        if entry.get("name") == name:
            entry["outcome"], entry["reason"] = outcome, reason
            break
    run.candidates = log


async def _promote_stock(db, ctx, article: NewsArticle, reason: str,
                         exclude: Iterable[uuid.UUID] = ()) -> bool:
    """Replace a draft that could not be made with another building from the stock.

    Returns True when one was queued; the failed draft is then deleted (the
    run's candidate log keeps why). The article's property must already be
    settled by the caller. A run replaces only so many drafts, so a stock of
    unusable buildings cannot be burnt through in one go.
    """
    run = await db.get(NewsRun, article.run_id) if article.run_id else None
    if run is None:
        return False
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    await db.refresh(run)
    replaced = int((run.params or {}).get("replaced") or 0)
    if replaced >= run.requested_count * 2 + 2 or run.status not in (
        NewsRunStatus.WRITING, NewsRunStatus.RESEARCHING
    ):
        await db.commit()
        return False
    today = news_sources.today_jst()
    picked = await _pick_stock(db, 1, today, exclude=exclude)
    if not picked:
        await db.commit()
        return False
    replacement = picked[0]
    new_article = await _reserve_stock(db, run, replacement, today)
    failed_name = (article.facts or {}).get("candidate", {}).get("name") or article.title
    _update_log(run, failed_name, "skipped", f"記事作成時に除外：{reason}")
    log = [dict(e) for e in (run.candidates or [])]
    _log_put(log, _stock_log(replacement, "adopted", f"差し替えで採用（{failed_name}の代わり）"))
    run.candidates = log
    run.params = {**(run.params or {}), "replaced": replaced + 1}
    await db.delete(article)
    await db.commit()
    await _enqueue_article(db, ctx, new_article, run.created_by)
    logger.info("Run %s: replaced %s with %s from the stock (%s)", run.id, failed_name,
                replacement.name, reason)
    return True


# --------------------------------------------------------------------------
# NEWS_ARTICLE
# --------------------------------------------------------------------------
def _merge_facts(candidate: dict, details: dict) -> dict:
    facts: dict = {}
    for field in FACT_FIELDS:
        value = _s(details.get(field))
        if not value:
            value = _s(candidate.get(field))
        if value:
            facts[field] = value
    facts["name"] = news_status.without_kind(facts.get("name") or candidate.get("name", ""))
    aliases = [*candidate.get("aliases", []), *(details.get("aliases") or [])]
    if candidate.get("name") and candidate["name"] != facts["name"]:
        aliases.append(candidate["name"])
    facts["aliases"] = [a for a in dict.fromkeys(_s(a) for a in aliases) if a and a != facts["name"]][:6]
    return facts


_SITE_DATES = re.compile(r"承認|画像追加|撮影|更新日|掲載日|作業(?:予定)?時間")
_OLD_BUILDING = re.compile(r"解体|取り?壊|除却|撤去|更地")  # work on what stood there before
_ONLY_DATE = re.compile(r"[\d年月日上中下旬初末頃/.\-〜~～]+(?:時点|現在)?")


def _tidy_facts(facts: dict) -> dict:
    """Remove what is not a fact about the property.

    * the builder's or owner's name as an alias: their company pages would then
      "confirm" the building,
    * dates of the information site itself (photo approved / added on …),
      working hours and the demolition of the old building, which are no
      progress of the new one,
    * a basement of 0 floors."""
    companies = {news_matching.normalize_name(re.sub(r"[（(].*?[）)]", "", facts.get(k, "")))
                 for k in ("developer", "contractor", "designer")} - {""}
    name = facts.get("name", "")
    facts["aliases"] = [a for a in facts.get("aliases", [])
                        if news_matching.normalize_name(a) not in companies or a == name]
    if facts.get("progress"):
        parts = [x.strip() for x in re.split(r"[、。（）()]", facts["progress"]) if x.strip()]
        kept: list[str] = []
        dropped = False
        for part in parts:
            if _SITE_DATES.search(part) or _OLD_BUILDING.search(part):
                dropped = True
            elif not (dropped and _ONLY_DATE.fullmatch(part)):  # （2023年4月時点） of what was just dropped
                kept.append(part)
                dropped = False
        if len(kept) < len(parts):
            facts["progress"] = "、".join(kept)
    if re.fullmatch(r"0|０|なし", facts.get("basement_floors", "")):
        facts["basement_floors"] = ""
    return {k: v for k, v in facts.items() if v or k == "aliases"}


def _numeric_unconfirmed(facts: dict, texts: list[str]) -> list[str]:
    """Numeric facts (階数・戸数・面積) not found in any verified source page."""
    haystack = news_matching.normalize_for_search(" ".join(texts))
    missing = []
    for field, unit in NUMERIC_FACTS.items():
        raw = facts.get(field)
        if not raw:
            continue
        normalized = news_matching.kanji_numerals_to_digits(unicodedata.normalize("NFKC", str(raw)))
        digits = re.findall(r"\d+", normalized)
        if not digits or not re.search(rf"(?<!\d){digits[0]}(階|{unit})", haystack):
            missing.append(field)
    for field, label in AREA_FACTS.items():
        # The search form drops the comma and the point: 7,088.45 → 708845.
        digits = re.findall(r"\d+", news_matching.normalize_for_search(facts.get(field, "")))
        if facts.get(field) and not (digits and re.search(rf"{label}\D{{0,16}}{digits[0]}(?!\d)", haystack)):
            missing.append(field)
    return missing


def _copy_overlaps(sections: dict, source_texts: list[str]) -> list[str]:
    body = "\n".join((sections.get(k) or "").replace("**", "")
                     for k in ("intro", "general_works", "tools", "disposal"))
    found: list[str] = []
    for source in source_texts:
        for sentence in text_utils.sentence_overlap(body, source, threshold=0.8):
            if sentence not in found:
                found.append(sentence)
    return found


async def _write(facts: dict, *, checked_on, source_titles: list[str], source_texts: list[str],
                 instruction: Optional[str], meter: UsageMeter,
                 plan_only: bool = False) -> tuple[dict, list[str]]:
    prompt = news_prompts.writer_prompt(facts, checked_on=checked_on, source_titles=source_titles,
                                        extra_instruction=instruction)
    sections = await openai_client.chat_json(news_prompts.WRITER_SYSTEM, prompt, temperature=0.6,
                                             meter=meter)
    overlaps = _copy_overlaps(sections, source_texts)
    length = _body_length(sections)
    fixes = [instruction] if instruction else []
    if overlaps:
        fixes.append(news_prompts.rewrite_instruction(overlaps))
    # Staff may ask for a short text; only an unasked-for short one is redone.
    if length < news_prompts.BODY_MIN_CHARS and not instruction:
        fixes.append(news_prompts.length_instruction(length))
    wrong_start = plan_only and news_prompts.claims_started(sections)
    if wrong_start:
        fixes.append(news_prompts.plan_only_instruction())
    if len(fixes) > (1 if instruction else 0):
        prompt = news_prompts.writer_prompt(facts, checked_on=checked_on, source_titles=source_titles,
                                            extra_instruction="\n".join(fixes))
        second = await openai_client.chat_json(news_prompts.WRITER_SYSTEM, prompt, temperature=0.7,
                                               meter=meter)
        second_overlaps = _copy_overlaps(second, source_texts)
        better_copy = len(second_overlaps) < len(overlaps)
        better_start = (wrong_start and not news_prompts.claims_started(second)
                        and len(second_overlaps) <= len(overlaps))
        if better_copy or better_start or (len(second_overlaps) == len(overlaps) and (overlaps or _body_length(second) > length)):
            sections, overlaps = second, second_overlaps
    if plan_only:
        for key in ("intro", "excerpt"):
            if isinstance(sections.get(key), str):
                sections[key] = news_prompts.plan_only_text(sections[key])
    return sections, overlaps


def _body_length(sections: dict) -> int:
    return sum(len(str(sections.get(k) or "").replace("**", ""))
               for k in ("intro", "general_works", "tools", "disposal"))


async def _look_up_end(facts: dict, checks: list, today, meter: UsageMeter) -> Optional[str]:
    """One extra search for when the building is completed and when it opens.

    The dates go into ``facts`` and the pages that name the building into
    ``checks``; ``news_status.judge`` then believes only dates those pages
    state. Returns the status the answer gives: 竣工済み only when the page it
    cites speaks of a completion or an opening. None: the search failed.
    """
    names = [facts.get("name", ""), *facts.get("aliases", [])]
    known = {c.url for c in checks}
    try:
        data, citations = await openai_client.web_research(
            news_prompts.completion_instructions(), news_prompts.completion_prompt(facts, today), meter=meter,
            query=news_prompts.building_query(facts, "竣工 開業 入居開始"))
        data = data if isinstance(data, dict) else {}
        url = _s(data.get("url"), 1000)
        urls = [u for u in (url, *(c["url"] for c in citations)) if u not in known]
        checks += [c for c in await news_sources.check_sources(urls, names, "", limit=5) if c.verified]
    except Exception as exc:  # noqa: BLE001 - says nothing about the building
        logger.warning("Completion lookup failed: %s", exc)
        return None
    for key in ("completion", "opening"):
        value = _s(data.get(key), 120)
        if news_status.latest_month(value):
            facts[key] = value
    status = _s(data.get("status"), 40)
    if "竣工済" in status:
        cited = next((news_status.plain(c.text) for c in checks if c.verified and c.url == url), "")
        if not re.search(r"竣工|完成|開業|オープン|入居開始", cited):
            status = ""
    return status


def _with_unit(units: str, building_type: str) -> str:
    """``8`` → ``8区画`` so the writer does not guess what is being counted."""
    if not re.fullmatch(r"[\d,]+", units or ""):
        return units
    kind = building_type or ""
    if re.search(r"ホテル|旅館", kind):
        return f"{units}室"
    if re.search(r"病院|医院", kind):
        return f"{units}床"
    if re.search(r"マンション|住宅|アパート|共同", kind):
        return f"{units}戸"
    if re.search(r"テナント|商業|店舗|オフィス", kind):
        return f"{units}区画"
    return units


def _clean_title(title: str, fallback: str) -> str:
    title = re.sub(r"<[^>]+>|\*\*", "", title or "").replace("\n", " ").strip()
    return (title or fallback)[:200]


async def handle_news_article(db, job: Job, ctx: dict | None = None) -> dict:
    article = await _load_article(db, job)
    mode = job.payload.get("mode", "full")
    instruction = _s(job.payload.get("instruction"), 500) or None
    prop = await db.get(ConstructionProperty, article.property_id) if article.property_id else None
    today = news_sources.today_jst()
    if mode == "full" and article.status == NewsArticleStatus.FAILED and prop is None:
        # An earlier attempt already dropped this draft and settled its
        # building; writing it now would put a set-aside building on a draft.
        return {"skipped": "already settled"}

    article.status = NewsArticleStatus.GENERATING
    article.error = None
    await db.commit()

    stored = dict(article.facts or {})
    candidate = stored.get("candidate") or {"name": article.title}
    meter = UsageMeter()

    if mode == "full":
        details, citations = await openai_client.web_research(
            news_prompts.property_instructions(),
            news_prompts.property_prompt(candidate, today),
            meter=meter, query=news_prompts.building_query(candidate, "建設 工事 着工 竣工予定"),
        )
        details = details if isinstance(details, dict) else {}
        facts = _merge_facts(candidate, details)
        official = _s(details.get("official_url"), 1000) or candidate.get("official_url", "")
        status = _s(details.get("construction_status"), 40)
        evidence = _evidence(details.get("start_evidence"))
        quotes, proof = [evidence, candidate.get("start_evidence")], candidate.get("start_proof")
        done = news_status.finished_reason(status, facts.get("completion"), facts.get("progress"), today,
                                           facts.get("opening"))
        if done:
            await _drop_article(db, ctx, article, prop, done, reason=FINISHED)
            return {"failed": FINISHED, "usage": meter.summary()}
        urls = [evidence["url"]]
        urls += [s["url"] for s in sorted(article.sources or [], key=lambda s: not s.get("verified"))]
        urls += [official]
        urls += [s.get("url") for s in (details.get("sources") or []) if isinstance(s, dict)]
        urls += [c["url"] for c in citations]

        # The full name is known now: check our NEWS again (the candidate may
        # have been listed under a provisional name or just an address).
        hit = await news_existing.find_covered(
            await news_existing.site_for(db), {**candidate, **facts}, meter)
        if hit and hit[1] == news_existing.CHECK_FAILED:
            # Not a verdict about the building: fail this attempt so it is tried again.
            raise TemporaryProblem(hit[1])
        if hit:
            post, why = hit
            await _drop_article(
                db, ctx, article, prop,
                f"自社NEWSで紹介済みの物件でした：{post.label()} {post.link}（{why}）",
                reason="自社NEWSで紹介済み", covered=(post.link, post.title),
            )
            return {"failed": "already covered", "post": post.link, "usage": meter.summary()}
    else:
        facts = {k: v for k, v in stored.items() if k in FACT_FIELDS or k == "aliases"}
        if facts.get("progress") == news_prompts.PLAN_ONLY_NOTE:
            facts["progress"] = candidate.get("progress") or ""  # it may have begun since
        official = stored.get("official_url", "")
        urls = [s["url"] for s in (article.sources or []) if s.get("verified")]
        status, quotes, proof = "", [candidate.get("start_evidence")], stored.get("start_proof")

    facts = _tidy_facts(facts)
    names = [facts.get("name", ""), *facts.get("aliases", [])]
    checks = await news_sources.check_sources(urls, names, facts.get("address", ""), limit=8)
    verified = [c for c in checks if c.verified]
    if not verified and candidate.get("address"):
        # The search confirmed it under the name and address written there.
        names = list(dict.fromkeys([*names, candidate.get("name", ""), *(candidate.get("aliases") or [])]))
        checks = await news_sources.check_sources(urls, names, candidate["address"], limit=8)
        verified = [c for c in checks if c.verified]
        if any(c.matched_on == "所在地" for c in verified):
            facts["address"] = candidate["address"]  # the one the pages really state
    if not verified:
        unread = any(c.unread for c in checks)
        message = ("参照元ページを読み込めませんでした（時間をおいて再度お試しください）" if unread
                   else "参照元ページで物件を確認できなくなりました（ページ削除・非公開の可能性）")
        if mode == "rewrite":
            article.status = NewsArticleStatus(job.payload.get("previous_status") or "DRAFT")
            article.error = message
            await db.commit()
            await finalize_run(db, article.run_id)
        elif unread:
            # The pages did not load this time (site down, time-out): that is
            # no reason to set the building aside. Fail the attempt instead.
            raise TemporaryProblem(message)
        else:
            await _drop_article(db, ctx, article, prop, message, reason="参照元を確認できず")
        return {"failed": message, "usage": meter.summary()}

    # Is it under construction now? The pages decide, not the AI. The client
    # also asks for several public sources. So search once more when only one
    # site confirmed the property or no page shows that work has begun.
    companies = [facts.get(k, "") for k in ("developer", "contractor", "designer")]

    def judge() -> news_status.WorkState:
        return news_status.judge(facts, checks, names, today, status=status, quotes=quotes, proof=proof)

    independent = news_sources.independent_sources(checks, companies)
    state = judge()
    if mode == "full":
        settled = (state.finished or news_status.not_begun(status)
                   or _start_day(facts.get("construction_start"), today))
        if not settled and (independent < 2 or not state.started):
            checks += await _more_sources(facts, checks, names, today, meter)
            independent = news_sources.independent_sources(checks, companies)
            state = judge()
        if _verdict(facts, state, today)[0] == NO_END:
            found = await _look_up_end(facts, checks, today, meter)
            if found is None:
                raise TemporaryProblem("竣工時期を調べられませんでした")
            status = found or status
            independent = news_sources.independent_sources(checks, companies)
            state = judge()
        why, message, look_again = _verdict(facts, state, today)
        if why:
            await _drop_article(db, ctx, article, prop, message, reason=why, retry_after=look_again)
            return {"failed": why, "usage": meter.summary()}
    verified = [c for c in checks if c.verified]
    single_source = independent < 2
    texts = [c.text for c in verified]
    # A date without a month (未定, or one moved to ``opening``) tells readers nothing.
    facts = {k: v for k, v in facts.items() if (v or k == "aliases")
             and (k not in ("completion", "opening") or news_status.latest_month(v))}

    unconfirmed = [*_numeric_unconfirmed(facts, texts), *(k for k in state.undated if k in facts)]
    primary = next((c.url for c in verified if official and c.url == official), verified[0].url)

    image_errors: list[str] = []
    if mode == "full":
        article.image_candidates, image_errors = await news_photos.collect(
            db, facts, [c.as_record() for c in verified], meter, checks=verified)
        best = news_photos.best_candidate(article.image_candidates) if settings.NEWS_AUTO_IMAGE else None
        if best and not article.selected_image:  # staff can change or remove it
            article.selected_image = {"kind": "candidate", **best, "auto": True}
            article.image_status = NewsImageStatus.SELECTED
    else:
        image_errors = list((article.facts or {}).get("image_search_errors") or [])

    started = bool(state.started)
    if not started:  # only a rewrite gets here with nothing but a planned period
        facts["progress"] = news_prompts.PLAN_ONLY_NOTE
        if facts.get("construction_start") and "予定" not in facts["construction_start"]:
            facts["construction_start"] += "（予定）"
    writer_facts = {k: v for k, v in facts.items() if k not in unconfirmed and k != "aliases"}
    # That note is for staff, and an old report is no news any more.
    if not started or not news_status.current_progress(writer_facts.get("progress"), today):
        writer_facts.pop("progress", None)
    if started and not state.finished:
        writer_facts["construction_status"] = "工事中"
    start = news_status.latest_month(writer_facts.get("construction_start"))
    if start and start <= (today.year, today.month) and "予定" in writer_facts["construction_start"]:
        writer_facts.pop("construction_start")  # 「着工は○月の予定です」 would be out of date
    if writer_facts.get("units"):
        writer_facts["units"] = _with_unit(writer_facts["units"], facts.get("building_type", ""))
    sections, overlaps = await _write(
        writer_facts,
        checked_on=today,
        source_titles=[f"{c.publisher}：{c.title}" for c in verified],
        source_texts=texts,
        instruction=instruction,
        meter=meter,
        plan_only=not started,
    )
    for key in ("title", "intro", "disposal", "excerpt"):
        if isinstance(sections.get(key), str):
            sections[key] = news_prompts.drop_unsupported_opinions(sections[key], texts)
    sections["title"] = news_prompts.fix_title(_s(sections.get("title")), facts)
    sections["intro"] = news_prompts.name_the_building(_s(sections.get("intro"), 3000), facts, plan_only=not started)

    article.facts = {
        **facts,
        "official_url": official,
        "primary_url": primary,
        "unconfirmed": unconfirmed,
        "candidate": candidate,
        "image_search_errors": image_errors,
        "single_source": single_source,
        "start_unconfirmed": not started,
        "start_proof": state.started,
        "completion_unknown": not state.end_known and not state.finished,
        "finished_note": state.finished,
    }
    article.sources = [c.as_record() for c in checks]
    article.checked_on = today
    article.title = _clean_title(sections.get("title", ""), facts.get("name", article.title))
    article.body_html = news_template.build_body(
        sections, name=facts.get("name", ""), primary_url=primary, checked_on=today
    )
    article.excerpt = _s(sections.get("excerpt"), 200).replace("**", "")
    article.copy_check = {"overlaps": overlaps, "sources_compared": len(texts)}
    article.status = NewsArticleStatus.DRAFT

    if prop is not None:
        if mode == "full" or prop.status == PropertyHistoryStatus.RESERVED:
            prop.status = PropertyHistoryStatus.USED  # a rewrite keeps what staff set (e.g. released)
        if mode == "full":
            prop.note, prop.retry_after = "", None  # why it once waited (着工待ち) is settled
        prop.checked_on = today
        prop.first_article_id = prop.first_article_id or article.id
        if facts.get("name") and facts["name"] != prop.name:
            prop.aliases = list(dict.fromkeys([*(prop.aliases or []), prop.name]))
            prop.name = facts["name"]
            prop.normalized_name = news_matching.normalize_name(prop.name)
        if facts.get("address") and len(facts["address"]) > len(prop.address or ""):
            prop.address = facts["address"]
            prop.normalized_address = news_matching.normalize_address(prop.address)
        prop.official_url = official or prop.official_url
    await db.commit()
    await finalize_run(db, article.run_id)
    return {
        "news_article_id": str(article.id),
        "sources_verified": len(verified),
        "image_candidates": len(article.image_candidates or []),
        "copy_overlaps": len(overlaps),
        "usage": meter.summary(),
    }


async def _more_sources(facts: dict, checks: list, names: list[str], today,
                        meter: UsageMeter) -> list:
    """Verified pages from other sites about the property ([] on any error)."""
    known = [c.url for c in checks]
    try:
        data, citations = await openai_client.web_research(
            news_prompts.more_sources_instructions(),
            news_prompts.more_sources_prompt(facts, known, today),
            meter=meter, query=news_prompts.building_query(facts, "建設中 着工 工事"),
        )
        urls = [s.get("url") for s in (data.get("sources") or []) if isinstance(s, dict)] \
            if isinstance(data, dict) else []
        urls += [c["url"] for c in citations]
        known_domains = {news_sources.domain_of(u) for u in known}
        urls = [u for u in dict.fromkeys(urls)
                if u and u not in known and news_sources.domain_of(u) not in known_domains]
        found = await news_sources.check_sources(urls, names, facts.get("address", ""), limit=5)
    except Exception as exc:  # noqa: BLE001 - extra sources are a bonus
        logger.warning("Additional source search failed: %s", exc)
        return []
    return [c for c in found if c.verified]


async def _drop_article(db, ctx, article: NewsArticle, prop: Optional[ConstructionProperty],
                        message: str, *, reason: str,
                        covered: Optional[tuple[str, str]] = None,
                        retry_after: Optional[date] = None) -> None:
    """A draft that cannot be made: fail it, and take another building from the stock.

    The verdict stays on the building so it is not tried again and again:
    ``covered=(post url, title)`` keeps it as written up on our NEWS, ``着工前``
    puts it back for ``retry_after``, any other reason sets it aside.
    """
    if covered and prop is not None:
        prop.status = PropertyHistoryStatus.USED
        prop.source = "news_post"
        prop.post_url = covered[0]
        prop.note = f"自社NEWSで紹介済み：{covered[1]}"
        article.property_id = None
        prop = None
    elif prop is not None and prop.status == PropertyHistoryStatus.RESERVED:
        if reason == "着工前":
            prop.status = PropertyHistoryStatus.LATER
            prop.retry_after = retry_after or news_sources.today_jst() + timedelta(days=LATER_DAYS)
        else:
            prop.status = PropertyHistoryStatus.REJECTED
        prop.note = message
        article.property_id = None
        prop = None
    await _fail_article(db, article, prop, message)
    if await _promote_stock(db, ctx, article, reason):
        return
    if not await _request_topup(db, ctx, article, reason):
        await finalize_run(db, article.run_id)


def _topup_done(run: NewsRun, count: int) -> None:
    left = int((run.params or {}).get("topup_pending") or 0) - count
    run.params = {**(run.params or {}), "topup_pending": max(0, left)}


async def _request_topup(db, ctx, article: NewsArticle, reason: str) -> bool:
    """The stock is empty: queue one more search for the run's shortfall.

    The run goes back to RESEARCHING right away so drafts finishing meanwhile
    do not close it; the failed draft is removed (the log keeps why).
    """
    run = await db.get(NewsRun, article.run_id) if article.run_id else None
    if run is None:
        return False
    await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": NEWS_HISTORY_LOCK})
    await db.refresh(run)
    if int((run.params or {}).get("topups") or 0) >= MAX_TOPUPS or run.status not in (
        NewsRunStatus.WRITING, NewsRunStatus.RESEARCHING
    ):
        await db.commit()
        return False
    active = await db.scalar(
        select(func.count()).select_from(NewsArticle).where(
            NewsArticle.run_id == run.id,
            NewsArticle.id != article.id,
            NewsArticle.status.in_([NewsArticleStatus.GENERATING, NewsArticleStatus.DRAFT,
                                    NewsArticleStatus.PUBLISHED]),
        )
    )
    pending = int((run.params or {}).get("topup_pending") or 0)  # asked for, not yet found
    shortfall = run.requested_count - int(active or 0) - pending
    if shortfall <= 0:
        await db.commit()
        return False
    failed_name = (article.facts or {}).get("candidate", {}).get("name") or article.title
    _update_log(run, failed_name, "skipped", f"記事作成時に除外：{reason}")
    run.params = {**(run.params or {}), "topups": int((run.params or {}).get("topups") or 0) + 1,
                  "topup_pending": pending + shortfall}
    run.status = NewsRunStatus.RESEARCHING
    run.progress = {"stage": "research", "message": f"不足分（{shortfall}件）の物件を追加で検索します…"}
    await db.delete(article)
    await db.flush()
    await job_service.create_job(  # commits (and releases the lock)
        db, await _arq(ctx),
        job_type=JobType.NEWS_RESEARCH,
        created_by=run.created_by,
        payload={"run_id": str(run.id), "topup": shortfall},
        max_attempts=2,
    )
    logger.info("Run %s: %s failed (%s); researching %s more", run.id, failed_name, reason, shortfall)
    return True


async def _fail_article(db, article: NewsArticle, prop: Optional[ConstructionProperty],
                        message: str, *, count: bool = True) -> None:
    """Mark the draft failed. ``count=False``: the failure was outside (the AI
    service, the network), so the building simply goes back to the stock."""
    article.status = NewsArticleStatus.FAILED
    article.error = message
    # A building whose draft crashed goes back to the stock; when it keeps
    # crashing it is set aside so it cannot fail run after run.
    if prop is not None and prop.status == PropertyHistoryStatus.RESERVED:
        article.property_id = None
        saved = dict(prop.candidate or {})
        failures = int(saved.get("failures") or 0) + (1 if count else 0)
        if not saved.get("sources"):  # nothing to write from later
            await db.flush()
            await db.delete(prop)
        elif failures >= MAX_STOCK_FAILURES:
            prop.status = PropertyHistoryStatus.REJECTED
            prop.note = f"記事作成のエラーが続いたため除外：{message}"
            prop.candidate = {**saved, "failures": failures}
        else:
            prop.status = PropertyHistoryStatus.STOCK
            prop.candidate = {**saved, "failures": failures}
    await db.commit()


async def on_news_job_failed(db, job: Job) -> None:
    """Called by the dispatcher when a NEWS job has used all its attempts."""
    if job.job_type == JobType.NEWS_RESEARCH:
        run_id = job.payload.get("run_id")
        run = await db.get(NewsRun, uuid.UUID(run_id)) if run_id else None
        if run is not None and job.payload.get("topup"):
            # The extra search failed; close the run with the drafts it has.
            _topup_done(run, int(job.payload["topup"]))
            run.status = NewsRunStatus.WRITING
            await db.commit()
            await finalize_run(db, run.id)
            return
        if run is not None:
            run.status = NewsRunStatus.FAILED
            run.error = job.error
            run.finished_at = _now()
            run.progress = {"stage": "done", "message": "物件の検索に失敗しました"}
        return

    article_id = job.payload.get("news_article_id")
    article = await db.get(NewsArticle, uuid.UUID(article_id)) if article_id else None
    if article is None:
        return
    if job.job_type == JobType.NEWS_ARTICLE:
        if job.payload.get("mode") == "rewrite":
            article.status = NewsArticleStatus(job.payload.get("previous_status") or "DRAFT")
            article.error = f"再生成に失敗しました：{job.error}"
            await db.commit()
            await finalize_run(db, article.run_id)  # the run may have been waiting for this draft
            return
        if article.status != NewsArticleStatus.GENERATING:
            # Settled by an earlier attempt (dropped, or the draft was written).
            await finalize_run(db, article.run_id)
            return
        prop = await db.get(ConstructionProperty, article.property_id) if article.property_id else None
        failed_id = prop.id if prop is not None else None
        outside = outside_error(job.error)
        await _fail_article(db, article, prop, job.error or "記事の作成に失敗しました", count=not outside)
        # The building itself made the draft crash: write about another one.
        # When the AI service or the network failed, a replacement would fail
        # the same way, so the run just ends with what it has.
        if outside or not await _promote_stock(
                db, None, article, "記事の作成中にエラー", exclude=[failed_id] if failed_id else ()):
            await finalize_run(db, article.run_id)
    elif job.job_type == JobType.NEWS_WORDPRESS:
        article.error = f"WordPress送信に失敗しました：{job.error}"


# --------------------------------------------------------------------------
# NEWS_WORDPRESS
# --------------------------------------------------------------------------
async def _resolve_site(db, article: NewsArticle) -> WordPressSite:
    if article.wordpress_site_id:
        site = await db.get(WordPressSite, article.wordpress_site_id)
        if site is not None and site.is_active:
            return site
    stmt = select(WordPressSite).where(WordPressSite.is_active.is_(True))
    if article.store_id:
        site = (
            await db.execute(stmt.where(WordPressSite.store_id == article.store_id).limit(1))
        ).scalar_one_or_none()
        if site is not None:
            return site
    site = (await db.execute(stmt.order_by(WordPressSite.created_at).limit(1))).scalar_one_or_none()
    if site is None:
        raise ValueError("有効なWordPress接続がありません（管理画面で店舗のWordPress接続を登録してください）")
    return site


def _media_info(media: dict) -> dict:
    sizes = (media.get("media_details") or {}).get("sizes") or {}
    medium = sizes.get("medium") or {}
    return {
        "id": media["id"],
        "url": medium.get("source_url") or media.get("source_url") or "",
        "width": medium.get("width"),
        "height": medium.get("height"),
        "size_class": "size-medium" if medium.get("source_url") else "size-full",
    }


async def _ensure_wp_image(db, article: NewsArticle, site: WordPressSite,
                           client: WordPressClient) -> Optional[dict]:
    """Upload the chosen image once per site; later saves reuse the media id."""
    image = dict(article.selected_image or {})
    if not image or article.image_status != NewsImageStatus.SELECTED or image.get("kind") == "video":
        return None
    if image.get("permitted") and await news_photos.permission_of(db, image) is None:
        raise ValueError("この写真の使用許可が取り消されています。別の画像を選んでください")
    cached = image.get("wp") or {}
    if cached.get("id") and cached.get("site_id") == str(site.id) and cached.get("url"):
        return cached
    if image.get("kind") == "upload":
        data = await storage.download_bytes(image["storage_key"])
        content_type = image.get("content_type") or "image/jpeg"
        filename = image.get("filename") or "news.jpg"
    else:
        try:
            data, content_type = await news_sources.fetch_image(image["url"], image.get("page_url"))
        except ValueError as first:
            try:
                fresh = await news_images.fresh_url(image)  # a Pixabay address that has expired
            except Exception:  # noqa: BLE001 - show why the download failed, not this
                fresh = None
            if not fresh:
                raise first
            image["url"] = fresh
            data, content_type = await news_sources.fetch_image(fresh)
        ext = {"image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(content_type, "jpg")
        filename = f"news-{str(article.id)[:8]}.{ext}"
    media = await client.upload_media(data, filename, content_type)
    info = {**_media_info(media), "site_id": str(site.id)}
    if not info["url"]:
        raise ValueError("WordPressへの画像アップロードに失敗しました（URLが返りませんでした）")
    image["wp"] = info
    article.selected_image = image  # reassign so SQLAlchemy sees the JSONB change
    # Saved at once: if a later step fails, the retry must reuse this upload
    # instead of putting the same picture into the media library again.
    await db.commit()
    return info


async def handle_news_wordpress(db, job: Job, ctx: dict | None = None) -> dict:
    article = await _load_article(db, job)
    if article.status not in (NewsArticleStatus.DRAFT, NewsArticleStatus.PUBLISHED):
        raise ValueError("下書きが完成していないためWordPressへ送信できません")
    publish = bool(job.payload.get("publish"))
    site = await _resolve_site(db, article)
    client = WordPressClient(site.base_url, site.username, decrypt_secret(site.encrypted_app_password))

    store = await db.get(Store, article.store_id) if article.store_id else None
    cfg = article_template.resolve_config(store)
    own_featured: Optional[int] = None
    if article.kind == NewsKind.STAFF_BLOG:
        # Staff blog: the photos sit inside the body, and it ends with the
        # closing sentence instead of the greeting / disclaimer frame.
        from app.workers.handlers.news_staff_blog import wordpress_content

        content, own_featured = await wordpress_content(db, article, site, client, cfg)
    else:
        media = await _ensure_wp_image(db, article, site, client)
        image_block = news_template.image_html(
            article.selected_image, media=media, alt=(article.facts or {}).get("name", "")
        ) if media else ""
        chosen = article.selected_image or {}
        if chosen.get("kind") == "video" and article.image_status == NewsImageStatus.SELECTED:
            image_block = news_template.video_html(chosen, live=True)
        content = news_template.assemble_html(
            article.body_html, day=news_sources.today_jst(), image_block=image_block, cfg=cfg
        )

    # Editing a live post must not silently unpublish it.
    wp_status = "publish" if (publish or article.status == NewsArticleStatus.PUBLISHED) else "draft"
    payload: dict = {
        "title": article.title,
        "content": content,
        "excerpt": article.excerpt or "",
        "status": wp_status,
        "categories": [settings.NEWS_CATEGORY_ID],
    }
    featured = settings.NEWS_FEATURED_MEDIA_ID
    if own_featured and await client.get_media(own_featured):
        payload["featured_media"] = own_featured
    elif featured > 0 and await client.get_media(featured):
        payload["featured_media"] = featured
    tag = news_template.store_tag(cfg) if store else ""
    if tag:
        try:
            payload["tags"] = await client.ensure_tags([tag])
        except Exception:  # noqa: BLE001
            logger.warning("Tag ensure failed for news article %s", article.id, exc_info=True)

    if article.wordpress_post_id and await client.get_post(article.wordpress_post_id):
        post = await client.update_post(article.wordpress_post_id, payload)
    else:
        post = await client.create_post(payload)
        article.wordpress_post_id = post["id"]
        await db.commit()  # a retry must update this post, never create a second one
    article.wordpress_site_id = site.id
    article.error = None
    if wp_status == "publish":
        article.status = NewsArticleStatus.PUBLISHED
        article.published_url = post.get("link") or article.published_url
        article.published_at = article.published_at or _now()
        prop = await db.get(ConstructionProperty, article.property_id) if article.property_id else None
        if prop is not None and article.published_url:
            prop.post_url = article.published_url
    await db.flush()
    return {"wordpress_post_id": article.wordpress_post_id, "status": wp_status,
            "url": post.get("link")}
