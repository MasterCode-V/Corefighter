"""Text normalization, chunking and lightweight text-similarity helpers.

Used by the similarity worker (workflow 7) to reduce the weight of
product-specific tokens and fixed boilerplate before comparing articles.
"""
from __future__ import annotations

import re
from typing import Iterable, List

from rapidfuzz import fuzz

_WHITESPACE = re.compile(r"\s+")
_HTML_TAG = re.compile(r"<[^>]+>")
_PHONE = re.compile(r"0\d{1,4}[-‐－]?\d{1,4}[-‐－]?\d{3,4}")
_LINE_URL = re.compile(r"https?://line\.me/\S+", re.I)
_CTA_PHRASES = [
    "お気軽にお問い合わせ",
    "お気軽にお持ち込み",
    "お持ち込みありがとう",
    "買取価格",
    "買取速報",
    "パワフルトレードセンター",
    "パワトレ",
    "デリパワ",
    "無料査定",
    "出張買取",
    "宅配買取",
    "line公式",
    "line登録",
    "電話番号",
    "フッター",
    "関連記事",
    "experience",
]
_BOILERPLATE_LINE = re.compile(
    r"^(?:🚗)?【買取速報】.*より！?$|"
    r"^こんにちは[～〜].*パワトレギャル.*$|"
    r"^どうも、パワトレおじさん.*$",
    re.I,
)


def strip_html(text: str) -> str:
    return _HTML_TAG.sub(" ", text or "")


_BR_TAG = re.compile(r"<br\s*/?>", re.I)
_BLOCK_WITH_BREAKS = re.compile(
    r"(<(?:p|li|td|th|h[1-6])(?:\s[^>]*)?>)(.*?)(</(?:p|li|td|th|h[1-6])>)",
    re.I | re.S,
)


def preserve_body_line_breaks(html: str) -> str:
    """Keep existing ``<br>`` tags and turn bare newlines into ``<br />``.

    Editors often press Enter inside a ``<p>``; WordPress then collapses those
    newlines unless they are explicit breaks. Existing ``<br>`` / ``<br/>`` are
    normalized and never stripped.
    """
    if not html:
        return html or ""
    text = _BR_TAG.sub("<br />", html)

    def _fix_inner(match: re.Match) -> str:
        open_tag, inner, close_tag = match.group(1), match.group(2), match.group(3)
        # Avoid doubling when a break already ends the line.
        inner = re.sub(r"<br />\s*(?:\r\n|\r|\n)", "<br />", inner)
        inner = re.sub(r"(?:\r\n|\r|\n)\s*<br />", "<br />", inner)
        inner = re.sub(r"\r\n|\r|\n", "<br />", inner)
        return f"{open_tag}{inner}{close_tag}"

    text = _BLOCK_WITH_BREAKS.sub(_fix_inner, text)
    if not re.search(r"<(?:p|div|li|h[1-6])\b", text, re.I):
        text = re.sub(r"<br />\s*(?:\r\n|\r|\n)", "<br />", text)
        text = re.sub(r"(?:\r\n|\r|\n)\s*<br />", "<br />", text)
        text = re.sub(r"\r\n|\r|\n", "<br />", text)
    return text


def strip_boilerplate(text: str) -> str:
    """Remove common CTA / contact / template phrases from comparison text."""
    plain = strip_html(text or "")
    plain = _PHONE.sub(" ", plain)
    plain = _LINE_URL.sub(" ", plain)
    for phrase in _CTA_PHRASES:
        plain = re.sub(re.escape(phrase), " ", plain, flags=re.I)
    return plain


def normalize(text: str, remove_terms: Iterable[str] = ()) -> str:
    """Lowercase, strip HTML/markup/boilerplate, remove product tokens."""
    text = strip_boilerplate(text or "").lower()
    for term in remove_terms:
        if term:
            text = text.replace(term.lower(), " ")
    text = _WHITESPACE.sub(" ", text)
    return text.strip()


def extract_body_paragraphs(html: str) -> List[str]:
    """Split HTML body into paragraph texts (variable content units)."""
    if not html:
        return []
    parts = re.findall(r"<p[^>]*>(.*?)</p>", html or "", flags=re.I | re.S)
    paragraphs: List[str] = []
    for part in parts:
        plain = strip_html(part).strip()
        if not plain:
            continue
        if _BOILERPLATE_LINE.match(plain):
            continue
        paragraphs.append(plain)
    if paragraphs:
        return paragraphs
    # Fallback: plain text split on blank lines.
    fallback = [p.strip() for p in re.split(r"\n\s*\n", strip_html(html)) if p.strip()]
    return [p for p in fallback if not _BOILERPLATE_LINE.match(p)]


def paragraph_chunks(
    paragraphs: List[str],
    *,
    max_chars: int = 900,
    overlap: int = 120,
) -> List[str]:
    """Embed paragraph-by-paragraph; long paragraphs are windowed."""
    chunks: List[str] = []
    for para in paragraphs:
        para = (para or "").strip()
        if not para:
            continue
        if len(para) <= max_chars:
            chunks.append(para)
            continue
        chunks.extend(chunk_text(para, max_chars=max_chars, overlap=overlap))
    return chunks


def chunk_text(text: str, max_chars: int = 1500, overlap: int = 150) -> List[str]:
    """Split text into overlapping chunks suitable for embedding."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return chunks


def split_sentences(text: str) -> List[str]:
    parts = re.split(r"(?<=[。.!?！？\n])", text or "")
    return [p.strip() for p in parts if p.strip()]


def text_similarity(a: str, b: str) -> float:
    """Token-set ratio in the 0-1 range."""
    if not a or not b:
        return 0.0
    return fuzz.token_set_ratio(a, b) / 100.0


def sentence_overlap(a: str, b: str, threshold: float = 0.85) -> List[str]:
    """Return sentences from `a` that closely match a sentence in `b`."""
    sents_b = split_sentences(b)
    repeated: List[str] = []
    for sa in split_sentences(a):
        if len(sa) < 12:
            continue
        for sb in sents_b:
            if fuzz.ratio(sa, sb) / 100.0 >= threshold:
                repeated.append(sa)
                break
    return repeated


def cosine_to_percentage(distance: float) -> float:
    """pgvector cosine distance (0..2) -> similarity 0..1."""
    return max(0.0, 1.0 - distance)


def prepare_corpus_content(raw_content: str, remove_terms: Iterable[str] = ()) -> tuple[str, str]:
    """Return (raw_body_paragraphs_joined, normalized) for corpus indexing."""
    paragraphs = extract_body_paragraphs(raw_content)
    if not paragraphs:
        paragraphs = [strip_html(raw_content)]
    joined = "\n".join(paragraphs)
    return joined, normalize(joined, remove_terms)
