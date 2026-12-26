"""HTML for NEWS construction-property posts (buyersbox /news/22881 style).

A post is assembled at WordPress time as:

    1. greeting   centered H2 「【おはようございます。本日もパワトレ営業開始です。】」
                  + 「12/16(水)本日も朝9時から全店舗で営業開始です。」 (publish date)
    2. image      the chosen image + its credit line (omitted while 画像未確定)
    3. body       ``NewsArticle.body_html`` — the part staff edit
    4. footer     red disclaimer + dial / LINE block

The body is generated from AI sections and fixed lines (引用元 link, the
「○月○日時点」 note, the wire-price line), then stored so staff can edit it.
"""
from __future__ import annotations

import html as html_lib
import re
from datetime import date
from typing import Optional

from app.services.article_template import DEFAULT_TEMPLATE

GREEN = "#008000"
WEEKDAYS_JA = "月火水木金土日"

NEWS_TEMPLATE: dict = {
    "greeting_heading": "【おはようございます。本日もパワトレ営業開始です。】",
    "opening_line": "{date}本日も朝9時から全店舗で営業開始です。",
    "source_link_text": "工事の詳細な情報・引用元はこちら",
    "materials_note": (
        "※一般的な工事から想定した例であり、この現場で使用されるメーカー・品番・施工内容を"
        "断定するものではありません"
    ),
    "checked_note": "※物件情報は{date}時点で公開情報を確認した内容です。",
    "promo_html": (
        f'<p><span style="color: {GREEN};"><strong>この度電線の買取価格がUPしました。</strong></span><br />\n'
        "VVFの買取価格は道内最高値です。ご来店お待ちしております。</p>"
    ),
    "disclaimer_html": (
        '<p><span style="text-decoration: underline; color: #ff0000;"><strong>'
        "※当サイトに掲載している買取写真は、お客様から承諾を得た場合にのみ掲載しております。"
        "</strong></span></p>"
    ),
    "footer_html": (
        '<p style="text-align: left;">'
        f'<span style="color: {GREEN};"><strong>出張買取依頼専用ダイヤル</strong></span>'
        "はこちら： <b>{phone_dispatch}</b><br />\n"
        f'<span style="color: {GREEN};"><strong>パワフルトレードセンター総合ダイヤル</strong></span><br />\n'
        "最短1分カンタン査定はこちら： <b>{phone_general}</b><br />\n"
        "LINE査定もご利用ください。<br />\n"
        'LINE査定は<a href="{line_url}">こちら</a>から</p>'
    ),
}


def esc(text: Optional[str]) -> str:
    return html_lib.escape(text or "", quote=True)


# --------------------------------------------------------------------------
# blank lines between the blocks of a post
# --------------------------------------------------------------------------
# The site's NEWS design gives paragraphs no margin (its hand-written posts
# make every blank line with an empty <span></span> line). Without help, a
# post assembled here is shown as one tight block: text touching the photos.
# Each top-level block after the first therefore gets one line of space above.
BLOCK_GAP = "1.5em"       # one line of the theme's text (16px on a 24px line)
CAPTION_GAP = "0.4em"     # a credit line stays close to its picture
_ANY_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)\b([^>]*)>")
_STYLE_ATTR = re.compile(r'\bstyle\s*=\s*"([^"]*)"', re.IGNORECASE)
_BLOCK_TAGS = frozenset((
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "div", "table",
    "thead", "tbody", "tr", "td", "th", "figure", "figcaption", "pre", "section",
))


def _with_gap(name: str, attrs: str) -> str:
    style = _STYLE_ATTR.search(attrs)
    if style is None:
        return f'<{name}{attrs.rstrip()} style="margin-top: {BLOCK_GAP};">'
    css = style.group(1).strip().rstrip(";").strip()
    if "margin" in css.lower():  # the block sets its own spacing
        return f"<{name}{attrs}>"
    css = f"{css}; margin-top: {BLOCK_GAP};" if css else f"margin-top: {BLOCK_GAP};"
    return f'<{name}{attrs[:style.start()]}style="{css}"{attrs[style.end():]}>'


