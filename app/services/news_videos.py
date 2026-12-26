"""YouTube videos that show the building (or building sites next to it).

A building under construction rarely has a free photo, but builders, news
channels and hobbyists film them. YouTube's terms allow showing a video with
its embeddable player, so nothing is copied: the article embeds the player and
names the channel.

Every hit is checked with YouTube's oEmbed endpoint (the video exists and its
owner allows embedding), and kept only when its title names the building, or
names the same area together with construction work. The second kind is marked
要確認: staff watch it before using it.
"""
from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import date, timedelta
from typing import Iterable, Optional

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.integrations.openai_client import UsageMeter, openai_client
from app.services.news_area import SAPPORO_WARDS, municipality_of
from app.services.news_images import display_name, station_name, town_name
from app.services.news_matching import normalize_name
from app.services.news_sources import today_jst

logger = get_logger(__name__)

OEMBED_URL = "https://www.youtube.com/oembed"
SEARCH_TIMEOUT = 45.0
MAX_CHECKED = 10
MAX_VIDEOS = 4
MAX_AGE_DAYS = 550  # older videos show the site before work started

_VIDEO_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:[^#\s]*&)?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})(?![\w-])")
_WORK = re.compile(r"建設|工事|再開発|建築中|施工|解体")
# Not about buildings, or nothing to put in a friendly shop article.
_UNSUITABLE = re.compile(
    r"延伸|地下鉄|新幹線|道路|トンネル|橋梁|死亡|死傷|事故|けが|ケガ|重体|下敷き|逮捕|違法|違反|不正|火災|火事|"
    r"爆発|倒壊|崩落|陥没|倒産|破産|訴訟|裁判|反対|中断|中止|白紙|頓挫|クマ")
# Everything downtown is "near" these: a match says nothing about our building.
_BROAD_STATIONS = {"札幌", "さっぽろ", "大通"}

BY_NAME = "動画の題名に物件名があります"


def video_id(url: str) -> str:
    match = _VIDEO_ID.search(url or "")
    return match.group(1) if match else ""


def watch_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def areas(facts: dict) -> list[tuple[str, tuple[str, ...]]]:
    """``(label, words)``: a title with all the words is about the same area.

    Town names repeat across Japan (幸町, 本町), so they need the city too.
    """
    out: list[tuple[str, tuple[str, ...]]] = []
    station = re.sub(r"^(JR|地下鉄)", "", station_name(facts.get("nearest_station") or ""))
    if station and station not in _BROAD_STATIONS:
        out.append((f"{station}駅", (f"{station}駅",)))
    address = unicodedata.normalize("NFKC", facts.get("address") or "")
    city = municipality_of(address) or municipality_of(facts.get("municipality") or "")
    stem = re.sub(r"[市町村]$", "", city)
    town = town_name(address)
    if stem and len(town) >= 2 and not re.search(r"\d", town) and town not in _BROAD_STATIONS:
        out.append((town, (town, stem)))
    if city == "札幌市":
        ward = next((w for w in SAPPORO_WARDS if w in address), "")
        if ward and ward != "中央区":  # most of the city's big sites are in 中央区
            out.append((ward, (ward, "札幌")))
    elif city:
        out.append((city, (city,)))
    return out


def relation_of(title: str, facts: dict) -> str:
    """Why the video belongs to this building ("" when it does not)."""
    plain = unicodedata.normalize("NFKC", title or "")
    if _UNSUITABLE.search(plain):
        return ""
    norm = normalize_name(title)
    for name in [facts.get("name") or "", *(facts.get("aliases") or [])]:
        core = normalize_name(display_name(name))
        if len(core) >= 5 and core in norm:
            return BY_NAME
    if _WORK.search(plain):
        for label, words in areas(facts):
            if all(word in plain for word in words):
                return f"同じ地域（{label}）の工事の動画。この建物が映っているか要確認"
    return ""


def _published(value) -> Optional[date]:
    match = re.search(r"(20\d{2})\D{1,2}(\d{1,2})\D{1,2}(\d{1,2})", str(value or ""))
    if not match:
        return None
    try:
        return date(*map(int, match.groups()))
    except ValueError:
        return None


def _prompt(facts: dict, today: date) -> str:
    name = display_name(facts.get("name") or "")
    spots = [" ".join(dict.fromkeys(reversed(words))) for _label, words in areas(facts)]
    where = "、".join(spots) or facts.get("municipality") or "札幌"
    return (
        "YouTubeの動画を探してください。\n"
        f"1) 建設中の建物「{name}」（{facts.get('address') or ''}）を撮影・紹介した動画\n"
        f"2) {where} で、{today.year}年に建設現場や工事の様子を撮影した動画（例：{where.split('、')[-1]} 建設 工事 {today.year}）\n"
        "1と2を別々に検索してください。検索結果に実際に出てきた動画だけを、次のJSONだけで答えてください"
        "（最大6件、説明文は不要。なければ空配列）。\n"
        '{"videos":[{"url":"https://www.youtube.com/watch?v=...","published":"YYYY-MM-DD"}]}'
    )


async def _oembed(client: httpx.AsyncClient, vid: str) -> Optional[dict]:
    """Title and channel from YouTube; None when missing or not embeddable."""
    try:
        resp = await client.get(OEMBED_URL, params={"format": "json", "url": watch_url(vid)})
        return resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


async def search(facts: dict, meter: Optional[UsageMeter] = None) -> list[dict]:
    """Video candidates, the building's own first. Never raises."""
    if not settings.NEWS_VIDEO_SEARCH or not settings.OPENAI_API_KEY or not facts.get("name"):
        return []
    today = today_jst()
    try:
        data, citations = await asyncio.wait_for(
            openai_client.web_research(
                "あなたは動画の調査担当です。検索で見つかった動画だけを答え、URLを作らないでください。",
                _prompt(facts, today), meter=meter, domains=("youtube.com",)),
            SEARCH_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - videos are optional
        logger.info("Video search skipped: %s", type(exc).__name__)
        return []
    rows = data.get("videos") if isinstance(data, dict) else None
    found: dict[str, Optional[date]] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and video_id(str(row.get("url") or "")):
            found.setdefault(video_id(str(row["url"])), _published(row.get("published")))
    for cite in citations:
        if video_id(cite["url"]):
            found.setdefault(video_id(cite["url"]), None)
    oldest = today - timedelta(days=MAX_AGE_DAYS)
    ids = [v for v, day in found.items() if day is None or day >= oldest][:MAX_CHECKED]
    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": settings.NEWS_USER_AGENT}) as client:
        infos = await asyncio.gather(*(_oembed(client, v) for v in ids))
    return build(zip(ids, infos), found, facts)


def build(checked: Iterable[tuple[str, Optional[dict]]], published: dict, facts: dict) -> list[dict]:
    out: list[dict] = []
    for vid, info in checked:
        relation = relation_of((info or {}).get("title") or "", facts)
        if not info or not relation:
            continue
        day = published.get(vid)
        out.append({
            "id": f"youtube-{vid}",
            "kind": "video",
            "video_id": vid,
            "url": watch_url(vid),
            "thumb_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "page_url": watch_url(vid),
            "title": str(info.get("title") or "")[:200],
            "creator": str(info.get("author_name") or "")[:120],
            "license": "YouTubeの公式プレーヤーで埋め込み",
            "license_url": "https://www.youtube.com/t/terms",
            "provider": "YouTube",
            "query": "",
            "relation": relation,
            "published": day.isoformat() if day else "",
        })
    out.sort(key=lambda v: v["published"], reverse=True)
    out.sort(key=lambda v: v["relation"] != BY_NAME)
    return out[:MAX_VIDEOS]
