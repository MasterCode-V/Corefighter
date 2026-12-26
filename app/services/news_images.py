"""Image candidates with confirmable usage terms (Phase 3 NEWS, Task 1).

Only sources whose API states a license are searched:

* Wikimedia Commons (free licenses only: CC BY / CC BY-SA / CC0 / PD): the
  nearest station's photo category, photos taken within 500 m of the address,
  and a word search for the building's name
* Openverse, restricted to licenses that allow commercial use
* Pixabay and Pexels (only with a key): general building-site photos, offered
  last and marked as イメージ because they do not show this building

Each candidate carries 出典, author and license so the credit line can be
built. Images from リアルエコノミー (hre-net.com) are never proposed. The
photos on a building's own source pages are handled in ``news_photos``. When
nothing qualifies the draft stays 画像未確定 and staff can upload their own photo.
"""
from __future__ import annotations

import asyncio
import random
import re
import time
import unicodedata
from typing import Iterable, Optional

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.services.news_area import DOO_MUNICIPALITIES, SAPPORO_WARDS, municipality_of
from app.services.news_matching import normalize_name
from app.services.news_sources import html_to_text, is_image_blocked

logger = get_logger(__name__)

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
API_USER_AGENT = settings.NEWS_USER_AGENT
MAX_CANDIDATES = 12
NEARBY_RADIUS_M = 500
MAX_NEARBY = 6
MAX_STATION = 6
ENOUGH = 3  # with this many photos staff need not hear that a search was busy

_FREE_LICENSE = re.compile(r"^(cc[ -]?by(-sa)?|cc0|public domain|pd\b|pdm)", re.IGNORECASE)
_NON_COMMERCIAL = re.compile(r"\b(nc|nd)\b|non.?commercial|noderiv", re.IGNORECASE)
_NO_ATTRIBUTION = re.compile(r"^(cc0|public domain|pd\b|pdm)", re.IGNORECASE)
NO_CREDIT_NEEDED = "表記不要"


def _credit_name(license_name: str, *names: Optional[str]) -> Optional[str]:
    """Author to credit, ``表記不要`` for CC0/PD, None when BY licenses lack one."""
    for name in names:
        name = _clean(name, 120)
        if name:
            return name
    return NO_CREDIT_NEEDED if _NO_ATTRIBUTION.search(license_name or "") else None


def _clean(text: Optional[str], limit: int = 160) -> str:
    return html_to_text(text or "").replace("\n", " ").strip()[:limit]


def display_name(name: str) -> str:
    """Property name without 仮称 / 新築工事 for searching."""
    text = re.sub(r"[（(]\s*仮称\s*[）)]", "", name or "")
    text = re.sub(r"(新築工事|新築計画|建設工事|建築工事|計画|工事)$", "", text.strip())
    return text.strip()


def search_queries(facts: dict) -> list[tuple[str, str]]:
    """``[(query, relation)]`` — what each search is meant to find."""
    queries: list[tuple[str, str]] = []
    name = display_name(facts.get("name") or "")
    if name and len(normalize_name(name)) >= 4:
        queries.append((name, "物件名で検索"))
    station = station_name(facts.get("nearest_station") or "")
    if station:
        # 大通駅 alone also finds 久屋大通駅 (Nagoya); the city keeps it local.
        city = municipality_of(facts.get("municipality") or "") or municipality_of(facts.get("address") or "")
        area = re.sub(r"[市町村]$", "", city) or "北海道"
        queries.append((f"{station}駅 {area}", "最寄り駅名で検索"))
    else:
        # A building under construction rarely has free photos of its own, so
        # without a station the area around the address is the next best.
        town = town_name(facts.get("address") or "")
        if town:
            city = municipality_of(facts.get("address") or "") or municipality_of(facts.get("municipality") or "")
            area = re.sub(r"[市町村]$", "", city) or "北海道"
            queries.append((f"{town} {area}", "所在地の地名で検索"))
    return queries


