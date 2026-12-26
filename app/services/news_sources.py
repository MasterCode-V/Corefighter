"""Fetch and verify public source pages for NEWS research.

The AI proposes URLs; nothing it says is trusted until the server has fetched
the page itself and found the property's name or address in it. The fetch
date becomes the draft's 確認日.

Every URL comes from model output, so fetches are restricted to public
http(s) hosts (no loopback / private / link-local targets, checked again on
each redirect) and responses are size-capped.
"""
from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import re
import unicodedata
import socket
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.services.news_matching import (
    address_block,
    normalize_address,
    normalize_for_search,
    normalize_name,
)

logger = get_logger(__name__)

JST = timezone(timedelta(hours=9))
USER_AGENT = settings.NEWS_USER_AGENT
# HTML beyond this is ignored (pages with inline images can be huge; the text
# that names the property is near the top). PDFs must fit whole.
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 40
MAX_IMAGE_BYTES = 15 * 1024 * 1024
FETCH_TIMEOUT = 20.0

# リアルエコノミー: may be cited as a source, never used as an image source.
IMAGE_BLOCKED_DOMAINS = ("hre-net.com",)

_SCRIPT_STYLE = re.compile(r"<(script|style|noscript|svg)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_SITE = re.compile(
    r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)', re.IGNORECASE
)
_META_CHARSET = re.compile(rb'<meta[^>]+charset=["\']?([A-Za-z0-9_\-]+)', re.IGNORECASE)


def today_jst() -> date:
    return datetime.now(JST).date()


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_image_blocked(url: str) -> bool:
    host = domain_of(url)
    return any(host == d or host.endswith("." + d) for d in IMAGE_BLOCKED_DOMAINS)


def is_own_domain(url: str) -> bool:
    """Our own sites: never an independent source for a property."""
    host = domain_of(url)
    own = [d.strip().lower().removeprefix("www.") for d in settings.NEWS_OWN_DOMAINS.split(",")]
    return any(d and (host == d or host.endswith("." + d)) for d in own)


class UnsafeURLError(ValueError):
    pass


async def _assert_public(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise UnsafeURLError(f"http(s) 以外のURLは取得しません: {url[:120]}")
    host = parsed.hostname
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"ホスト名を解決できません: {host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise UnsafeURLError(f"内部ネットワークのURLは取得しません: {host}")


async def _guard_request(request: httpx.Request) -> None:
    await _assert_public(str(request.url))


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=FETCH_TIMEOUT,
        follow_redirects=True,
        max_redirects=5,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.5"},
        event_hooks={"request": [_guard_request]},
    )


