"""HTML for NEWS staff-blog posts (Phase 3: articles written from staff photos).

A post is assembled at WordPress time as:

    1. body      ``NewsArticle.body_html`` — the persona's greeting, the text
                 and the photos, all editable by staff
    2. closing   ``NewsArticle.closing_line`` — 「本日も3店舗9時に…」, kept apart
                 so it can be changed for a holiday or other opening hours
    3. footer    the dial / LINE block, only when the draft's switch is on

Inside the body a photo is an ``<img>`` that points at our own copy
(``/api/v1/media/news/<article>/<file>``). When the post is sent to WordPress
each of those tags is replaced by the uploaded media's tag; an ``<img>`` that
is not one of the draft's photos (something pasted into the editor) is left
out, and the preview shows the same result.
"""
from __future__ import annotations

import html as html_lib
import re
from typing import Callable, Optional
from urllib.parse import unquote, urlsplit

from app.core.config import settings
from app.core.storage import storage
from app.services.news_template import NEWS_TEMPLATE, esc, spaced, store_cfg_phones

PHOTO_CLASS = "aligncenter cf-staff-photo"

_IMG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([a-zA-Z_:][-\w:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
_TAG = re.compile(r"<[^>]+>")
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_GONE = "\x00"
_EMPTY_WRAPPER = re.compile(
    r"<p\b[^>]*>(?:\s|&nbsp;|<br\s*/?>)*" + _GONE + r"(?:\s|&nbsp;|<br\s*/?>)*</p>\s*",
    re.IGNORECASE,
)


def options(facts: Optional[dict]) -> dict:
    """The two switches of a draft (kept in ``facts``), with their defaults."""
    facts = facts or {}
    return {
        "dial_footer": bool(facts.get("dial_footer", settings.NEWS_STAFF_BLOG_DIAL_FOOTER)),
        "featured_photo": bool(facts.get("featured_photo", settings.NEWS_STAFF_BLOG_FEATURED_PHOTO)),
    }


def default_closing() -> str:
    return settings.NEWS_STAFF_BLOG_CLOSING.strip() or "本日も3店舗9時にオープンしております。"


# --------------------------------------------------------------------------
# photos as they are kept in the editable body
# --------------------------------------------------------------------------
def photo_url(photo: dict) -> str:
    return storage.public_url(photo["storage_key"])


def thumb_url(photo: dict) -> str:
    return storage.public_url(photo.get("thumb_key") or photo["storage_key"])


def photo_alt(photo: dict) -> str:
    return (photo.get("alt") or photo.get("description") or "スタッフ撮影の写真").strip()[:80]


def photo_tag(photo: dict) -> str:
    return (
        f'<img src="{esc(photo_url(photo))}" alt="{esc(photo_alt(photo))}" '
        f'class="{PHOTO_CLASS}" data-photo="{esc(photo["id"])}" />'
    )


def photo_block(photo: dict) -> str:
    return f'<p style="text-align: center;">{photo_tag(photo)}</p>'


def rich(text: str) -> str:
    """Plain AI text as HTML: escaped, ``**x**`` in bold, line breaks kept."""
    escaped = esc(_TAG.sub("", text or "").strip())
    escaped = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", escaped)
    return escaped.replace("\n", "<br />\n")


def build_body(blocks: list[dict], photos: list[dict]) -> str:
    """The editable body from the writer's blocks. Every uploaded photo is
    shown: one the writer did not place goes to the end."""
    parts: list[str] = []
    placed: set[int] = set()
    for block in blocks:
        if block.get("text"):
            text = rich(block["text"])
            if text:
                parts.append(f"<p>{text}</p>")
        index = block.get("photo")
        if isinstance(index, int) and 1 <= index <= len(photos) and index not in placed:
            placed.add(index)
            parts.append(photo_block(photos[index - 1]))
    for index, photo in enumerate(photos, 1):
        if index not in placed:
            parts.append(photo_block(photo))
    return "\n".join(parts)


# --------------------------------------------------------------------------
# finding the photos again in a body staff have edited
# --------------------------------------------------------------------------
def _attrs(tag: str) -> dict[str, str]:
    return {
        m.group(1).lower(): html_lib.unescape(m.group(2) or m.group(3) or m.group(4) or "")
        for m in _ATTR.finditer(tag)
    }


def find_photo(tag: str, photos: list[dict]) -> Optional[dict]:
    """The draft photo an ``<img>`` tag shows, by its id or by its address."""
    attrs = _attrs(tag)
    marker = attrs.get("data-photo", "")
    if marker:
        for photo in photos:
            if photo.get("id") == marker:
                return photo
    try:
        path = unquote(urlsplit(attrs.get("src", "")).path)
    except ValueError:
        return None
    for photo in photos:
        key = photo.get("storage_key") or ""
        if key and path.endswith("/" + key):
            return photo
    return None


def _swap_images(body_html: str, photos: list[dict],
                 swap: Callable[[Optional[dict], str], Optional[str]]) -> str:
    """Rewrite every ``<img>``: ``swap(photo or None, tag)`` returns the new
    tag, or None to take the picture (and the paragraph that only held it) out."""
    def replace(match: re.Match) -> str:
        tag = match.group(0)
        new = swap(find_photo(tag, photos), tag)
        return _GONE if new is None else new

    out = _IMG.sub(replace, (body_html or "").replace(_GONE, ""))
    return _EMPTY_WRAPPER.sub("", out).replace(_GONE, "").strip()


def used_photo_ids(body_html: str, photos: list[dict]) -> list[str]:
    """Ids of the photos shown in the body, in the order they appear."""
    used: list[str] = []
    for match in _IMG.finditer(body_html or ""):
        photo = find_photo(match.group(0), photos)
        if photo is not None and photo["id"] not in used:
            used.append(photo["id"])
    return used


def render_body(body_html: str, photos: list[dict], tag_for: Callable[[dict], str]) -> str:
    """The body with each photo drawn by ``tag_for`` and every other image left out."""
    return _swap_images(
        body_html, photos, lambda photo, tag: tag_for(photo) if photo is not None else None)


def local_body(body_html: str, photos: list[dict]) -> str:
    """The body as the preview shows it (our own copies of the photos)."""
    return render_body(body_html, photos, photo_tag)


def remove_photo(body_html: str, photo: dict) -> str:
    """Take one photo out of the body; everything else stays as staff left it."""
    return _swap_images(
        body_html, [photo], lambda found, tag: None if found is not None else tag)


# --------------------------------------------------------------------------
# the finished post
# --------------------------------------------------------------------------
def closing_html(closing_line: str) -> str:
    text = esc(_TAG.sub("", closing_line or "").strip()).replace("\n", "<br />\n")
    return f"<p>{text}</p>" if text else ""


def assemble(body_html: str, closing_line: str, *, dial_footer: bool = False,
             cfg: Optional[dict] = None) -> str:
    parts = [
        (body_html or "").strip(),
        closing_html(closing_line),
        NEWS_TEMPLATE["footer_html"].format(**store_cfg_phones(cfg)) if dial_footer else "",
    ]
    # The site's NEWS design puts no space between paragraphs: without this
    # the text would touch the photos.
    return spaced("\n".join(part for part in parts if part))


def media_info(media: dict) -> dict:
    """What we keep of an uploaded WordPress media item: the size shown in the
    post (large when WordPress made one) and its dimensions."""
    details = media.get("media_details") or {}
    sizes = details.get("sizes") or {}
    for name in ("large", "medium_large"):
        size = sizes.get(name) or {}
        if size.get("source_url"):
            return {"id": media["id"], "url": size["source_url"], "width": size.get("width"),
                    "height": size.get("height"), "size_class": f"size-{name}"}
    return {"id": media["id"], "url": media.get("source_url") or "", "width": details.get("width"),
            "height": details.get("height"), "size_class": "size-full"}


def wp_photo_tag(photo: dict, media: dict) -> str:
    dims = ""
    if media.get("width") and media.get("height"):
        dims = f' width="{int(media["width"])}" height="{int(media["height"])}"'
    return (
        f'<img src="{esc(media["url"])}" alt="{esc(photo_alt(photo))}"{dims} '
        f'class="aligncenter wp-image-{int(media["id"])} {esc(media.get("size_class") or "size-full")}" />'
    )