def town_name(address: str) -> str:
    """``千歳市幸町6丁目13-1`` → ``幸町``; ``札幌市豊平区平岸2条11丁目`` → ``平岸``."""
    text = unicodedata.normalize("NFKC", address or "").replace(" ", "").replace("\u3000", "")
    text = text.removeprefix("日本").removeprefix("北海道")
    city = municipality_of(text)
    if not city:
        return ""
    if city == "札幌市" and not text.startswith("札幌市"):
        pass  # address starts with the ward
    elif city in text:
        text = text[text.index(city) + len(city):]
    else:
        return ""
    for ward in SAPPORO_WARDS:
        if text.startswith(ward):
            text = text[len(ward):]
            break
    text = re.sub(r"^大?字", "", text)
    match = re.match(r"([^\d,、・()（）\-]+?)(\d+条|\d+丁目|\d|[,、・()（）\-]|$)", text)
    if not match:
        return ""
    town = match.group(1)
    if len(town) < 2 and match.group(2).endswith("条"):
        town += match.group(2)  # 北3条 (Sapporo grid)
    return town if 2 <= len(town) <= 10 else ""


_KANA_KANJI = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
# Words that may sit right before a station name without making it another
# station (東豊線大通駅, 地下鉄大通駅); 新札幌駅 / 久屋大通駅 are other stations.
_STATION_PREFIXES = ("線", "地下鉄", "札幌", "札幌市", "市営", "JR", "市電", "北海道")


def is_other_station(title: str, station_query: str) -> bool:
    """True when ``title`` only names a different station ending in ours."""
    title = unicodedata.normalize("NFKC", title or "")
    target = unicodedata.normalize("NFKC", station_query or "")
    hits = [m.start() for m in re.finditer(re.escape(target), title)] if target else []
    if not hits:
        return False
    for start in hits:
        before = title[:start]
        if not before or not _KANA_KANJI.match(before[-1]) or before.endswith(_STATION_PREFIXES):
            return False
    return True


_LINE_NAME = re.compile(r"(地下鉄|JR|市電|札幌市電)?[^\s、,/・()]*?線")


def station_name(text: str) -> str:
    """``地下鉄東西線 南郷13丁目駅 徒歩1分`` → ``南郷13丁目``."""
    text = re.sub(r"[「」『』\"]", "", unicodedata.normalize("NFKC", text or ""))
    text = _LINE_NAME.sub(" ", text)
    match = re.search(r"([^\s、,/・()「」]+?)駅", text)
    return match.group(1).strip() if match else ""


class ImageSearchError(RuntimeError):
    pass


class OpenverseUnavailable(ImageSearchError):
    """Openverse refused (rate limit); skipped until ``_openverse_until``."""


# Openverse quota state for this process. Anonymous clients get ~10 searches a
# day, so after a 429 we stop asking until its Retry-After instead of failing
# every draft. A registered client (OPENVERSE_CLIENT_ID/SECRET) lifts the limit.
_openverse_until = 0.0
_openverse_token: tuple[str, float] = ("", 0.0)
_openverse_lock = asyncio.Lock()

# Commons: one request at a time per process, spaced out, retried while busy.
_commons_lock = asyncio.Lock()
_commons_next = 0.0  # earliest time of the next request
_commons_closed_until = 0.0  # gave up: later searches fail at once until then
COMMONS_INTERVAL = 1.5
COMMONS_RETRY_DELAYS = (2, 5)
COMMONS_LIMIT_WAIT = (20, 60)  # seconds to wait after HTTP 429: default, longest
COMMONS_BUSY = "Wikimedia Commons の検索が混雑しています"

_geocode_lock = asyncio.Lock()
_geocode_last = 0.0
_geocode_cache: dict[str, Optional[tuple[float, float]]] = {}
OPENVERSE_BUSY = "Openverse は検索回数の上限に達したため、Wikimedia Commons のみで検索しました"


def _openverse_token_url() -> str:
    return settings.OPENVERSE_API_URL.split("/v1/")[0] + "/v1/auth_tokens/token/"