def spaced(html: str) -> str:
    """``html`` with a blank line between its top-level blocks."""
    html = html or ""
    out: list[str] = []
    pos = depth = blocks = 0
    for match in _ANY_TAG.finditer(html):
        closing, name, attrs = match.group(1), match.group(2).lower(), match.group(3)
        if name not in _BLOCK_TAGS:
            continue
        if closing:
            depth = max(0, depth - 1)
            continue
        if depth == 0:
            blocks += 1
            if blocks > 1:
                out += [html[pos:match.start()], _with_gap(name, attrs)]
                pos = match.end()
        depth += 1
    out.append(html[pos:])
    return "".join(out)


def short_date(day: date) -> str:
    """``12/16(水)``"""
    return f"{day.month}/{day.day}({WEEKDAYS_JA[day.weekday()]})"


def long_date(day: date) -> str:
    """``2026年12月16日``"""
    return f"{day.year}年{day.month}月{day.day}日"


def emphasize(text: str) -> str:
    """Escape plain AI text and turn ``**x**`` into green bold (reference style)."""
    escaped = esc(text).replace("\n", "<br />\n")
    return re.sub(
        r"\*\*(.+?)\*\*",
        lambda m: f'<span style="color: {GREEN};"><strong>{m.group(1)}</strong></span>',
        escaped,
    )


def highlight_name(paragraph_html: str, name: str) -> str:
    """Green-bold the first mention of the property name (if not already)."""
    if not name:
        return paragraph_html
    escaped_name = esc(name)
    if f"<strong>{escaped_name}</strong>" in paragraph_html:
        return paragraph_html
    return paragraph_html.replace(
        escaped_name,
        f'<span style="color: {GREEN};"><strong>{escaped_name}</strong></span>',
        1,
    )


def source_link(url: str) -> str:
    if not url:
        return ""
    return (
        f'<a href="{esc(url)}" target="_blank" rel="noopener">'
        f'{esc(NEWS_TEMPLATE["source_link_text"])}</a>'
    )


def build_body(sections: dict, *, name: str, primary_url: str, checked_on: date) -> str:
    """Editable body HTML from the writer's JSON sections."""
    link = source_link(primary_url)
    intro = highlight_name(emphasize(sections.get("intro", "")), name)
    works = emphasize(sections.get("general_works", ""))
    tools = emphasize(sections.get("tools", ""))
    note = esc(NEWS_TEMPLATE["materials_note"])
    disposal = emphasize(sections.get("disposal", ""))
    checked = esc(NEWS_TEMPLATE["checked_note"].format(date=long_date(checked_on)))
    parts = [
        f"<p>{link}</p>" if link else "",
        f"<p>{intro}</p>" if intro else "",
        f"<p>{works}</p>" if works and tools else "",
        f"<p>{tools or works}<br />\n{note}</p>" if tools or works else "",
        f"<p>{disposal}</p>" if disposal else "",
        f"<p>{link}<br />\n{checked}</p>" if link else f"<p>{checked}</p>",
        NEWS_TEMPLATE["promo_html"],
    ]
    return "\n".join(p for p in parts if p)


def credit_html(image: dict) -> str:
    """Attribution under the image: title, author, license, source (TASL)."""
    if image.get("kind") == "upload":
        credit = (image.get("credit") or "").strip()
        return (
            f'<p style="text-align: center; margin-top: {CAPTION_GAP};"><span style="font-size: 10pt;">{esc(credit)}</span></p>'
            if credit else ""
        )
    if image.get("permitted"):
        name = esc(image.get("creator") or image.get("provider") or "")
        return (
            f'<p style="text-align: center; margin-top: {CAPTION_GAP};"><span style="font-size: 10pt;">写真提供：'
            f'<a href="{esc(image.get("page_url"))}" target="_blank" rel="noopener">{name}</a></span></p>'
        )
    if image.get("source_photo"):  # the building's photo from the page the text came from
        name = esc(image.get("provider") or image.get("creator") or "参照元ページ")
        return (
            f'<p style="text-align: center; margin-top: {CAPTION_GAP};"><span style="font-size: 10pt;">写真出典：'
            f'<a href="{esc(image.get("page_url"))}" target="_blank" rel="noopener">{name}</a></span></p>'
        )
    title = esc(image.get("title") or "写真")
    if image.get("page_url"):
        title = f'<a href="{esc(image["page_url"])}" target="_blank" rel="noopener">{title}</a>'
    license_label = esc(image.get("license") or "")
    if image.get("license_url") and license_label:
        license_label = (
            f'<a href="{esc(image["license_url"])}" target="_blank" rel="noopener">{license_label}</a>'
        )
    pieces = [f"写真：{title}"]
    if image.get("caption"):  # tells readers the photo is not the building itself
        pieces.insert(0, f"※{esc(image['caption'])}")
    if image.get("creator") and image["creator"] not in ("表記不要", "不明"):
        pieces.append(f"撮影：{esc(image['creator'])}")
    if license_label:
        pieces.append(license_label)
    if image.get("provider"):
        pieces.append(f"出典：{esc(image['provider'])}")
    return (
        f'<p style="text-align: center; margin-top: {CAPTION_GAP};"><span style="font-size: 10pt;">'
        + "／".join(pieces)
        + "</span></p>"
    )


