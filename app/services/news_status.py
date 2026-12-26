"""Is a building under construction right now? (Phase 3 NEWS, Task 1)

What the AI says about dates is not enough: the pages it read are often plans,
or many months old. A building is written about only when its source pages show
both of these:

* Work has BEGUN. A page says so (着工しました, 建設中, 進捗率 …) or gives a start
  date that has passed, or the building is due within half a year and its
  builder is named. A planned start proves nothing, and neither does the sign
  at the site (建築計画のお知らせ).
* It is NOT FINISHED. Its completion month (竣工) comes after this month. When
  only the opening, move-in or hand-over month is known, that must be more than
  ``OPENING_LEAD`` months ahead: a building is ready before it opens.

``judge`` applies both rules to the pages ``news_sources.check_sources`` read.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Iterator, Optional

from app.services.news_matching import block_digits, normalize_for_search
from app.services.news_sources import SourceCheck, company_names, domain_of

OPENING_LEAD = 2      # opens within this many months: the building itself is (almost) finished
DUE_SOON_MONTHS = 6   # due this soon, with its builder named: it is being built
PROGRESS_MONTHS = 6   # a progress report older than this is not news any more
DATE_FACTS = ("construction_start", "completion", "opening", "progress")

Month = tuple[int, int]


# --------------------------------------------------------------------------
# dates in a text
# --------------------------------------------------------------------------
# The same year written twice: 2026（令和8）年, 2026年（令和8年）, 令和8年（2026年）.
_BOTH_ERAS = re.compile(
    r"(20\d{2})\s*年?\s*[（(]\s*令和\s*(?:元|\d{1,2})\s*年?\s*[）)]\s*年?"
    r"|令和\s*(?:元|\d{1,2})\s*年?\s*[（(]\s*(20\d{2})\s*年?\s*[）)]\s*年?")
_REIWA = re.compile(r"(?:令和|(?<![A-Za-z0-9])[RＲ])\s*(元|\d{1,2})\s*(年|[./](?=\s*\d))")


def western(text: Optional[str]) -> str:
    """``令和8年1月`` → ``2026年1月`` (also 令和元年 and R8.1)."""
    text = _BOTH_ERAS.sub(lambda m: f"{m.group(1) or m.group(2)}年", text or "")
    return _REIWA.sub(
        lambda m: f"{2018 + (1 if m.group(1) == '元' else int(m.group(1)))}{m.group(2)}", text)


def plain(text: Optional[str]) -> str:
    """Text as it is searched here: half-width, no spaces, years in 西暦, 2条11丁目."""
    return western(block_digits(re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))))


_SEASON_START = {"春": 3, "夏": 6, "秋": 9, "冬": 12}
_SEASON_END = {"春": 6, "夏": 9, "秋": 11}


def latest_month(text: Optional[str]) -> Optional[Month]:
    """Latest (year, month) named in a completion text.

    A bare year, 年末 or 年内 counts as December and 年度 as March of the next
    year, so an unclear date never ends earlier than it could."""
    text = western(unicodedata.normalize("NFKC", text or ""))
    found: list[Month] = []
    for y, m in re.findall(r"(20\d{2})\s*(?:年|[/.\-])\s*(\d{1,2})(?!\d)", text):
        if 1 <= int(m) <= 12:
            found.append((int(y), int(m)))
    for y in re.findall(r"(20\d{2})年度", text):
        found.append((int(y) + 1, 3))
    for y, season in re.findall(r"(20\d{2})年\s*(春|夏|秋|冬)", text):
        found.append((int(y) + 1, 2) if season == "冬" else (int(y), _SEASON_END[season]))
    for y in re.findall(r"(20\d{2})年(?!\s*\d|度|\s*[春夏秋冬])", text):
        found.append((int(y), 12))
    return max(found) if found else None


def earliest_month(text: Optional[str]) -> Optional[Month]:
    """Earliest (year, month) named in a start text.

    The opposite reading of ``latest_month``: a bare year counts as January
    and 年度 as April, and of a range (2026年3月〜2028年2月) the first date is
    the start. So work that may have begun is never taken for "not started"."""
    text = western(unicodedata.normalize("NFKC", text or ""))
    found: list[Month] = []
    for y, m in re.findall(r"(20\d{2})\s*(?:年|[/.\-])\s*(\d{1,2})(?!\d)", text):
        if 1 <= int(m) <= 12:
            found.append((int(y), int(m)))
    for y in re.findall(r"(20\d{2})年度", text):
        found.append((int(y), 4))
    for y, season in re.findall(r"(20\d{2})年\s*(春|夏|秋|冬)", text):
        found.append((int(y), _SEASON_START[season]))
    for y in re.findall(r"(20\d{2})年(?!\s*\d|度|\s*[春夏秋冬])", text):
        found.append((int(y), 1))
    return min(found) if found else None


def months_ahead(month: Month, today: date) -> int:
    """0 = this month, negative = past."""
    return (month[0] - today.year) * 12 + month[1] - today.month


def month_in(year: int, month: int, text: str) -> bool:
    """A page states this month: 2027年2月, 2027/2, 27年2月 (``text`` comes from ``plain``)."""
    return bool(re.search(
        rf"(?:{year}(?:年|[/.\-])|(?<!\d){year % 100}年)0?{month}(?!\d)", text))


# --------------------------------------------------------------------------
# finished, going by the dates alone
# --------------------------------------------------------------------------
_STATUS_OUT = ("竣工済", "完成済", "開業済", "中止")
_NOT_BEGUN = ("着工前", "未着工", "計画中")
_DONE_WORDS = re.compile(r"竣工(済|しました|した)|完成(済|しました|した)|開業(済|しました|した|$|（|\()|"
                         r"オープン(済|しました|した)|運営開始|入居開始|引[きっ]?渡し済")
_DELAY_WORDS = re.compile(r"延期|遅れ|遅延|延び|ずれ込|見直し|再延長|工期変更")
_END = r"竣工|しゅん工|完成(?!予想|イメージ)|完工|建築年月|築年月"
_OPEN = r"開業|オープン|OPEN|開院|開館|開所|開設|開校|入居|引き?渡し?|供用|営業開始|運営開始"


def _is_opening(text: Optional[str]) -> bool:
    """「2027年1月下旬（開業予定）」: the day it opens, not the day it is completed."""
    words = plain(text)
    return bool(re.search(_OPEN, words, re.I)) and not re.search(_END, words)


def not_begun(status: Optional[str]) -> bool:
    """The AI itself says that work has not started."""
    status = unicodedata.normalize("NFKC", status or "")
    return any(word in status for word in _NOT_BEGUN)


def finished_reason(status: Optional[str], completion: Optional[str], progress: Optional[str],
                    today: date, opening: Optional[str] = "") -> Optional[str]:
    """Why a building is no longer "under construction", or None.

    A completion month that has come counts as finished unless the texts
    mention a delay: the sources are often older than that month, so "工事中"
    can no longer be confirmed. An opening date is not a completion date; when
    it is all there is, a building that opens soon counts as finished too."""
    status = unicodedata.normalize("NFKC", status or "")
    if any(word in status for word in _STATUS_OUT):
        return f"工事中ではありません（{status}）"
    if _is_opening(completion):
        completion, opening = "", opening or completion
    text = unicodedata.normalize("NFKC", f"{completion or ''} {opening or ''} {progress or ''}").strip()
    done, delayed = _DONE_WORDS.search(text), _DELAY_WORDS.search(text)
    ends, opens = latest_month(completion), latest_month(opening)
    if ends and months_ahead(ends, today) <= 0:
        if done:
            return f"竣工・開業済みの可能性（竣工 {completion}）"
        if delayed:
            return None
        when = "を過ぎている" if months_ahead(ends, today) < 0 else "が今月の"
        return f"竣工予定（{completion}）{when}ため、完成済みの可能性があります"
    if opens and not delayed:
        if months_ahead(opens, today) < 0:
            return f"開業・入居開始（{opening}）を過ぎているため、完成済みの可能性があります"
        if ends is None and months_ahead(opens, today) <= OPENING_LEAD:
            return f"開業・入居開始（{opening}）が近いため、建物は完成済みの可能性があります"
    return None


# --------------------------------------------------------------------------
# reading the source pages
# --------------------------------------------------------------------------
# The sign at a site announces a plan. Pages that only copy such signs never
# show that work has begun (they even list "2025年2月に着工した物件").
_SIGN_PAGE = re.compile(r"建築計画(?:のお知らせ|を公開中|概要)|看板情報|お知らせ看板|看板データベース")
_SIGN_SITES = ("kenchiku-keikaku.co.jp", "kdb.tokyo", "kensetsu-databank.co.jp")
# リアルエコノミー reports from those signs: a period given there is the plan.
_PLAN_SITES = ("hre-net.com",)
_ENDINGS = re.compile(r"(新築工事計画|新築工事|新築計画|建設工事|建築工事|建設計画|計画|工事)$")


# Words that say what kind of building it is, not which one.
_KIND = re.compile(
    r"大規模|大型|中規模|高層|高級|省エネ|新築|新設|賃貸|分譲|複合|総合|多目的|木造|市営|町営|道営|公営|マンション|アパート|"
    r"レジデンス|共同|住宅|団地|ホテル|旅館|ヴィラ|リゾート|新?病院|医院|クリニック|介護|福祉|特別養護|老人ホーム|施設|ビル|"
    r"庁舎|学校|校舎|保育園|幼稚園|店舗|商業|テナント|オフィス|事務所|工場|倉庫|物流|センター|展示場|プロジェクト|"
    r"工事再開中|工事中|建設中|計画中|計画|工事|棟|[・、\s]")


def without_kind(name: Optional[str]) -> str:
    """The name without brackets that only describe it: 月寒…展示場（大規模展示場） → 月寒…展示場."""
    text = re.sub(r"[（(]([^（）()]+)[）)]", lambda m: m.group(0) if _KIND.sub("", m.group(1)) else "", name or "").strip()
    return text if _KIND.sub("", core_name(text)) else (name or "").strip()


def core_name(name: Optional[str]) -> str:
    """What pages really call a building: no 仮称, no spaces, no 新築工事."""
    text = re.sub(r"\(仮称?\)", "", plain(name))
    text = re.sub(r"\([^()]*\)$", "", text)  # 桑園B街区住宅棟(賃貸)
    return _ENDINGS.sub("", text)


def name_words(name: Optional[str]) -> list[str]:
    return [w for w in re.split(r"[\s・、,/／|（）()「」『』]+", unicodedata.normalize("NFKC", name or "")) if w]


@dataclass
class _Page:
    check: SourceCheck
    title: str
    text: str
    cores: list[str]  # what pages call the building
    own: bool   # the page is about this building only: its title names it
    spots: list[tuple[int, int]]  # where the text names the building (or its block)
    sign: bool  # copies the sign at the site: a plan
    plan: bool  # reports from such signs

    def after(self, reach: int) -> Iterator[str]:
        """The text that follows each mention of the building."""
        done = 0
        for start, end in self.spots:
            if end + reach > done:  # mentions close together share one window
                yield self.text[max(start, done - 60):end + reach]
                done = end + reach


def address_words(address: Optional[str]) -> str:
    """``札幌市豊平区平岸2条11丁目3-5`` → ``平岸2条11丁目`` ("" without a 丁目)."""
    match = re.match(r"(?:北海道)?(?:[^\d]*?市)?(?:[^\d]{1,3}?区)?(.*?\d+丁目)", plain(address))
    return match.group(1) if match and len(match.group(1)) >= 5 else ""


def _read(checks: Iterable[SourceCheck], names: Iterable[str], address: Optional[str]) -> list[_Page]:
    names = [n for n in names if n]
    cores = [c for c in dict.fromkeys(core_name(n) for n in names) if len(c) >= 4 and _KIND.sub("", c)]
    block = address_words(address)
    pages: list[_Page] = []
    for check in checks:
        if not check.verified:
            continue
        title, text = plain(check.title), plain(check.text)
        bare = re.sub(r"\(仮称?\)", "", title)
        own = any(core in bare for core in cores)
        for name in names if not own else ():
            # 「脳神経内科かしわば病院 新築移転」 on a page titled 「新築移転特設ページ｜脳神経内科…」
            words = [w for w in map(plain, name_words(name)) if len(w) >= 3]
            own = own or (len(words) >= 2 and max(map(len, words)) >= 6 and all(w in bare for w in words))
        spots = sorted({m.span() for core in cores for m in re.finditer(re.escape(core), text)})
        if not spots and block:
            spots = [m.span() for m in re.finditer(re.escape(block), text)]
        host = domain_of(check.url)
        pages.append(_Page(
            check=check, title=title, text=text, cores=cores, own=own, spots=spots,
            sign=bool(_SIGN_PAGE.search(title)) or host.endswith(_SIGN_SITES),
            plan=host.endswith(_PLAN_SITES),
        ))
    return pages


# ---- which date is which --------------------------------------------------
# Never half a date (2026年9月 of 2026年9月30日): what follows it would be misread.
_DATE = (r"(20\d{2})(?:年|[/.])(\d{1,2})(?!\d)(?:月(?:\d{1,2}日|上旬|中旬|下旬|初旬|末|(?![\d上中下初末]))"
         r"|[/.]\d{1,2}(?!\d)|(?![\d月/.]))")
_ANY_DATE = re.compile(rf"{_DATE}|20\d{{2}}年(?:度|末|内|[春夏秋冬])")
_LABEL_BEFORE = re.compile(
    rf".*(?:(?P<end>{_END})|(?P<open>{_OPEN}))(?:開始|可能)?(?:予定)?(?:年月日|年月|日|時期)?[^\d。]{{0,6}}$", re.I)
_LABEL_AFTER = re.compile(  # not a label that belongs to the next date (…3月19日)竣工予定時期2027年…)
    rf"[^\d。]{{0,9}}?(?:(?P<end>{_END})|(?P<open>{_OPEN}))"
    r"(?!(?:開始|可能)?(?:予定)?(?:年月日|年月|日|時期)?[^\d。]{0,4}20\d{2})", re.I)
_PERIOD_BEFORE = re.compile(r"(?:工期|工事期間)[^。]{0,30}(?:~|〜|から|-)[^\d。]{0,3}$")
# A show room, website, booking or temporary home opens long before the building does.
_OTHER_OPENING = re.compile(
    r"モデルルーム|ギャラリー|サロン|ショールーム|販売|サイト|予約|展示|説明会|受付|募集|仮設|仮店舗|仮庁舎|仮園舎|仮校舎")


def _labelled(page: _Page, *, built: bool = False, whole: bool = False) -> list[tuple[str, Month, str]]:
    """``(end | open, month, date text)`` of the dates a page gives for the building.

    Read from the whole page when it is about this building (or with
    ``whole``), else only from the sentences that name it: other pages list
    many buildings. ``built`` leaves out sentences that call it 建設中 (their
    other date is a neighbour's).
    """
    texts = [("", page.text)]  # (what stands before the name, the rest)
    if not page.own and not whole:
        texts = [(page.text[max(0, start - 60):start].rpartition("。")[2],
                  page.text[start:end] + page.text[end:end + 90].partition("。")[0])
                 for start, end in page.spots]
    if built:
        texts = [t for t in texts if not re.search(r"(?:建設|工事|施工|建築)中", "".join(t))]
    found: list[tuple[str, Month, str]] = []
    for lead, rest in texts:
        text = lead + rest
        for m in _ANY_DATE.finditer(text):
            month = latest_month(m.group(0))
            if month is None:
                continue
            before, after = text[max(0, m.start() - 34):m.start()], text[m.end():m.end() + 60]
            for core in page.cores:  # 6月24日『ドーミーイン千歳』プレオープン
                after = after.replace(core, "")
            if m.start() < len(lead):
                before = ""  # in a list, 「竣工2026年1月」 before the name is the previous building's
            if _PERIOD_BEFORE.search(before):
                found.append(("end", month, m.group(0)))
                continue
            label = _LABEL_BEFORE.match(before[-18:]) or _LABEL_AFTER.match(after)
            if label is None:
                continue
            kind = "end" if label.group("end") else "open"
            if kind == "open" and _OTHER_OPENING.search(before[-15:] + label.group(0)):
                continue
            found.append((kind, month, m.group(0)))
    return found


def _end_dates(pages: Iterable[_Page]) -> list[tuple[Month, str]]:
    return [(month, text) for page in pages for kind, month, text in _labelled(page) if kind == "end"]


def _sort_dates(facts: dict, pages: list[_Page]) -> None:
    """Put each month where it belongs: 竣工 in ``completion``, 開業・入居・引渡し in ``opening``."""
    dated = [(kind, month) for page in pages for kind, month, _text in _labelled(page, whole=True)]
    completion = facts.get("completion") or ""
    month = latest_month(completion)
    if month and (_is_opening(completion) or {kind for kind, m in dated if m == month} == {"open"}):
        if latest_month(facts.get("opening")) is None:
            facts["opening"] = completion
        facts["completion"] = ""
    if latest_month(facts.get("completion")) is None:
        # The building's own page often states it next to the hand-over date.
        ends = _end_dates(page for page in pages if page.own)
        if ends:
            facts["completion"] = max(ends)[1]


def _unconfirmed(facts: dict, pages: list[_Page]) -> list[str]:
    """Date facts whose month (or bare year) no page states."""
    missing = []
    for key in DATE_FACTS:
        text = plain(facts.get(key))
        months = re.findall(r"(20\d{2})(?:年|[/.\-])(\d{1,2})(?!\d)", text)
        if months:
            known = all(any(month_in(int(y), int(m), page.text) for page in pages) for y, m in months)
        else:
            known = all(any(f"{y}年" in page.text for page in pages)
                        for y in re.findall(r"(20\d{2})年", text))
        if not known:
            missing.append(key)
    return missing


# ---- has it opened already? -----------------------------------------------
_WORKS_LIST = re.compile(r"(施工|工事|建築|設計)?(実績|事例)")
_ONE_PART = re.compile(r"基礎|躯体|骨組|鉄骨|屋根|外壁|外観|足場|地下")  # 基礎が完成しました
_OPENED = re.compile(
    r"(?:オープン|開業|開院|開館|開所|竣工|完成|完工)(?:いた)?(?:しました|しております|しています|した(?=。|$|\|))")
_OPENED_BEFORE = re.compile(  # 2024年2月に竣工した『ジュノール桑園』
    r"[^。、|]{0,20}(?:オープン|開業|開院|開館|開所|竣工|完成|完工)(?:いた)?(?:した|済みの)[^。、|「『]{0,12}[「『]?$")


# Its owner has it: 1期工事である校舎棟が無事に引渡しを完了し (work may go on at a side building).
# Only whole statements: 「引き渡しされた物件」 speaks of others.
_HANDED_OVER = re.compile(
    r"(?P<what>[^。|]{0,60}?)引き?渡し?(?:を|が|は|も)?(?:無事に?)?"
    r"(?:完了(?:(?:いた|致)?しました|し、|して(?:い|お)|した(?=。|$|\|)|です)|終え(?:ました|、|て(?:い|お)|た(?=。|$|\|))|"
    r"(?:いた|致)?しました|行いました|されました|された(?=。|$|\|)|済み?(?:です|(?=。|$|\|)))(?P<rest>[^。|]{0,60})")
_LAND = re.compile(r"土地|用地|敷地|売買|[「『]")  # the land, or another building named there


def _opened(pages: list[_Page]) -> str:
    """A page that says, about this building, that it has opened or been completed."""
    for page in pages:
        if page.own and _WORKS_LIST.search(page.title) and not re.search(r"施工中|建設中|工事中", page.title):
            return f"{page.check.publisher}の施工実績（完成した建物）に掲載されています"
        for start, end in page.spots:
            m = _OPENED_BEFORE.search(page.text[max(0, start - 40):start])
            if m and not _OTHER_OPENING.search(m.group(0)) and not _ONE_PART.search(m.group(0)):
                return f"{page.check.publisher}のページに「{m.group(0)}{page.text[start:end]}」とあります"
        for text in page.after(500) if page.own else ():
            for m in _HANDED_OVER.finditer(text):
                if not _LAND.search(m.group("what")[-30:]) and not _PLANNED.search(m.group(0)):
                    return f"{page.check.publisher}のページに「{m.group(0)[:m.start('rest') - m.start()][-60:]}」とあります"
        sentences = [page.title] if page.own else []
        sentences += [page.text[start:end + 50].partition("。")[0] for start, end in page.spots]
        for sentence in sentences:
            m = _OPENED.search(sentence)
            lead = sentence[max(0, m.start() - 15):m.end()] if m else ""
            if m and not _OTHER_OPENING.search(lead) and not _ONE_PART.search(lead):
                return f"{page.check.publisher}のページに「{sentence[max(0, m.start() - 30):m.end()]}」とあります"
    return ""


def _last_date_passed(pages: list[_Page], today: date) -> str:
    """The latest completion / opening month the pages give, when it has passed."""
    dated = [(month, text, page) for page in pages if not page.sign
             for _kind, month, text in _labelled(page, built=True)
             if months_ahead(month, today) >= -24]  # older ones belong to other buildings
    if not dated:
        return ""
    month, text, page = max(dated, key=lambda row: row[0])
    if months_ahead(month, today) >= 0:
        return ""
    return f"{page.check.publisher}のページに、竣工・開業の時期が{text}とあります"


# ---- has work begun? ------------------------------------------------------
# Said only about work that is under way or done. Not 「着工し、…」: plans are
# written that way too (「来年4月に着工し、2028年の完成を目指す」).
_BEGUN = re.compile(
    r"着工(?:いた)?(?:しました|した(?!い)|して(?:い|お)|され(?:ました|た|て(?:い|お))|とな(?:りました|った|って(?:い|お))|済)|"
    r"起工(?:いた)?(?:しました|した)|"
    r"(?:工事|建設|開発)に着手(?:いた)?(?:しました|した|して(?:い|お))|工事着手(?!予定|時期|日|前|は|の)|"
    r"(?<!解体)(?<!撤去)(?<!除却)工事(?:が|は|も)?"
    r"(?:始まりました|始まった|始まって|に入りました|に入った|に入って(?:い|お)|スタートし(?:ました|た|て)|本格化|進んで|進められて|進行中|進行して|行われて(?:い|お))|"
    r"(?<!解体)(?<!撤去)(?<!除却)工事を(?:進めて|始めました|始めた|行って(?:い|お)|開始(?:いた)?(?:しました|した))|"
    r"(?:工事|建設)(?:を|が)再開(?:しました|した|して(?:い|お)|され(?:ました|た|て(?:い|お)))|"
    r"進捗率[^\d。]{0,4}\d|打設(?:が|を|も)?(?:完了|中)|上棟(?:いた)?(?:しました|した|済)|"
    r"(?:基礎|躯体|鉄骨|杭|外装|内装)工事(?:が|を|は|も)?(?:完了|終わ|終え)|"
    r"(?:地鎮祭|起工式)[^。]{0,30}?(?:執り行(?:い|わ)|行われました|行いました|挙行|開催(?:いた)?しました)")
# A bare state word also stands in menus and in headlines about other buildings.
_STATE = re.compile(
    r"(?<!計画中・)(?<!解体工事中)(?:(?:建設|建築)中|(?<!解体)(?<!撤去)工事中|施工中(?=です|であ|で、|の[^建土]))"
    r"(?!止|・|INDEX|一覧|の?物件|施工実績)")
_JUST_BEFORE = re.compile(  # 建設中の「○○」, 現在着工している『○○』
    r"(?:(?:建設|建築|工事|施工)中の|着工(?:した|している|済みの))[^。、|]{0,12}$")
_ABOUT_ANOTHER = re.compile(r"の?[^。、|「『]{0,8}[「『]")  # the same words, followed by another name
_START_DATE = re.compile(rf"着工(?!予定|前|待)(?:年月日|年月|日|時期)?[^\d。予]{{0,14}}{_DATE}(?![^\d。、竣完]{{0,6}}予定)")
_STARTED_ON = re.compile(  # 2025年7月31日着工 (not 着工し、…目指す)
    rf"{_DATE}[^\d。、]{{0,3}}[着起]工(?![しすへをに前時日]|[^\d。、]{{0,3}}(?:予定|計画|見込|目標|目指))")
_PERIOD = re.compile(
    rf"(?:工期|工事期間)[^\d。予]{{0,6}}{_DATE}[^\d。]{{0,6}}?(?:~|〜|から|より|-)[^\d。]{{0,4}}{_DATE}"
    rf"(?!頃?(?:まで)?(?:の|を|\()?予定)")
_PLANNED = re.compile(r"予定|計画|見込|目指|未着工|着工前|着工へ|着工する|来年|来春|今後")


def _passed(match: re.Match, today: date) -> bool:
    return months_ahead((int(match.group(1)), int(match.group(2))), today) <= 0


def _begun_words(text: str, today: date, *, state: bool, dates: bool) -> str:
    """The words in ``text`` that show work is under way ("" = none)."""
    match = next((m for pattern in ((_BEGUN, _STATE) if state else (_BEGUN,)) for m in pattern.finditer(text)
                  if not _ABOUT_ANOTHER.match(text[m.end():])), None)
    if match is None and dates:
        match = next((m for pattern in (_START_DATE, _STARTED_ON, _PERIOD) for m in pattern.finditer(text)
                      if _passed(m, today)), None)
    if match is None:
        return ""
    head = re.split(r"[。|]", text[max(0, match.start() - 30):match.start()])[-1]
    tail = re.split(r"[。|]", text[match.end():match.end() + 12])[0]
    return head + match.group(0) + tail


def _proof(text: str, page: _Page) -> dict:
    return {"text": text[:120], "url": page.check.url, "publisher": page.check.publisher}


def _start_evidence(pages: list[_Page], quotes: Iterable, today: date) -> dict:
    """``{text, url, publisher}`` of a page that shows work has begun, else {}.

    ``quotes`` are the sentences the AI pointed at (``{quote, url}``). They
    count only when a page about the building really contains them. A quote
    also marks where the page speaks of this building: the proof may follow
    (「新築工事が行われます。… 工期：2026年4月16日～」)."""
    readable = [page for page in pages if not page.sign]
    for item in quotes:
        quote = str((item or {}).get("quote") or "") if isinstance(item, dict) else ""
        parts = [normalize_for_search(p) for p in re.split(r"…+|\.{3,}|・{3,}", quote)]
        parts = [p for p in parts if len(p) >= 4]
        if not parts or len("".join(parts)) < 6:
            continue
        said = plain(quote)
        for page in readable:
            haystack = normalize_for_search(page.check.text)
            if not all(part in haystack for part in parts):
                continue
            if _begun_words(said, today, state=True, dates=not page.plan):
                return _proof(said, page)
            if _PLANNED.search(said):
                continue
            # 「住宅棟:8月〜着工」: a start named without any word of a plan
            start = earliest_month(said)
            if "着工" in said and not page.plan and not (start and months_ahead(start, today) > 0):
                return _proof(said, page)
            at = page.text.find(plain(re.split(r"…+|\.{3,}|・{3,}", quote)[-1]))
            words = _begun_words(page.text[at:at + 160], today, state=True, dates=not page.plan) if at >= 0 else ""
            if words:
                return _proof(words, page)
    for page in readable:
        # Right beside the name even a bare 「建設中」 counts; further away, on
        # the building's own page, only a full statement does. What stands
        # before the name on a list belongs to the building listed before it.
        for start, end in page.spots:
            before = _JUST_BEFORE.search(page.text[max(0, start - 25):start])
            if before:
                return _proof(before.group(0) + page.text[start:end], page)
        for text in page.after(150 if page.own else 80):
            words = _begun_words(text, today, state=True, dates=not page.plan)
            if words:
                return _proof(words, page)
        for text in page.after(1200) if page.own else ():
            words = _begun_words(text, today, state=False, dates=not page.plan)
            if words:
                return _proof(words, page)
    return {}


_BUILDER = re.compile(
    r"施工(?:会社|業者|者)?:?(?!未定|中|例|実績|場所|計画)([^\d。:、|]{1,16}?(?:株式会社|\(株\)|建設|工務店|工業|組))")


def _due_soon(facts: dict, pages: list[_Page], today: date) -> dict:
    """Due within half a year and the builder is named: it must be going up now.

    Sales pages of new flats never say 「工事中」. The sign of a planned
    building gives a date too, but no builder has been chosen yet."""
    due = latest_month(facts.get("completion"))
    if not due or not 0 < months_ahead(due, today) <= DUE_SOON_MONTHS:
        return {}
    builders = company_names(facts.get("contractor") or "")
    for page in pages:
        if page.sign or page.plan or not (page.own or page.spots):
            continue
        builder = ""
        if any(name in normalize_for_search(page.check.text) for name in builders):
            builder = facts["contractor"]
        elif page.own:
            named = _BUILDER.search(page.text)
            builder = named.group(1) if named else ""
        if builder:
            return _proof(f"竣工予定（{facts['completion']}）まで半年以内で、施工会社（{builder}）が決まっています", page)
    return {}


# --------------------------------------------------------------------------
# the verdict
# --------------------------------------------------------------------------
@dataclass
class WorkState:
    """What the source pages say about the work on a building."""
    finished: str = ""  # why it counts as finished ("" = nothing says so)
    started: dict = field(default_factory=dict)  # what shows work has begun: {text, url, publisher}
    end_known: bool = False  # a page gives a completion or opening month far enough ahead
    undated: list[str] = field(default_factory=list)  # date facts that no page states

    @property
    def under_construction(self) -> bool:
        return bool(self.started) and self.end_known and not self.finished


def judge(facts: dict, checks: Iterable[SourceCheck], names: Iterable[str], today: date, *,
          status: Optional[str] = "", quotes: Iterable = (), proof: Optional[dict] = None) -> WorkState:
    """Apply the two rules to the verified pages.

    The dates in ``facts`` are corrected in place: years in 西暦, an opening
    month out of ``completion``, a year the AI converted wrongly. ``status`` is
    the AI's own view, ``quotes`` the sentences it pointed at as proof of the
    start, ``proof`` what an earlier check already found.
    """
    names = list(names)
    pages = _read(checks, names, facts.get("address"))
    for key in DATE_FACTS:
        if facts.get(key):
            facts[key] = western(facts[key])
    _sort_dates(facts, pages)
    undated = _unconfirmed(facts, pages)
    if "completion" in undated:
        # AI answers sometimes turn 令和8年1月 into 2027年1月: take the page's date.
        ends = _end_dates(pages)
        if ends:
            facts["completion"] = max(ends)[1]
            undated.remove("completion")

    state = WorkState(undated=undated)
    state.finished = finished_reason(status, facts.get("completion"), facts.get("progress"), today,
                                     facts.get("opening")) or _opened(pages)
    if not state.finished:
        ends = None if "completion" in undated else latest_month(facts.get("completion"))
        opens = None if "opening" in undated else latest_month(facts.get("opening"))
        state.end_known = bool((ends and months_ahead(ends, today) > 0)
                               or (opens and months_ahead(opens, today) > OPENING_LEAD))
        if not state.end_known:
            state.finished = _last_date_passed(pages, today)
    if not not_begun(status):
        state.started = (proof or _start_evidence(pages, quotes, today)
                         or ({} if "completion" in undated else _due_soon(facts, pages, today)))
    return state


def current_progress(progress: Optional[str], today: date) -> str:
    """The progress report while it is still news, else ""."""
    month = latest_month(progress)
    if month and months_ahead(month, today) < -PROGRESS_MONTHS:
        return ""
    return progress or ""