async def _openverse_headers(client: httpx.AsyncClient) -> dict:
    """Bearer token for a registered Openverse client; {} when anonymous."""
    global _openverse_token
    if not (settings.OPENVERSE_CLIENT_ID and settings.OPENVERSE_CLIENT_SECRET):
        return {}
    token, expires = _openverse_token
    if not token or time.monotonic() > expires - 60:
        resp = await client.post(_openverse_token_url(), data={
            "grant_type": "client_credentials",
            "client_id": settings.OPENVERSE_CLIENT_ID,
            "client_secret": settings.OPENVERSE_CLIENT_SECRET,
        })
        resp.raise_for_status()
        data = resp.json()
        token = data.get("access_token") or ""
        _openverse_token = (token, time.monotonic() + float(data.get("expires_in") or 3600))
    return {"Authorization": f"Bearer {token}"} if token else {}


async def _commons_get(client: httpx.AsyncClient, params: dict, *, is_search: bool = True) -> dict:
    """GET the Commons API; it reports throttling as HTTP 200 + ``error``.

    Commons search turns away a share of anonymous requests with
    ``cirrussearch-too-busy-error``, more so when several arrive at once. So
    requests go out one at a time per process and a refusal is retried twice.
    After that further searches fail at once for a minute, so that a run of
    several drafts does not queue behind a search that is down. Plain lookups
    (``is_search=False``) are not affected. On HTTP 429 everyone waits as long
    as Commons asks, at most twice."""
    global _commons_next, _commons_closed_until
    async with _commons_lock:
        if is_search and time.monotonic() < _commons_closed_until:
            raise ImageSearchError(COMMONS_BUSY)
        limited = 0
        delays = iter((*COMMONS_RETRY_DELAYS, None))
        while True:
            await asyncio.sleep(max(0.0, _commons_next - time.monotonic()))
            resp = await client.get(COMMONS_API, params=params)
            _commons_next = time.monotonic() + COMMONS_INTERVAL
            if resp.status_code in (429, 503):
                limited += 1
                if limited > 2:
                    _commons_closed_until = time.monotonic() + 60
                    break
                asked = resp.headers.get("retry-after", "")
                default, longest = COMMONS_LIMIT_WAIT
                wait = min(int(asked) if asked.isdigit() else default, longest)
                logger.info("Commons request limit reached; waiting %ss", wait)
                await asyncio.sleep(wait)
                continue
            resp.raise_for_status()
            data = resp.json()
            error = data.get("error")
            if not error:
                return data
            code = str(error.get("code", ""))
            if not ("busy" in code or "ratelimit" in code or code == "maxlag"):
                raise ImageSearchError(f"Wikimedia Commons: {code}")
            delay = next(delays)
            if delay is None:
                _commons_closed_until = time.monotonic() + 60
                break
            logger.info("Commons search busy (%s); retrying in %ss", code, delay)
            await asyncio.sleep(delay + random.uniform(0, 1))
    raise ImageSearchError(COMMONS_BUSY)


async def _search_commons(client: httpx.AsyncClient, query: str, relation: str) -> list[dict]:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrnamespace": "6",
        "gsrlimit": "6",
        "prop": "imageinfo",
        "iiprop": "url|extmetadata|mime|size|user",
        "iiurlwidth": "1280",
    }
    data = await _commons_get(client, params)
    pages = ((data.get("query") or {}).get("pages") or {}).values()
    return _commons_items(sorted(pages, key=lambda p: p.get("index", 0)), query, relation)