def image_html(image: Optional[dict], *, src: Optional[str] = None, media: Optional[dict] = None,
               alt: str = "") -> str:
    if not image:
        return ""
    if image.get("kind") == "video":
        return video_html(image)
    if media:  # uploaded to WordPress
        dims = ""
        if media.get("width") and media.get("height"):
            dims = f' width="{media["width"]}" height="{media["height"]}"'
        tag = (
            f'<img src="{esc(media["url"])}" alt="{esc(alt)}"{dims} '
            f'class="aligncenter wp-image-{media["id"]} {media.get("size_class", "size-full")}" />'
        )
    else:
        url = src or image.get("url") or ""
        if not url:
            return ""
        tag = f'<img src="{esc(url)}" alt="{esc(alt)}" class="aligncenter" />'
    return f'<p style="text-align: center;">{tag}</p>\n{credit_html(image)}'


def video_html(video: dict, *, live: bool = False) -> str:
    """YouTube's own player with the channel's name under it.

    ``live``: WordPress turns a video URL on a line of its own into the player
    (an iframe would be stripped for users without unfiltered_html).
    """
    url = esc(video.get("page_url") or video.get("url") or "")
    if live:
        player = f"\n{url}\n"
    else:
        player = (
            '<div style="max-width: 640px; margin: 0 auto; aspect-ratio: 16 / 9;">'
            f'<iframe src="https://www.youtube-nocookie.com/embed/{esc(video.get("video_id"))}" '
            f'title="{esc(video.get("title"))}" style="width: 100%; height: 100%; border: 0;" loading="lazy" '
            'referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe></div>'
        )
    return (
        f'{player}\n<p style="text-align: center; margin-top: {CAPTION_GAP};"><span style="font-size: 10pt;">'
        f'動画：<a href="{url}" target="_blank" rel="noopener">{esc(video.get("title") or "YouTube")}</a>'
        f'／提供：{esc(video.get("creator"))}（YouTube）</span></p>'
    )


def store_cfg_phones(cfg: Optional[dict] = None) -> dict:
    cfg = cfg or DEFAULT_TEMPLATE
    return {
        "phone_general": cfg.get("phone_general") or DEFAULT_TEMPLATE["phone_general"],
        "phone_dispatch": cfg.get("phone_dispatch") or DEFAULT_TEMPLATE["phone_dispatch"],
        "line_url": cfg.get("line_url") or DEFAULT_TEMPLATE["line_url"],
    }


def assemble_html(body_html: str, *, day: date, image_block: str = "",
                  cfg: Optional[dict] = None) -> str:
    parts = [
        f'<h2 style="text-align: center;">{esc(NEWS_TEMPLATE["greeting_heading"])}</h2>',
        f'<p>{esc(NEWS_TEMPLATE["opening_line"].format(date=short_date(day)))}</p>',
        image_block,
        (body_html or "").strip(),
        NEWS_TEMPLATE["disclaimer_html"],
        NEWS_TEMPLATE["footer_html"].format(**store_cfg_phones(cfg)),
    ]
    return spaced("\n".join(p for p in parts if p))


def store_tag(cfg: dict) -> str:
    label = (cfg.get("label") or "").strip()
    if not label:
        return ""
    return label if label.endswith("店") else f"{label}店"
