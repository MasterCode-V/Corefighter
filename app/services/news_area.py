"""Is a candidate in 道央? (Phase 3 NEWS, Task 1)

道央 here means 札幌市 and the 石狩・空知・後志・胆振・日高 振興局 areas, as in
the research prompt. The check only rejects candidates whose municipality is
clearly elsewhere in Hokkaido (函館, 旭川, 北斗 …); when the municipality cannot
be read it trusts the research step.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

SAPPORO_WARDS = ("中央区", "北区", "東区", "白石区", "豊平区", "南区", "西区", "厚別区", "手稲区", "清田区")

DOO_MUNICIPALITIES = frozenset({
    # 石狩
    "札幌市", "江別市", "千歳市", "恵庭市", "北広島市", "石狩市", "当別町", "新篠津村",
    # 空知
    "夕張市", "岩見沢市", "美唄市", "芦別市", "赤平市", "三笠市", "滝川市", "砂川市", "歌志内市",
    "深川市", "南幌町", "奈井江町", "上砂川町", "由仁町", "長沼町", "栗山町", "月形町", "浦臼町",
    "新十津川町", "妹背牛町", "秩父別町", "雨竜町", "北竜町", "沼田町",
    # 後志
    "小樽市", "島牧村", "寿都町", "黒松内町", "蘭越町", "ニセコ町", "真狩村", "留寿都村", "喜茂別町",
    "京極町", "倶知安町", "共和町", "岩内町", "泊村", "神恵内村", "積丹町", "古平町", "仁木町",
    "余市町", "赤井川村",
    # 胆振
    "室蘭市", "苫小牧市", "登別市", "伊達市", "豊浦町", "壮瞥町", "白老町", "厚真町", "洞爺湖町",
    "安平町", "むかわ町",
    # 日高
    "日高町", "平取町", "新冠町", "浦河町", "様似町", "えりも町", "新ひだか町",
})

# Other Hokkaido cities, so a bare "函館" without 市 is still recognised.
OTHER_CITIES = (
    "函館", "北斗", "旭川", "帯広", "釧路", "北見", "網走", "稚内", "名寄", "富良野", "留萌", "根室",
    "紋別", "士別", "美瑛", "七飯", "八雲", "江差", "音更", "中標津", "遠軽", "東神楽", "東川", "鷹栖",
)

_MUNICIPALITY = re.compile(r"^(?:[^\s市]{1,6}郡)?([^\s0-9]{1,8}?[市町村])")


def municipality_of(text: str) -> str:
    """First 市町村 in an address ("" for a bare Sapporo ward or unknown)."""
    text = unicodedata.normalize("NFKC", text or "").replace(" ", "").replace("　", "")
    text = text.removeprefix("日本").removeprefix("北海道")
    if text.startswith(SAPPORO_WARDS):
        return "札幌市"
    match = _MUNICIPALITY.match(text)
    return match.group(1) if match else ""


def outside_doo(municipality: str, address: str) -> Optional[str]:
    """The municipality when it is clearly outside 道央, else None."""
    for text in (municipality, address):
        name = municipality_of(text)
        if name:
            if name in DOO_MUNICIPALITIES:
                return None
            # e.g. 札幌市中央区 → 札幌市 is fine; 函館市 / 北斗市 are not.
            if any(name.startswith(city) for city in OTHER_CITIES):
                return name
            if name.endswith("市") and "北海道" in unicodedata.normalize("NFKC", address or ""):
                return name
    for text in (municipality, address):
        plain = unicodedata.normalize("NFKC", text or "")
        for city in OTHER_CITIES:
            if plain.startswith((city, f"北海道{city}")):
                return city
    return None