def _commons_items(pages: list[dict], query: str, relation: str) -> list[dict]:
    """Candidates for the files whose license and author can be confirmed."""
    out: list[dict] = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        license_name = _clean((meta.get("LicenseShortName") or {}).get("value"), 60)
        if not license_name or not _FREE_LICENSE.search(license_name) or _NON_COMMERCIAL.search(license_name):
            continue
        if info.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
            continue
        image_url = info.get("thumburl") or info.get("url") or ""
        if not image_url or is_image_blocked(image_url):
            continue
        title = re.sub(r"^File:", "", page.get("title") or "")
        # CC BY needs the author: the file's own attribution text, else its
        # Artist field, else the uploader; no name → not offered.
        creator = _credit_name(
            license_name,
            (meta.get("Attribution") or {}).get("value"),
            (meta.get("Artist") or {}).get("value"),
            info.get("user"),
        )
        if creator is None:
            continue
        out.append({
            "id": f"commons:{page.get('pageid')}",
            "url": image_url,
            "thumb_url": image_url,
            "page_url": info.get("descriptionurl") or "",
            "title": _clean((meta.get("ObjectName") or {}).get("value"), 120) or title,
            "creator": creator,
            "license": license_name,
            "license_url": (meta.get("LicenseUrl") or {}).get("value") or "",
            "provider": "Wikimedia Commons",
            "query": query,
            "relation": relation,
            "width": info.get("thumbwidth") or info.get("width"),
            "height": info.get("thumbheight") or info.get("height"),
        })
    return out


def geocode_query(facts: dict) -> str:
    """Address down to the 丁目, with its city (``千歳市幸町6丁目``), else "".

    Without a 丁目 the lookup returns the middle of a whole town, which is too
    far off to call a photo "near the site"."""
    text = unicodedata.normalize("NFKC", facts.get("address") or "").replace(" ", "").replace("\u3000", "")
    text = text.removeprefix("日本").removeprefix("北海道")
    match = re.match(r"[^,、()・]*?\d+丁目", text)
    if not match:
        return ""
    block = match.group(0)
    # 幸町6丁目 alone would read as a municipality called 幸町.
    if municipality_of(block) not in DOO_MUNICIPALITIES:
        city = municipality_of(facts.get("municipality") or "")
        if city not in DOO_MUNICIPALITIES:
            return ""
        block = city + block
    return block if block.startswith(municipality_of(block)) else municipality_of(block) + block


async def _geocode(client: httpx.AsyncClient, query: str) -> Optional[tuple[float, float]]:
    """(lat, lon) of an address, or None when the match is not that town."""
    global _geocode_last
    async with _geocode_lock:  # OpenStreetMap allows one lookup per second
        if query in _geocode_cache:
            return _geocode_cache[query]
        await asyncio.sleep(max(0.0, _geocode_last + 1.1 - time.monotonic()))
        try:
            resp = await client.get(settings.NOMINATIM_URL, params={
                "q": query, "format": "json", "limit": "1", "countrycodes": "jp",
            })
        finally:
            _geocode_last = time.monotonic()
        resp.raise_for_status()
        rows = resp.json() or []
        point = None
        if rows:
            place = unicodedata.normalize("NFKC", rows[0].get("display_name") or "")
            town = town_name(query)
            # 北3条-style names are written differently there; the city is enough.
            if municipality_of(query) in place and (town in place or "条" in town):
                point = (float(rows[0]["lat"]), float(rows[0]["lon"]))
        if len(_geocode_cache) > 500:
            _geocode_cache.clear()
        _geocode_cache[query] = point
        return point


# A photo taken nearby may show a person, a meal or a drink; keep the ones whose
# title, description or categories speak of a building or a place.
_PLACE = re.compile(
    r"building|station|street|bridge|shrine|temple|church|park\b|school|universit|hotel|tower|hospital|museum|"
    r"factory|plaza|mall|store|shop|office|ward\b|skyline|architecture|construction|"
    r"ビル|駅|通り|橋|神社|寺|教会|公園|学校|大学|校舎|館|ホテル|病院|庁舎|店|広場|風景|街|工場|マンション|建設|工事", re.IGNORECASE)


