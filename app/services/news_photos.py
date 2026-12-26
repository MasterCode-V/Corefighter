"""Pictures for a NEWS draft, best first.

1. The building's own photos from its verified source pages: the text and the
   image come from the same page, as a set. The page is credited as the
   source. For a site whose owner gave permission (``NewsPhotoPermission``:
   who, when, credit, terms) the agreed credit is shown instead. Images from
   リアルエコノミー are never taken.
2. YouTube videos of the building or of building sites in the same area.
3. Freely licensed photos of the area (``news_images``): taken near the site,
   the nearest station.
4. General building-site photos (Pixabay / Pexels, when a key is set).

``best_candidate`` picks the one a new draft starts with; staff can change it.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import unicodedata
from typing import Optional
from urllib.parse import unquote, urlparse

from sqlalchemy import select

from app.integrations.openai_client import UsageMeter
from app.models import NewsArticle, NewsPhotoPermission
from app.services import news_images, news_sources, news_videos

MAX_SOURCE_PHOTOS = 8
MAX_SOURCE_PAGES = 5

# Many authors share these hosts: one author's yes does not cover the others.
SHARED_HOSTS = (
    "youtube.com", "youtu.be", "x.com", "twitter.com", "instagram.com", "facebook.com", "tiktok.com",
    "note.com", "ameblo.jp", "ameba.jp", "hatenablog.com", "hatenablog.jp", "blogspot.com", "fc2.com",
    "livedoor.jp", "livedoor.blog", "google.com", "pixta.jp", "prtimes.jp", "atpress.ne.jp", "newscast.jp",
)


class PhotoPermissionError(ValueError):
    """The site cannot be registered (message is shown to staff)."""


def site_domain(value: str) -> str:
    """Host of a URL or bare domain; raises with a message staff can act on."""
    text = (value or "").strip()
    host = news_sources.domain_of(text if "://" in text else f"https://{text}")
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]+", host):
        raise PhotoPermissionError("サイトのURLを確認してください（例：https://example.jp/）")
    if news_sources.is_image_blocked(f"https://{host}"):
        raise PhotoPermissionError("リアルエコノミーの画像は使用しない決まりのため登録できません")
    if any(host == shared or host.endswith("." + shared) for shared in SHARED_HOSTS):
        raise PhotoPermissionError(
            "多くの人が使う投稿・配信サイトのため、サイト全体の許可としては登録できません。"
            "許可された写真を「写真を選ぶ」からアップロードしてください")
    return host


async def active_permissions(db) -> dict[str, NewsPhotoPermission]:
    rows = (await db.execute(
        select(NewsPhotoPermission).where(NewsPhotoPermission.is_active.is_(True)))).scalars().all()
    return {row.domain: row for row in rows}


async def permission_of(db, image: dict) -> Optional[NewsPhotoPermission]:
    """The permission a chosen photo relies on, if it is still valid."""
    return (await active_permissions(db)).get(news_sources.domain_of(image.get("page_url") or ""))


# What a photo shows, told by its alt text and file name. The sign at a site
# (看板) carries people's names and telephone numbers.
SIGN = 4
_SIGN_VIEW = re.compile(r"看板|標識|お知らせ|労災|許可票|確認済|kanban|signboard", re.I)
_VIEWS = (
    (0, re.compile(r"外観|全景|gaikan|exterior|facade", re.I)),
    (3, re.compile(r"内装|内観|客室|居室|室内|ロビー|フロント|ラウンジ|浴室|キッチン|リビング|モデルルーム|間取|"
                   r"地図|案内図|配置図|平面図|マップ|周辺|interior|lobby|madori|map", re.I)),
    (1, re.compile(r"完成予想|完成イメージ|パース|現地|現場|工事|建設|施工|鉄骨|クレーン|上棟", re.I)),
)


def view_rank(photo: dict) -> int:
    """0 outside of the building, 1 building site, 2 unknown, 3 inside or a map, ``SIGN``."""
    name = unquote(urlparse(photo.get("url") or "").path).rsplit("/", 1)[-1]
    text = unicodedata.normalize("NFKC", f"{photo.get('alt') or ''} {name}")
    if _SIGN_VIEW.search(text):
        return SIGN
    return next((rank for rank, words in _VIEWS if words.search(text)), 2)


def _source_photo(check, photo: dict, facts: dict, grant: Optional[NewsPhotoPermission]) -> dict:
    digest = hashlib.sha1(photo["url"].encode()).hexdigest()[:16]
    title = photo.get("alt") or check.title or facts.get("name") or ""
    if grant is not None:
        return {
            "id": "permit-" + digest,
            "permitted": True,
            "url": photo["url"],
            "thumb_url": photo["url"],
            "page_url": check.url,
            "title": title,
            "creator": grant.credit,
            "license": f"使用許可あり（{grant.granted_on.isoformat()}）",
            "license_url": "",
            "provider": grant.site_name or grant.domain,
            "query": grant.terms or "条件の記載なし",
            "relation": "許可済みサイトの写真。使用条件",
        }
    publisher = check.publisher or news_sources.domain_of(check.url)
    return {
        "id": "src-" + digest,
        "source_photo": True,
        "no_reuse": bool(check.no_reuse),  # the page itself says 無断転載禁止 or similar
        "url": photo["url"],
        "thumb_url": photo["url"],
        "page_url": check.url,
        "title": title,
        "creator": publisher,
        "license": "参照元ページの写真",
        "license_url": "",
        "provider": publisher,
        "query": "",
        "relation": "参照元ページの写真（本文とセット）",
    }


async def source_candidates(db, facts: dict, sources: list[dict], checks: Optional[list] = None) -> list[dict]:
    """Photos of the building on its verified source pages.

    ``checks`` are the pages the draft was just written from; without them the
    pages that had photos are read again (``sources`` are the saved records).
    """
    allowed = await active_permissions(db)
    if checks is None:
        urls = [s["url"] for s in sources if s.get("verified") and s.get("url") and (
            s.get("photos") or news_sources.domain_of(s["url"]) in allowed)]
        if not urls:
            return []
        names = [facts.get("name") or "", *(facts.get("aliases") or [])]
        checks = await news_sources.check_sources(urls, names, facts.get("address") or "", limit=MAX_SOURCE_PAGES)
    out: list[dict] = []
    seen: set[str] = set()
    for check in checks:
        if not check.verified:
            continue
        grant = allowed.get(news_sources.domain_of(check.url))
        for photo in check.photo_items:
            url = photo.get("url") or ""
            if (urlparse(url).scheme not in ("http", "https") or url in seen
                    or news_sources.is_image_blocked(url) or news_sources.is_image_blocked(check.url)):
                continue
            seen.add(url)
            rank = view_rank(photo)
            out.append({**_source_photo(check, photo, facts, grant), "rank": rank})
            if rank == SIGN:
                out[-1].update(sign=True, relation="看板の写真（氏名・電話番号が写っていないか確認してください）")
    # Agreed photos first, the building itself before its rooms. Last (shown, never
    # chosen automatically): pages that forbid reuse, and signs.
    out.sort(key=lambda c: (bool(c.get("sign")), not c.get("permitted"), bool(c.get("no_reuse")), c["rank"]))
    return out[:MAX_SOURCE_PHOTOS]


async def permitted_candidates(db, facts: dict, sources: list[dict]) -> list[dict]:
    """Only the photos from sites with a recorded permission."""
    return [c for c in await source_candidates(db, facts, sources) if c.get("permitted")]


def caption_for(candidate: dict, facts: dict) -> str:
    """One line telling readers what a photo shows when it is not the building."""
    if candidate.get("kind") == "video" or candidate.get("source_photo") or candidate.get("permitted"):
        return ""
    relation = candidate.get("relation") or ""
    if candidate.get("general"):
        return "写真はイメージです"
    if relation.startswith("所在地の近くで撮影"):
        return "写真は建設地の周辺で撮影されたものです"
    if relation.startswith("最寄り駅"):
        station = news_images.station_name(facts.get("nearest_station") or "")
        return f"写真は最寄りの{station}駅です" if station else "写真は最寄り駅の周辺です"
    if relation.startswith("所在地の地名"):
        return "写真は周辺エリアのイメージです"
    return ""


def _free_rank(candidate: dict) -> int:
    relation = candidate.get("relation") or ""
    for rank, start in enumerate(("物件名で検索", "所在地の近くで撮影", "最寄り駅")):
        if relation.startswith(start):
            return rank
    return 3


def best_candidate(candidates: list[dict]) -> Optional[dict]:
    """The picture a new draft starts with.

    The building's own photo from a source page comes first, then free photos
    (near the site, the station, others), general photos last. Never a video,
    never a photo from a page that says 無断転載禁止, never the sign at the site.
    """
    photos = [c for c in candidates
              if c.get("kind") != "video" and not c.get("no_reuse") and not c.get("sign")]
    own = [c for c in photos if c.get("permitted") or c.get("source_photo")]
    if own:
        return own[0]
    free = sorted((c for c in photos if not c.get("general")), key=_free_rank)
    general = [c for c in photos if c.get("general")]
    return (free or general or [None])[0]


async def _used_general(db) -> list[str]:
    """Ids of general photos already chosen for an article."""
    rows = (await db.execute(
        select(NewsArticle.selected_image["id"].astext).where(
            NewsArticle.selected_image["general"].astext == "true"))).scalars().all()
    return [r for r in rows if r]


async def collect(db, facts: dict, sources: list[dict], meter: Optional[UsageMeter] = None,
                  checks: Optional[list] = None) -> tuple[list[dict], list[str]]:
    """``(candidates, errors)`` from every source; errors are for staff."""
    own = await source_candidates(db, facts, sources, checks)
    (free, errors), videos, (general, general_errors) = await asyncio.gather(
        news_images.search(facts), news_videos.search(facts, meter),
        news_images.general_photos(await _used_general(db)))
    candidates = [*own, *videos, *free, *general]
    for candidate in candidates:
        caption = caption_for(candidate, facts)
        if caption:
            candidate["caption"] = caption
    return candidates, [*errors, *general_errors]
