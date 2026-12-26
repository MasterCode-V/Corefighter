"""Duplicate detection for construction properties (Phase 3 NEWS, Task 1).

The same building is often written several ways:

* ``（仮称）北9条西24丁目計画`` → ``ファインレーベン札幌二十四軒 THE MID``
* ``札幌市中央区北九条西二十四丁目`` vs ``中央区北9条西24丁目1-2``
* full-width / half-width letters and digits, spaces, 新築工事 suffixes

Names and addresses are normalized (NFKC, kanji numerals → digits, noise
words removed) and compared with rapidfuzz. Ambiguous pairs are treated as
duplicates: skipping a real candidate costs one search result, a repeated
article is what the client asked us to prevent.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from rapidfuzz import fuzz

# Words that describe the project rather than name the building.
_NAME_NOISE = (
    "(仮称)", "仮称", "新築工事", "新築計画", "建設工事", "建築工事", "建替工事",
    "建て替え工事", "改築工事", "増築工事", "新築", "工事", "計画", "プロジェクト",
    "project", "新設",
)
_SEPARATORS = re.compile(r"[\s\u3000・･\-‐‑–—―_/／|｜,，、。.．'\"「」『』【】\[\]()（）〈〉<>~〜]+")

_KANJI_DIGITS = {
    "〇": 0, "零": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_KANJI_UNITS = {"十": 10, "百": 100, "千": 1000}
_KANJI_NUM_RE = re.compile(r"[〇零一二三四五六七八九十百千]+")


def _kanji_to_int(token: str) -> int:
    if all(ch in _KANJI_DIGITS for ch in token):  # positional: 二〇二六
        return int("".join(str(_KANJI_DIGITS[ch]) for ch in token))
    total, current = 0, 0
    for ch in token:
        if ch in _KANJI_DIGITS:
            current = _KANJI_DIGITS[ch]
        else:
            total += (current or 1) * _KANJI_UNITS[ch]
            current = 0
    return total + current


def kanji_numerals_to_digits(text: str) -> str:
    return _KANJI_NUM_RE.sub(lambda m: str(_kanji_to_int(m.group(0))), text or "")


_BLOCK_NUMERALS = re.compile(r"[〇一二三四五六七八九十]+(?=条|丁目)")


def block_digits(text: str) -> str:
    """``平岸二条十一丁目`` → ``平岸2条11丁目``. Names such as 三笠市 and 千歳市 stay."""
    return _BLOCK_NUMERALS.sub(lambda m: str(_kanji_to_int(m.group(0))), text or "")


def _base(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return kanji_numerals_to_digits(text)


def normalize_name(name: str) -> str:
    text = _base(name)
    for word in _NAME_NOISE:
        text = text.replace(word, "")
    return _SEPARATORS.sub("", text)


_ADDR_STRIP = re.compile(r"[\s\u3000・･,，、。.．'\"「」『』【】\[\]()（）〒]+")
_ADDR_DASH = re.compile(r"(?<=\d)[ー‐‑–—―−-](?=\d)")


# 「北3条東4丁目（札幌市中央区）」: the municipality written after the block.
_TRAILING_CITY = re.compile(r"^(.+?)\(([^()]{2,14}[市区町村])\)$")
# A Sapporo-style grid block without its ward: 北3条東4 / 南1条西7.
_GRID_BLOCK = re.compile(r"[東西南北]\d+条[東西南北]\d+")


def normalize_address(address: str) -> str:
    raw = unicodedata.normalize("NFKC", address or "").strip()
    trailing = _TRAILING_CITY.match(raw)
    if trailing:
        raw = trailing.group(2) + trailing.group(1)
    text = _ADDR_STRIP.sub("", _base(raw))
    text = _ADDR_DASH.sub("-", text)
    text = re.sub(r"^\d{3}-?\d{4}", "", text)  # postal code
    text = re.sub(r"^北海道", "", text)
    text = re.sub(r"(付近|周辺|地内|ほか\d*筆?|外\d*筆|他\d*筆)$", "", text)
    # 24丁目1番2号 / 24丁目1-2 / 24-1-2 → 24-1-2
    text = re.sub(r"(\d+)丁目", r"\1-", text)
    text = re.sub(r"(\d+)番地?", r"\1-", text)
    text = re.sub(r"(\d+)号", r"\1", text)
    text = re.sub(r"(\d)の(\d)", r"\1-\2", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text


def address_block(normalized_address: str) -> str:
    """Address up to the 丁目 (Sapporo grid block), e.g. ``札幌市中央区北9条西24``."""
    match = re.match(r"^(.*?\d+)(?:-|$)", normalized_address or "")
    return match.group(1) if match else (normalized_address or "")


def normalize_for_search(text: str) -> str:
    """Form used to look for a name / address inside a fetched page."""
    return _SEPARATORS.sub("", _base(text))


@dataclass
class PropertyKey:
    name: str
    address: str = ""
    aliases: Sequence[str] = ()
    ref: object = None  # the history row or candidate dict it came from

    @property
    def names(self) -> list[str]:
        out = []
        for raw in (self.name, *self.aliases):
            norm = normalize_name(raw)
            if norm and norm not in out:
                out.append(norm)
        return out

    @property
    def norm_address(self) -> str:
        return normalize_address(self.address)


def _name_match(a: str, b: str) -> tuple[bool, float]:
    if not a or not b:
        return False, 0.0
    if a == b:
        return True, 100.0
    shorter, longer = sorted((a, b), key=len)
    if len(shorter) >= 5 and shorter in longer:
        return True, 95.0
    ratio = float(fuzz.ratio(a, b))
    return ratio >= 88, ratio


def _suffix_match(a: str, b: str, min_len: int) -> bool:
    """Equal, or one ends with the other (``中央区…`` vs ``札幌市中央区…``)."""
    if not a or not b:
        return False
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= min_len and longer.endswith(shorter)


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for ca, cb in zip(a, b):
        if ca != cb:
            break
        n += 1
    return n


SAME = "same"
MAYBE = "maybe"


def compare(a: PropertyKey, b: PropertyKey) -> tuple[Optional[str], str]:
    """Classify a pair as ``SAME``, ``MAYBE`` (ask the AI) or ``None``.

    Returns ``(verdict, reason)``.
    """
    best_ratio, best_prefix = 0.0, 0
    for na in a.names:
        for nb in b.names:
            same, ratio = _name_match(na, nb)
            if same:
                return SAME, f"名称が一致（{a.name} / {b.name}）"
            best_ratio = max(best_ratio, ratio)
            best_prefix = max(best_prefix, _common_prefix(na, nb))

    addr_a, addr_b = a.norm_address, b.norm_address
    if addr_a and addr_b:
        # Same lot number → same project even if the name changed (仮称 → 正式名称).
        if re.search(r"\d+-\d+", addr_a) and _suffix_match(addr_a, addr_b, 8):
            return SAME, f"所在地が一致（{a.address}）"
        block_a, block_b = address_block(addr_a), address_block(addr_b)
        # An address with no number (「札幌市中央区」) names a whole ward, not
        # a block: it says nothing about whether two buildings are the same.
        numbered = bool(re.search(r"\d", block_a) and re.search(r"\d", block_b))
        if numbered and _suffix_match(block_a, block_b, 6):
            # Sapporo grid blocks are small; two concurrent projects in one
            # 丁目 are rare, so a shared block counts as the same property.
            return SAME, f"所在地（丁目）が一致（{a.address} / {b.address}）"
        # The same grid block where one side (or both) has no ward name: too
        # short to be sure on its own, so the AI decides with the names.
        short, long_ = sorted((block_a, block_b), key=len)
        if _GRID_BLOCK.fullmatch(short) and long_.endswith(short):
            return MAYBE, f"所在地（条・丁目）が同じ可能性（{a.address} / {b.address}）"

    # Brand + area shared, rest differs (ザ ミッド vs THE MID, or two
    # different towers of the same brand): let the AI decide.
    if best_ratio >= 70 or best_prefix >= 7:
        return MAYBE, f"名称が類似（{a.name} / {b.name}）"
    return None, ""


def find_duplicate(
    candidate: PropertyKey, pool: Iterable[PropertyKey]
) -> tuple[Optional[tuple[PropertyKey, str]], list[tuple[PropertyKey, str]]]:
    """Return ``(sure_duplicate, maybe_duplicates)``."""
    maybes: list[tuple[PropertyKey, str]] = []
    for other in pool:
        verdict, reason = compare(candidate, other)
        if verdict == SAME:
            return (other, reason), maybes
        if verdict == MAYBE:
            maybes.append((other, reason))
    return None, maybes