def _shows_a_place(page: dict) -> bool:
    meta = ((page.get("imageinfo") or [{}])[0]).get("extmetadata") or {}
    cats = [c.get("title", "") for c in page.get("categories") or []
            if not re.search(r"photographs taken|SDC|Files |CC-|Taken with|Self-published", c.get("title", ""))]
    species = re.match(r"File:([A-Z][a-z]+ [a-z]+)\b", page.get("title") or "")
    if species and f"Category:{species.group(1)}" in cats:
        return False  # a dragonfly in the park
    words = [page.get("title") or "", _clean((meta.get("ImageDescription") or {}).get("value"), 300), *cats]
    return bool(_PLACE.search(" ".join(words)))


_STATION_DETAIL = re.compile(
    r"platform|gate|sign|ticket|kiosk|bank|atm|toilet|elevator|escalator|map|line|train|series|7-11|eleven|"
    r"concourse|midori|pudo|aicle|hokuo|bakery|cafe|sweets|plaza|shop|store|bus|jrh.?\d|locker|poster|melody|guide|form|"
    r"ekimeihyou|ホーム|改札|駅名標|時刻表|車両", re.IGNORECASE)
_STATION_OUTSIDE = re.compile(r"exit|entrance|出入口|入口|[東西南北]口|駅舎|building", re.IGNORECASE)
_STATION_WORD = re.compile(r"station|\bsta\b|eki|駅", re.IGNORECASE)
_station_cache: dict[str, list[dict]] = {}


def station_files(titles: list[str], lead: str = "") -> list[str]:
    """The file titles most likely to show the station building."""
    def rank(title: str) -> int:
        if lead and title.removeprefix("File:") == lead:  # the picture Wikipedia uses
            return 0
        if _STATION_DETAIL.search(title):
            return 4
        if _STATION_OUTSIDE.search(title):
            return 1
        return 2 if _STATION_WORD.search(title) else 3
    out: list[str] = []
    series: dict[str, int] = {}
    for title in sorted(titles, key=lambda t: (rank(t), t)):
        stem = re.sub(r"[\d\s_()\-.]+", "", re.sub(r"\.\w+$", "", title))
        if rank(title) == 4 or series.get(stem, 0) >= 2:
            continue
        series[stem] = series.get(stem, 0) + 1
        out.append(title)
    return out[:MAX_STATION + 3]  # a few spare: some may lack a usable license


