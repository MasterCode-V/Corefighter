"""Buildings already written up in our own NEWS category (Phase 3 NEWS, Task 1).

The history table only knows the buildings this tool adopted, but the site
already has many hand-written NEWS posts about buildings under construction.
Before a candidate becomes a draft, the public NEWS posts are searched
(WordPress REST, read-only, no login) by building name and by 丁目 block:

* a post that names the building → already covered
* a post found only through the block, or a "name" that is really just an
  address (（仮称）中央区北3条東3丁目計画) → the AI compares the post with the
  candidate; "unknown" counts as covered, like the history tie-break

If the site cannot be reached the check is skipped (logged): a search outage
should not stop staff from getting drafts they review anyway.
"""
from __future__ import annotations

import asyncio
import html as html_lib
import re
import unicodedata
from dataclasses import dataclass
from typing import Optional

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.core.logging import get_logger
from app.integrations.openai_client import UsageMeter, openai_client
from app.models import WordPressSite
from app.services import news_prompts
from app.services.news_area import SAPPORO_WARDS
from app.services.news_matching import kanji_numerals_to_digits, normalize_name
from app.services.news_sources import html_to_text

logger = get_logger(__name__)

USER_AGENT = settings.NEWS_USER_AGENT
MAX_AI_POSTS = 6

# Words that say what kind of building it is, not which one.
_GENERIC = (
    "分譲マンション", "賃貸マンション", "タワーマンション", "マンション", "共同住宅", "集合住宅",
    "住宅", "複合施設", "商業施設", "施設", "ビル", "店舗", "事務所", "ホテル", "病院", "庁舎",
    "社屋", "倉庫", "工場", "棟",
)
_NAME_TRIM = re.compile(
    r"[（(]仮称[)）]|仮称|新築工事|新築計画|建設工事|建築工事|新築|工事|計画|プロジェクト|PJ$",
    re.IGNORECASE,
)


@dataclass
class ExistingPost:
    id: int
    link: str
    title: str
    date: str
    text: str  # plain text of the post, in memory only

    def label(self) -> str:
        return f"{self.title}（{self.date[:10]}）"


class NewsSite:
    """Read-only access to the public NEWS posts of our WordPress site."""

    def __init__(self, base_url: str, category_id: int) -> None:
        self.base = base_url.rstrip("/")
        self.category_id = category_id

    async def _posts(self, client: httpx.AsyncClient, **params) -> list[dict]:
        query = {
            "rest_route": "/wp/v2/posts",
            "categories": str(self.category_id),
            "status": "publish",
            **{k: str(v) for k, v in params.items()},
        }
        resp = await client.get(f"{self.base}/", params=query)
        resp.raise_for_status()
        rows = resp.json()
        return rows if isinstance(rows, list) else []

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=30.0, headers={"User-Agent": USER_AGENT},
                                 follow_redirects=True)

    async def recent_titles(self, limit: int = 150) -> list[str]:
        titles: list[str] = []
        async with self._client() as client:
            page = 1
            while len(titles) < limit:
                rows = await self._posts(client, per_page=min(100, limit), page=page,
                                         orderby="date", order="desc", _fields="title")
                titles += [_plain(r.get("title")) for r in rows]
                if len(rows) < min(100, limit):
                    break
                page += 1
        return [t for t in titles if t][:limit]

    async def search(self, terms: list[str], per_page: int = 10) -> list[ExistingPost]:
        """Posts matching any of the terms (WordPress ANDs words within a term)."""
        found: dict[int, ExistingPost] = {}
        async with self._client() as client:
            results = await asyncio.gather(*(
                self._posts(client, search=term, per_page=per_page,
                            _fields="id,link,title,date,content")
                for term in terms
            ))
        for rows in results:
            for row in rows:
                pid = row.get("id")
                if not isinstance(pid, int) or pid in found:
                    continue
                found[pid] = ExistingPost(
                    id=pid,
                    link=str(row.get("link") or ""),
                    title=_plain(row.get("title")),
                    date=str(row.get("date") or ""),
                    text=html_to_text((row.get("content") or {}).get("rendered") or ""),
                )
        return list(found.values())


def _plain(field) -> str:
    raw = field.get("rendered") if isinstance(field, dict) else field
    return html_lib.unescape(re.sub(r"<[^>]+>", "", str(raw or ""))).strip()


async def site_for(db) -> Optional[NewsSite]:
    """The NEWS site: the first active WordPress connection, else WORDPRESS_BASE_URL."""
    base = (
        await db.execute(
            select(WordPressSite.base_url)
            .where(WordPressSite.is_active.is_(True))
            .order_by(WordPressSite.created_at)
            .limit(1)
        )
    ).scalar_one_or_none() or settings.WORDPRESS_BASE_URL
    return NewsSite(base, settings.NEWS_CATEGORY_ID) if base else None


# --------------------------------------------------------------------------
# Search terms
# --------------------------------------------------------------------------
def name_terms(names: list[str]) -> list[str]:
    """Building names as WordPress search terms (project words removed)."""
    terms: list[str] = []
    for name in names:
        name = unicodedata.normalize("NFKC", name or "")
        core = re.sub(r"\s+", " ", _NAME_TRIM.sub(" ", name)).strip(" ・-")
        if len(core.replace(" ", "")) >= 3 and core not in terms:
            terms.append(core)
    return terms[:3]