async def _read_capped(resp: httpx.Response, cap: int, *, truncate: bool = False) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in resp.aiter_bytes():
        size += len(chunk)
        if size > cap and truncate:
            chunks.append(chunk[: len(chunk) - (size - cap)])
            break
        if size > cap:
            raise ValueError("ファイルサイズが大きすぎます")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode(raw: bytes, header_charset: Optional[str]) -> str:
    candidates = [header_charset]
    match = _META_CHARSET.search(raw[:4096])
    if match:
        candidates.append(match.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "cp932", "euc-jp"]
    for enc in candidates:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def html_to_text(markup: str) -> str:
    text = _SCRIPT_STYLE.sub(" ", markup or "")
    text = re.sub(r"<(br|p|div|li|h\d|tr)\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = html_lib.unescape(_TAG.sub(" ", text))
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def pdf_to_text(data: bytes) -> tuple[str, str]:
    """``(title, text)`` of a PDF (municipal notices, contract lists...)."""
    from io import BytesIO

    from pypdf import PdfReader

    reader = PdfReader(BytesIO(data))
    title = ""
    try:
        title = str((reader.metadata or {}).get("/Title") or "").strip()
    except Exception:  # noqa: BLE001 - broken metadata is common
        title = ""
    parts: list[str] = []
    for page in reader.pages[:MAX_PDF_PAGES]:
        try:
            parts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - skip unreadable pages
            continue
    text = "\n".join(_WS.sub(" ", line).strip() for part in parts for line in part.splitlines())
    return title[:200], "\n".join(line for line in text.splitlines() if line)


@dataclass
class FetchedPage:
    url: str
    ok: bool
    final_url: str = ""
    status: int = 0
    title: str = ""
    site_name: str = ""
    text: str = ""
    error: str = ""
    # The failure may pass (time-out, site down, access refused, too many
    # requests): the page was not read, which says nothing about its content.
    temporary: bool = False
    markup: str = field(default="", repr=False)


async def fetch_page(url: str, client: Optional[httpx.AsyncClient] = None) -> FetchedPage:
    own = client is None
    client = client or _client()
    try:
        async with client.stream("GET", url) as resp:
            ctype = resp.headers.get("content-type", "")
            if resp.status_code >= 400:
                return FetchedPage(url=url, ok=False, status=resp.status_code,
                                   error=f"HTTP {resp.status_code}",
                                   temporary=resp.status_code not in (404, 410))
            if "pdf" in ctype or urlparse(str(resp.url)).path.lower().endswith(".pdf"):
                raw = await _read_capped(resp, MAX_PDF_BYTES)
                title, text_content = await asyncio.to_thread(pdf_to_text, raw)
                return FetchedPage(
                    url=url, ok=True, final_url=str(resp.url), status=resp.status_code,
                    title=title or urlparse(str(resp.url)).path.rsplit("/", 1)[-1],
                    text=text_content,
                )
            if "html" not in ctype and "text" not in ctype:
                return FetchedPage(url=url, ok=False, status=resp.status_code,
                                   error=f"対応していない形式です（{ctype[:40]}）")
            raw = await _read_capped(resp, MAX_PAGE_BYTES, truncate=True)
            markup = _decode(raw, resp.charset_encoding)
            title_match = _TITLE.search(markup)
            site_match = _OG_SITE.search(markup)
            return FetchedPage(
                url=url,
                ok=True,
                final_url=str(resp.url),
                status=resp.status_code,
                title=html_lib.unescape(_WS.sub(" ", title_match.group(1)).strip()) if title_match else "",
                site_name=html_lib.unescape(site_match.group(1)).strip() if site_match else "",
                text=html_to_text(markup),
                markup=markup,
            )
    except UnsafeURLError as exc:
        return FetchedPage(url=url, ok=False, error=str(exc))
    except Exception as exc:  # noqa: BLE001 - one bad source must not fail the job
        return FetchedPage(url=url, ok=False, error=f"{type(exc).__name__}: {str(exc)[:160]}",
                           temporary=True)
    finally:
        if own:
            await client.aclose()


async def fetch_image(url: str, referer: Optional[str] = None) -> tuple[bytes, str]:
    """Download an image candidate (public hosts only, size-capped).

    ``referer`` is the page the picture sits on: many sites serve their images
    only to requests that come from their own pages."""
    if is_image_blocked(url) or is_image_blocked(referer or ""):
        raise UnsafeURLError("このサイトの画像は使用できません")
    headers = {}
    if referer and referer.startswith(("http://", "https://")):
        try:
            # Header values must be ASCII; page URLs often carry Japanese.
            headers["Referer"] = str(httpx.URL(referer))
        except Exception:
            headers = {}
    async with _client() as client:
        async with client.stream("GET", url, headers=headers) as resp:
            if resp.status_code >= 400:
                raise ValueError(f"画像の取得に失敗しました（HTTP {resp.status_code}）")
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                raise ValueError(f"画像ではありません（{ctype or '不明'}）")
            return await _read_capped(resp, MAX_IMAGE_BYTES), ctype


@dataclass
class SourceCheck:
    url: str
    verified: bool
    matched_on: str = ""
    title: str = ""
    publisher: str = ""
    checked_at: str = ""
    note: str = ""
    # Photos of the property seen on the page. Never copied: staff follow the
    # link and ask the owner first (権利者の許可が必要).
    photos: int = 0
    photo_items: list = field(default_factory=list, repr=False)  # {url, alt}, in memory only
    no_reuse: bool = False  # the page itself says 無断転載禁止 or similar
    unread: bool = False  # the page did not load this time (may load later)
    text: str = field(default="", repr=False)  # page text, kept in memory only

    def as_record(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "publisher": self.publisher,
            "checked_at": self.checked_at,
            "verified": self.verified,
            "matched_on": self.matched_on,
            "note": self.note,
            "photos": self.photos,
            "no_reuse": self.no_reuse,
        }


def page_mentions(text: str, names: Iterable[str], address: str) -> str:
    """Return what the page matched on ("名称" / "所在地") or ""."""
    haystack = normalize_for_search(text)
    for name in names:
        norm = normalize_name(name)
        if len(norm) >= 4 and norm in haystack:
            return "名称"
    # Names often carry a brand prefix the page omits; try the part after it.
    for name in names:
        norm = normalize_name(name)
        if len(norm) >= 8 and norm[len(norm) // 3:] in haystack:
            return "名称（一部）"
    block = address_block(normalize_address(address))
    # Drop the city so 北9条西24 matches pages that omit 札幌市中央区.
    tail = re.sub(r"^.*?(市|郡.+?町|町|村)", "", block)
    tail = re.sub(r"^.*?区", "", tail)
    probe = tail if len(tail) >= 4 else block
    # Only a numbered block identifies a site; a bare ward or town name
    # (「札幌市中央区」) is on thousands of unrelated pages.
    if len(probe) >= 4 and re.search(r"\d", probe) and normalize_for_search(probe) in haystack:
        return "所在地"
    return ""


_IMG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_IMG_SRC = re.compile(
    r"""(?:data-src|data-lazy-src|data-original|src)=["']([^"']+?\.(?:jpe?g|png|webp)(?:\?[^"']*)?)["']""", re.IGNORECASE)
_IMG_JUNK = re.compile(
    r"logo|icon|banner|bnr|avatar|sprite|btn|button|no[-_]?ima?ge?|/themes/|/common/|/assets/img/|ogp|"
    r"\d{2,3}x\d{2,3}\.|resize=\d{2,3}%2C|ロゴ|バナー|アイコン", re.IGNORECASE)
_NO_REUSE = re.compile(r"(無断|許可なく|承諾なく)[^。]{0,20}(転載|複製|使用|転用|引用)|転載[^。]{0,6}(禁止|禁じ|お断り)")
_PHOTO_REACH = 15_000  # characters of markup after a mention of the property


def count_photos(markup: str, names: Iterable[str]) -> int:
    return len(find_photos(markup, names))


def find_photos(markup: str, names: Iterable[str], base_url: str = "") -> list[dict]:
    """``{url, alt}`` of images that follow a mention of the property (page furniture skipped)."""
    wanted = []
    for name in names:
        core = re.sub(r"[（(]\s*仮称\s*[）)]|\s+", "", unicodedata.normalize("NFKC", name or ""))
        # Pages often drop the ending of a project name (○○新築工事 → ○○).
        core = re.sub(r"(新築工事計画|新築工事|新築計画|建設工事|建築工事|建設計画|計画|工事)$", "", core)
        if len(core) >= 4:
            wanted.append(core)
    if not wanted:
        return []
    page = unicodedata.normalize("NFKC", html_lib.unescape(_SCRIPT_STYLE.sub(" ", markup or "")))
    body = page.find("<body")
    spots = [m.start() for core in wanted
             for m in re.finditer(r"\s*".join(map(re.escape, core)), page) if m.start() > body]
    found: dict[str, dict] = {}
    for tag in _IMG.finditer(page):
        src = _IMG_SRC.search(tag.group(0))
        alt = re.search(r"""\balt=["']([^"']*)""", tag.group(0))
        # Not the whole tag: srcset lists small sizes of real photos too.
        if not src or _IMG_JUNK.search(f"{src.group(1)} {alt.group(1) if alt else ''}"):
            continue
        in_alt = any(core in re.sub(r"\s+", "", tag.group(0)) for core in wanted)
        if in_alt or any(0 < tag.start() - spot < _PHOTO_REACH for spot in spots):
            found.setdefault(src.group(1).split("?")[0], {
                "url": urljoin(base_url, src.group(1)),
                "alt": alt.group(1).strip()[:200] if alt else "",
            })
    return list(found.values())


async def check_sources(
    urls: Iterable[str], names: Iterable[str], address: str, *, limit: int = 6
) -> list[SourceCheck]:
    """Fetch up to ``limit`` distinct URLs and verify each mentions the property."""
    seen: list[str] = []
    for url in urls:
        url = (url or "").strip()
        if (url and url.startswith(("http://", "https://")) and url not in seen
                and not is_own_domain(url)):
            seen.append(url)
        if len(seen) >= limit:
            break
    names = [n for n in names if n]
    checked_at = today_jst().isoformat()
    async with _client() as client:
        pages = await asyncio.gather(*(fetch_page(u, client) for u in seen))
    results: list[SourceCheck] = []
    for page in pages:
        if not page.ok:
            results.append(SourceCheck(
                url=page.url, verified=False, checked_at=checked_at,
                publisher=domain_of(page.url), note=f"取得できませんでした（{page.error}）",
                unread=page.temporary,
            ))
            continue
        matched = page_mentions(page.text, names, address)
        photos = (find_photos(page.markup, names, page.final_url or page.url)
                  if matched.startswith("名称") and not is_image_blocked(page.url) else [])
        results.append(SourceCheck(
            url=page.url,
            verified=bool(matched),
            matched_on=matched,
            title=page.title[:200],
            publisher=page.site_name or domain_of(page.final_url or page.url),
            checked_at=checked_at,
            note="" if matched else "ページ内に物件名・所在地が見つかりませんでした",
            text=page.text if matched else "",
            photos=len(photos),
            photo_items=photos,
            no_reuse=bool(_NO_REUSE.search(page.text)),
        ))
    return results


_COMPANY_FORM = re.compile(r"(株式会社|有限会社|合同会社|合資会社|社会医療法人|医療法人|社会福祉法人|学校法人|[（(]株[）)])")
# Said about a building project; plain 新築 / 建設 also fill company lists.
_PROJECT_WORDS = re.compile(r"建設工事|新築工事|建築工事|着工|竣工|工期|建築計画|建設中|建設予定")
_SENTENCE_END = re.compile(r"[。\n]")


def company_names(*values: str) -> list[str]:
    names: list[str] = []
    for value in values:
        for part in re.split(r"[、,・/／]|共同企業体", _COMPANY_FORM.sub("、", value or "")):
            norm = normalize_for_search(re.sub(r"[（(].*?[）)]", "", part))
            if len(norm) >= 3:
                names.append(norm)
    return names


def _long_sentences(text: str) -> set[str]:
    found = (normalize_for_search(part) for part in _SENTENCE_END.split(text or ""))
    return {part for part in found if len(part) >= 25}


def independent_sources(checks: list[SourceCheck], companies: Iterable[str]) -> int:
    """How many sites really confirm the property, each in its own words.

    * A page that only shares the address (company lists, rental listings) is
      un-verified in place unless it also names the developer, builder or
      designer and talks about construction. The last verified page is never dropped this way.
    * A feed or repost repeating another page's sentences is noted, not counted.
    """
    wanted = company_names(*companies)
    for check in checks:
        if not check.verified or check.matched_on != "所在地":
            continue
        haystack = normalize_for_search(check.text)
        if any(name in haystack for name in wanted) and _PROJECT_WORDS.search(check.text):
            continue
        if any(other.verified for other in checks if other is not check):
            check.verified, check.matched_on, check.text = False, "", ""
            check.note = "所在地だけが一致したページです（この物件の情報ではない可能性）"
    seen: list[set[str]] = []
    domains: set[str] = set()
    for check in (c for c in checks if c.verified):
        sentences = _long_sentences(check.text)
        if any(len(sentences & other) >= 2 for other in seen):
            check.note, check.photos = "他の参照元と同じ文章のページです（転載・配信）", 0
            continue
        seen.append(sentences)
        domains.add(domain_of(check.url))
    return len(domains)