async def _search_station(client: httpx.AsyncClient, station: str) -> list[dict]:
    """Photos of a station in Hokkaido, outside views first.

    Wikipedia page → Wikidata → Commons category: direct lookups, which keep
    working while Commons search is overloaded.
    """
    if station in _station_cache:
        return _station_cache[station]
    names = [station, f"{station} (北海道)", f"{station} (札幌市)"]
    resp = await client.get("https://ja.wikipedia.org/w/api.php", params={
        "action": "query", "format": "json", "formatversion": "2", "redirects": "1",
        "titles": "|".join(names), "prop": "pageprops|coordinates|pageimages",
        "ppprop": "wikibase_item", "colimit": "max", "piprop": "name", "pilimit": "max"})
    resp.raise_for_status()
    item = lead = ""
    for page in (resp.json().get("query") or {}).get("pages") or []:
        lat = ((page.get("coordinates") or [{}])[0]).get("lat") or 0
        if 41.3 < lat < 45.6:  # the same name exists elsewhere (千歳駅)
            item = (page.get("pageprops") or {}).get("wikibase_item") or ""
            lead = (page.get("pageimage") or "").replace("_", " ")  # usually the station building
            break
    items: list[dict] = []
    if item:
        resp = await client.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbgetclaims", "format": "json", "entity": item, "property": "P373"})
        resp.raise_for_status()
        claims = (resp.json().get("claims") or {}).get("P373") or []
        category = (((claims[0] if claims else {}).get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if category:
            data = await _commons_get(client, {
                "action": "query", "format": "json", "list": "categorymembers",
                "cmtitle": f"Category:{category}", "cmtype": "file", "cmlimit": "500",
            }, is_search=False)
            titles = station_files(
                [m.get("title") or "" for m in (data.get("query") or {}).get("categorymembers") or []], lead)
            if titles:
                data = await _commons_get(client, {
                    "action": "query", "format": "json", "titles": "|".join(titles),
                    "prop": "imageinfo", "iiprop": "url|extmetadata|mime|size|user", "iiurlwidth": "1280",
                }, is_search=False)
                pages = {p.get("title"): p for p in ((data.get("query") or {}).get("pages") or {}).values()}
                items = _commons_items([pages[t] for t in titles if t in pages], station, "最寄り駅の写真")[:MAX_STATION]
    _station_cache[station] = items
    return items


async def _station_or_words(client: httpx.AsyncClient, query: str, relation: str) -> list[dict]:
    station = re.sub(r"^(JR|地下鉄)", "", query.split()[0])
    try:
        items = await _search_station(client, station)
    except (httpx.HTTPError, ValueError, ImageSearchError) as exc:
        logger.info("Station lookup failed (%s): %s", station, exc)
        items = []
    return items or await _search_commons(client, query, relation)


async def _search_nearby(client: httpx.AsyncClient, address: str) -> list[dict]:
    """Commons photos whose own location data is near the address, nearest first."""
    point = await _geocode(client, address)
    if point is None:
        return []
    where = f"{point[0]}|{point[1]}"
    data = await _commons_get(client, {
        "action": "query",
        "format": "json",
        "generator": "geosearch",
        "ggscoord": where,
        "ggsradius": str(NEARBY_RADIUS_M),
        "ggsnamespace": "6",
        "ggslimit": "50",
        "prop": "imageinfo|coordinates|categories",
        "cllimit": "max",
        "codistancefrompoint": where,
        "colimit": "max",
        "iiprop": "url|extmetadata|mime|size|user",
        "iiurlwidth": "1280",
    })
    pages = list(((data.get("query") or {}).get("pages") or {}).values())
    far = float(NEARBY_RADIUS_M)
    dist = {p.get("pageid"): float(((p.get("coordinates") or [{}])[0]).get("dist") or far) for p in pages}
    out: list[dict] = []
    series: dict[str, int] = {}
    for page in sorted(pages, key=lambda p: dist[p.get("pageid")]):
        # One visitor often uploads a dozen shots of the same thing.
        stem = re.sub(r"[\d\s_()\-.]+", "", re.sub(r"\.\w+$", "", page.get("title") or ""))
        if series.get(stem, 0) >= 2:
            continue
        if not _shows_a_place(page):
            continue
        metres = int(round(dist[page.get("pageid")], -1))
        items = _commons_items([page], address, f"所在地の近くで撮影（約{metres}m）")
        if items:
            series[stem] = series.get(stem, 0) + 1
            out += items
        if len(out) >= MAX_NEARBY:
            break
    return out


def _openverse_license_label(item: dict) -> str:
    lic = (item.get("license") or "").lower()
    version = item.get("license_version") or ""
    if lic in ("cc0",):
        return "CC0 1.0"
    if lic in ("pdm",):
        return "Public Domain Mark"
    return f"CC {lic.upper()} {version}".strip()


async def _search_openverse(client: httpx.AsyncClient, query: str, relation: str) -> list[dict]:
    global _openverse_until
    params = {"q": query, "license_type": "commercial", "page_size": "6", "mature": "false"}
    # One request at a time per process: parallel drafts would burn the quota.
    async with _openverse_lock:
        if time.monotonic() < _openverse_until:
            raise OpenverseUnavailable(OPENVERSE_BUSY)
        resp = await client.get(
            settings.OPENVERSE_API_URL, params=params, headers=await _openverse_headers(client)
        )
        if resp.status_code == 429:
            try:
                wait = float(resp.headers.get("retry-after") or 600)
            except ValueError:
                wait = 600.0
            _openverse_until = time.monotonic() + min(max(wait, 60.0), 86400.0)
            logger.info("Openverse rate limited; skipping it for %.0f s", wait)
            raise OpenverseUnavailable(OPENVERSE_BUSY)
    resp.raise_for_status()
    out: list[dict] = []
    for item in resp.json().get("results") or []:
        # Commons is searched directly (richer metadata); skip its mirror here.
        if (item.get("source") or item.get("provider")) == "wikimedia":
            continue
        url = item.get("url") or ""
        landing = item.get("foreign_landing_url") or ""
        if not url or is_image_blocked(url) or is_image_blocked(landing):
            continue
        license_label = _openverse_license_label(item)
        creator = _credit_name(license_label, item.get("creator"))
        if creator is None:
            continue
        out.append({
            "id": f"openverse:{item.get('id')}",
            "url": url,
            "thumb_url": item.get("thumbnail") or url,
            "page_url": landing,
            "title": _clean(item.get("title"), 120) or "（無題）",
            "creator": creator,
            "license": license_label,
            "license_url": item.get("license_url") or "",
            "provider": f"Openverse（{item.get('source') or item.get('provider') or ''}）",
            "query": query,
            "relation": relation,
            "width": item.get("width"),
            "height": item.get("height"),
        })
    return out


async def find_candidates(facts: dict) -> list[dict]:
    return (await search(facts))[0]


async def search(facts: dict) -> tuple[list[dict], list[str]]:
    """Search every provider for every query; never raises.

    Returns ``(candidates, errors)``; errors are short messages for staff
    (e.g. a provider was busy) so they know a re-search may find more.
    """
    queries = search_queries(facts)
    address = geocode_query(facts) if settings.NOMINATIM_URL else ""
    if address:  # photos near the spot beat a word search for the town name
        queries = [q for q in queries if q[1] != "所在地の地名で検索"]
    if not queries and not address:
        return [], []
    async with httpx.AsyncClient(
        timeout=20.0, headers={"User-Agent": API_USER_AGENT}, follow_redirects=True
    ) as client:
        tasks = []
        for query, relation in queries:
            by_station = relation == "最寄り駅名で検索"
            tasks.append((_station_or_words if by_station else _search_commons)(client, query, relation))
            tasks.append(_search_openverse(client, query, relation))
        if address:
            tasks.append(_search_nearby(client, address))
        results = await asyncio.gather(*tasks, return_exceptions=True)
    candidates: list[dict] = []
    errors: list[str] = []
    seen: set[str] = set()
    for result in results:
        if isinstance(result, Exception):
            if not isinstance(result, OpenverseUnavailable):
                logger.warning("Image search failed: %s", result)
            if isinstance(result, ImageSearchError):
                message = str(result)
            elif isinstance(result, httpx.HTTPStatusError):
                host = result.request.url.host
                message = f"画像検索に失敗しました（{host} HTTP {result.response.status_code}）"
            else:
                message = f"画像検索に失敗しました（{type(result).__name__}）"
            if message not in errors:
                errors.append(message)
            continue
        for item in result:
            if item.get("relation") == "最寄り駅名で検索" and is_other_station(item["title"], item["query"].split()[0]):
                continue
            key = item["url"].split("?")[0]
            if key in seen:
                continue
            seen.add(key)
            candidates.append(item)
    if len(candidates) >= ENOUGH:
        errors = [e for e in errors if e not in (COMMONS_BUSY, OPENVERSE_BUSY)]
    return candidates[:MAX_CANDIDATES], errors


# --------------------------------------------------------------------------
# general photos (Pixabay, Pexels): a building site in general, not this one
# --------------------------------------------------------------------------
PIXABAY_API = "https://pixabay.com/api/"
PEXELS_API = "https://api.pexels.com/v1/search"
GENERAL_RELATION = "建設現場の一般的な写真（イメージ）"
GENERAL_QUERIES = ("建設現場", "クレーン 工事", "ビル 建設中", "工事現場 足場")
MAX_GENERAL = 4


async def _search_pixabay(client: httpx.AsyncClient, query: str) -> list[dict]:
    resp = await client.get(PIXABAY_API, params={
        "key": settings.PIXABAY_API_KEY, "q": query, "lang": "ja", "image_type": "photo",
        "orientation": "horizontal", "safesearch": "true", "per_page": "30",
    })
    resp.raise_for_status()
    out: list[dict] = []
    for hit in resp.json().get("hits") or []:
        url = hit.get("largeImageURL") or hit.get("webformatURL") or ""
        if not url or not hit.get("id"):
            continue
        out.append({
            "id": f"pixabay:{hit['id']}",
            "general": True,
            "url": url,
            "thumb_url": hit.get("webformatURL") or hit.get("previewURL") or url,
            "page_url": hit.get("pageURL") or "",
            "title": _clean(hit.get("tags"), 120) or "建設現場",
            "creator": _clean(hit.get("user"), 80) or NO_CREDIT_NEEDED,
            "license": "Pixabay Content License",
            "license_url": "https://pixabay.com/service/license-summary/",
            "provider": "Pixabay",
            "query": query,
            "relation": GENERAL_RELATION,
            "width": hit.get("imageWidth"),
            "height": hit.get("imageHeight"),
        })
    return out


async def _search_pexels(client: httpx.AsyncClient, query: str) -> list[dict]:
    resp = await client.get(
        PEXELS_API,
        params={"query": query, "per_page": "30", "orientation": "landscape", "locale": "ja-JP"},
        headers={"Authorization": settings.PEXELS_API_KEY},
    )
    resp.raise_for_status()
    out: list[dict] = []
    for photo in resp.json().get("photos") or []:
        src = photo.get("src") or {}
        url = src.get("large2x") or src.get("large") or src.get("original") or ""
        if not url or not photo.get("id"):
            continue
        out.append({
            "id": f"pexels:{photo['id']}",
            "general": True,
            "url": url,
            "thumb_url": src.get("medium") or url,
            "page_url": photo.get("url") or "",
            "title": _clean(photo.get("alt"), 120) or "建設現場",
            "creator": _clean(photo.get("photographer"), 80) or NO_CREDIT_NEEDED,
            "license": "Pexels License",
            "license_url": "https://www.pexels.com/license/",
            "provider": "Pexels",
            "query": query,
            "relation": GENERAL_RELATION,
            "width": photo.get("width"),
            "height": photo.get("height"),
        })
    return out


async def general_photos(used: Iterable[str] = ()) -> tuple[list[dict], list[str]]:
    """A few general building-site photos, different ones each time.

    ``used`` holds the ids already shown in other articles, so the same crane
    does not turn up in every post. Off until a key is set; never raises.
    """
    searches = []
    if settings.PIXABAY_API_KEY:
        searches.append(_search_pixabay)
    if settings.PEXELS_API_KEY:
        searches.append(_search_pexels)
    if not searches:
        return [], []
    query = random.choice(GENERAL_QUERIES)
    async with httpx.AsyncClient(
        timeout=20.0, headers={"User-Agent": API_USER_AGENT}, follow_redirects=True
    ) as client:
        results = await asyncio.gather(*(s(client, query) for s in searches), return_exceptions=True)
    taken = set(used)
    found: list[dict] = []
    errors: list[str] = []
    for result in results:
        if isinstance(result, Exception):
            logger.warning("General photo search failed: %s", result)
            errors.append(f"一般写真の検索に失敗しました（{type(result).__name__}）")
            continue
        found += [item for item in result if item["id"] not in taken]
    random.shuffle(found)
    return found[:MAX_GENERAL], errors


async def fresh_url(image: dict) -> Optional[str]:
    """A new download address for a Pixabay photo (its addresses stop working
    after a while); None for anything else."""
    photo_id = str(image.get("id") or "")
    if not photo_id.startswith("pixabay:") or not settings.PIXABAY_API_KEY:
        return None
    async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": API_USER_AGENT}) as client:
        resp = await client.get(PIXABAY_API, params={"key": settings.PIXABAY_API_KEY,
                                                     "id": photo_id.split(":", 1)[1]})
        resp.raise_for_status()
        hits = resp.json().get("hits") or []
    return (hits[0].get("largeImageURL") or hits[0].get("webformatURL")) if hits else None