def block_term(address: str) -> str:
    """The 丁目 block of an address without prefecture / city / ward (北3条東3丁目)."""
    text = unicodedata.normalize("NFKC", address or "").replace(" ", "")
    text = kanji_numerals_to_digits(re.sub(r"^(日本)?(北海道)?", "", text))
    text = text.removeprefix("札幌市")
    ward = next((w for w in SAPPORO_WARDS if text.startswith(w)), "")
    if ward:
        text = text[len(ward):]
    else:
        text = re.sub(r"^(\S{1,6}?郡)?\S{1,6}?[市町村](?=\S)", "", text, count=1)
    match = re.match(r"^(\S*?\d+丁目)", text)
    return match.group(1) if match and len(match.group(1)) >= 4 else ""


def _address_like(norm_name: str, norm_block: str) -> bool:
    """True for names that only say where (札幌市中央区北3条東3丁目, 北3条東4丁目分譲マンション)."""
    rest = norm_name.replace(norm_block, "") if norm_block else norm_name
    rest = re.sub(r"^(北海道)?(\S{1,6}?[市町村])?(\S{1,4}?区)?", "", rest)
    for word in _GENERIC:
        rest = rest.replace(word, "")
    return len(rest) < 3


def _snippet(post: ExistingPost, needles: list[str], size: int = 700) -> str:
    text = re.sub(r"\s+", " ", post.text)
    for needle in needles:
        idx = text.find(needle) if needle else -1
        if idx >= 0:
            start = max(0, idx - 250)
            return text[start:start + size]
    return text[:size]


# --------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------
# Reason returned when the AI could not be asked (outage, no credits). It is
# not a verdict: callers must not record the building as covered.
CHECK_FAILED = "自社NEWSとの照合ができませんでした（AIの応答エラー）"


async def find_covered(
    site: Optional[NewsSite], candidate: dict, meter: Optional[UsageMeter] = None,
) -> Optional[tuple[ExistingPost, str]]:
    """``(post, reason)`` when our NEWS already covers the candidate, else None."""
    if site is None:
        return None
    names = [candidate.get("name", ""), *(candidate.get("aliases") or [])]
    block = block_term(candidate.get("address", ""))
    terms = name_terms(names) + ([block] if block else [])
    if not terms:
        return None
    try:
        posts = await site.search(terms)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("NEWS duplicate check skipped (%s): %s", site.base, exc)
        return None
    if not posts:
        return None

    norm_block = normalize_name(block) if block else ""
    short_block = norm_block.removesuffix("丁目")  # posts also write 北3条東3 / 北3東3
    norm_names = [n for n in dict.fromkeys(normalize_name(x) for x in names) if len(n) >= 5]
    maybes: list[ExistingPost] = []
    for post in posts:
        title = normalize_name(post.title)
        haystack = normalize_name(f"{post.title} {post.text}")
        # Sure only when the post is about it: the name in the title, or the
        # name and the block in the text. A name mentioned in passing (近くでは
        # ○○も建設中) or a chain name (アパホテル) goes to the AI instead.
        for norm in norm_names:
            if _address_like(norm, norm_block):
                continue
            if norm in title or (norm in haystack and short_block and short_block in haystack):
                return post, "記事内に同じ物件名・所在地があります"
        maybes.append(post)

    verdicts = await _ai_compare(candidate, maybes[:MAX_AI_POSTS], [block, *names], meter)
    for post, verdict in zip(maybes, verdicts):
        if verdict == "same":
            return post, "AI判定で同じ建物の記事"
        if verdict == "error":
            return post, CHECK_FAILED
        if verdict != "different":
            return post, "AI判定で同じ建物の可能性（判定不能のため除外）"
    return None


async def _ai_compare(candidate: dict, posts: list[ExistingPost], needles: list[str],
                      meter: Optional[UsageMeter]) -> list[str]:
    if not posts:
        return []
    items = [
        {"index": i, "title": p.title, "date": p.date[:10], "excerpt": _snippet(p, needles)}
        for i, p in enumerate(posts)
    ]
    about = {k: candidate.get(k) for k in
             ("name", "aliases", "address", "building_type", "summary", "floors", "units", "completion")
             if candidate.get(k)}
    try:
        data = await openai_client.chat_json(
            news_prompts.EXISTING_POST_SYSTEM,
            news_prompts.existing_post_prompt(about, items),
            temperature=0.0, max_tokens=600, meter=meter,
        )
    except Exception as exc:  # noqa: BLE001 - no answer is not a verdict
        logger.warning("Existing-post AI check failed: %s", exc)
        return ["error"] * len(posts)
    verdicts = ["unknown"] * len(posts)
    for row in (data.get("results") or []) if isinstance(data, dict) else []:
        try:
            idx = int(row.get("index"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= idx < len(posts):
            verdicts[idx] = str(row.get("verdict") or "unknown").lower()
    return verdicts
