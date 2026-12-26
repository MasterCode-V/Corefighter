"""Prompts for the NEWS construction-property generator (Phase 3, Task 1)."""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from typing import Iterable, Optional

from app.services import news_status
from app.services.news_images import display_name, station_name
from app.services.news_matching import block_digits

AREA_DESCRIPTION = (
    "道央（札幌市、および石狩・空知・後志・胆振・日高の各振興局管内。"
    "例：江別市、北広島市、石狩市、千歳市、恵庭市、小樽市、苫小牧市、岩見沢市、室蘭市など）"
)

_JSON_ONLY = (
    "回答は説明文やコードブロックを付けず、JSON オブジェクトだけを出力してください。"
)

_URL_RULE = (
    "- URL の欄には、https:// などで始まる実際のアドレスをそのまま書く。"
    "ページの説明や「…」を代わりに書かない。アドレスが分からなければ null。\n"
)

# ``news_status`` reads these fields: it checks the quote and the dates on the pages.
_DATE_RULES = (
    "- 竣工（建物の完成）と、開業・入居開始・引渡しは別の日付として扱う。竣工は completion、"
    "開業・入居開始・引渡しは opening に入れ、ページに書かれていない方は null にする。\n"
    "- 日付の年はページの表記のまま書く（「令和8年」を西暦に直さない）。\n"
)
_START_EVIDENCE = {
    "quote": "工事が始まっていることが分かるページの文（一字一句そのまま、短く）。なければ null",
    "url": "その文があるページの URL",
}


# --------------------------------------------------------------------------
# Step 1: candidate search (web_search)
# --------------------------------------------------------------------------
def candidate_instructions() -> str:
    return (
        "あなたは北海道の建設・不動産ニュースのリサーチ担当です。web 検索で公開情報を調べ、"
        f"{AREA_DESCRIPTION}で、いま工事が行われている建物を探してください。\n"
        "条件:\n"
        "- 次の二つを、どちらもページで確認できる物件だけを挙げる。\n"
        "  1. 工事が始まっている（「着工しました」「建設中」「工事中」の記載、工事の進捗率、すでに過ぎた着工日など）。"
        "半年以内に竣工する予定で施工会社が公表されている物件も可。\n"
        "  2. まだ完成していない（竣工予定が来月以降）。\n"
        "- 次の物件は挙げない: 着工予定・計画だけの物件、建築計画のお知らせ（看板）の情報しかない物件、"
        "竣工・開業・入居開始済みの物件、開業・入居開始まで2か月以内の物件、中止になった物件、"
        "主な建物が完成・引渡し済みで、付属の建物や外構の工事だけが残っている物件。\n"
        "- 検索語には、地域名・建物の種類と、「起工式」「着工しました」「上棟」「工事進捗」「施工中」「建設中」など"
        "工事が始まったことが分かる語を組み合わせる。\n"
        "- 工事が始まっていることが分かる文を、start_evidence にページからそのまま書き写す。\n"
        + _DATE_RULES +
        "- 読者に身近な建物（マンション、ホテル、商業施設、オフィス、病院、学校、公共施設など）を優先する。"
        "道路・橋・管路・河川などの土木工事は対象外。\n"
        "- 一つのサイトに偏らず、デベロッパー・施工会社の公式サイト（施工中の物件一覧、工事進捗のページ）、"
        "自治体の公表資料、建設業界紙、新聞、プレスリリース、不動産ポータルの新築物件ページ、"
        "建設現場を紹介するブログなど複数の公開情報源を使う。\n"
        "- 有名な大型再開発だけでなく、中規模のマンション・ホテル・店舗・病院・介護施設・学校なども探す。\n"
        "- 各物件の source_urls は必須。その物件名または所在地が実際に書かれているページの URL を1件以上入れる。"
        "検索結果のトップページや一覧ページではなく、物件の記載があるページにする。\n"
        "- 分からない項目は推測せず null にする。物件名・URL を作り出さない。\n"
        + _URL_RULE + _JSON_ONLY
    )


# Each search round looks at a different slice so repeated runs do not keep
# returning the same handful of famous projects. Narrow ones find more: the AI
# reads the results of one web search per round.
CANDIDATE_FOCUSES = (
    "札幌市中央区の分譲・賃貸マンション",
    "札幌市内のホテル・オフィスビル・商業施設",
    "千歳市・恵庭市・北広島市の建物",
    "札幌市北区・東区の建物",
    "札幌市内の病院・介護施設・学校・保育園",
    "苫小牧市・室蘭市・登別市・伊達市の建物",
    "札幌市白石区・厚別区・豊平区・清田区の建物",
    "施工会社サイトの「施工中」一覧に載っている、道央の建物",
    "小樽市・余市町・倶知安町・ニセコ町の建物",
    "札幌市西区・手稲区・南区の建物",
    "自治体が発注した、道央の公共施設・庁舎・市営住宅",
    "江別市・石狩市・岩見沢市・滝川市の建物",
)


# The words typed into the search engine, taken in turn with the topic above.
_CANDIDATE_WORDS = (
    "新築工事 着工しました 起工式",
    "建設中 工事進捗 現場",
    "施工中 竣工予定",
)


def candidate_query(focus: str, today: date, turn: int = 0) -> str:
    return f"北海道 {focus} {_CANDIDATE_WORDS[turn % len(_CANDIDATE_WORDS)]} {today.year}年"


def building_query(facts: dict, words: str) -> str:
    """Search words for one building: its name, place and companies, then ``words``."""
    parts = [display_name(facts.get("name") or ""), *(facts.get("aliases") or [])[:1],
             facts.get("address") or facts.get("municipality"), facts.get("developer"), words]
    return " ".join(dict.fromkeys(str(part) for part in parts if part))[:300]


def _month_after(today: date, months: int) -> str:
    index = today.year * 12 + today.month - 1 + months
    return f"{index // 12}年{index % 12 + 1}月"


def candidate_prompt(count: int, exclude: Iterable[str], note: Optional[str] = None,
                     today: Optional[date] = None, covered_titles: Iterable[str] = (),
                     focus: Optional[str] = None) -> str:
    exclude_list = [e for e in exclude if e][:200]
    covered_list = [t for t in covered_titles if t][:150]
    schema = {
        "candidates": [
            {
                "name": "物件名（ページの表記のまま。仮称のみなら仮称。説明を書き足さない）",
                "aliases": ["別表記・仮称など"],
                "address": "所在地（町名・丁目まで。番地が分かれば番地まで）",
                "municipality": "市区町村（例: 札幌市中央区）",
                "building_type": "建物の種類（例: 分譲マンション）",
                "summary": "規模・用途などの概要（1文）",
                "progress": "工事の進捗（例: 2026年11月時点で躯体工事中）",
                "construction_start": "着工時期（例: 2026年4月。分からなければ null）",
                "completion": "竣工予定（例: 2027年2月上旬。分からなければ null）",
                "opening": "開業・入居開始・引渡しの予定（分からなければ null）",
                "contractor": "施工会社（未定・不明なら null）",
                "start_evidence": _START_EVIDENCE,
                "construction_status": "工事の状況：工事中 / 竣工済み / 着工前 / 中止 / 不明 のいずれか（開業・入居開始・主な建物の引渡しが済んでいれば竣工済み）",
                "official_url": "公式・事業者ページの URL（なければ null）",
                "source_urls": ["必須：物件の記載がある公開ページの URL（異なるサイトで2件以上が望ましい）"],
            }
        ]
    }
    today = today or date.today()
    lines = [
        f"本日は {today.isoformat()} です。竣工予定が {_month_after(today, 1)} 以降で、すでに工事が始まっている物件だけを挙げてください"
        f"（竣工時期が分からず開業・入居開始だけが分かる物件は、それが {_month_after(today, news_status.OPENING_LEAD + 1)} 以降のもの）。",
        f"条件に合う建設中の物件を {count} 件程度探してください（条件に合わない物件で件数を埋めないこと）。",
    ]
    if focus:
        lines.append(f"今回は特に「{focus}」を中心に探してください。")
    if exclude_list:
        lines.append(
            "次の物件は紹介済みなので候補に含めないでください（表記が違っても同じ物件は除外）:\n- "
            + "\n- ".join(exclude_list)
        )
    if covered_list:
        lines.append(
            "自社サイトの NEWS で最近紹介した記事のタイトルです。これらの記事で扱った建物も候補に含めないでください:\n- "
            + "\n- ".join(covered_list)
        )
    if note:
        lines.append(f"担当者からの希望: {note}")
    lines.append("出力形式:\n" + json.dumps(schema, ensure_ascii=False, indent=2))
    return "\n\n".join(lines)


# --------------------------------------------------------------------------
# Step 2: per-property research (web_search)
# --------------------------------------------------------------------------
def property_instructions() -> str:
    return (
        "あなたは建設中物件の事実確認担当です。web 検索で公開情報を調べ、指定された物件について"
        "確認できた事実だけを返してください。\n"
        "- 推測や一般論は書かない。確認できない項目は null。\n"
        "- 工事の進捗（着工・上棟・外装工事など）はいつ時点の情報かを含める。確認できた最新の事実だけを書き、"
        "未着手・着工済みなどを推測で補わない。\n"
        "- 進捗に書くのは、いま建てている建物の最新の状況だけ。前にあった建物の解体や更地の状態は含めない。\n"
        "- 「予定」と書かれている着工日・工期は必ず「予定」を付けて返す。\n"
        "- 工事が始まっていることが分かる文を、start_evidence にページからそのまま書き写す。\n"
        + _DATE_RULES +
        "- 情報サイト側の承認日・更新日・撮影日・画像追加日は工事の情報ではないので、進捗に含めない。\n"
        "- sources には実際に参照したページを入れ、各ページで確認できた項目を supports に列挙する。\n"
        "- 一つのサイトに偏らず、公式サイトと第三者の情報源の両方を探す。\n"
        + _URL_RULE + _JSON_ONLY
    )


def property_prompt(candidate: dict, today: Optional[date] = None) -> str:
    schema = {
        "name": "正式名称",
        "aliases": ["仮称・別表記"],
        "address": "所在地",
        "municipality": "市区町村",
        "nearest_station": "最寄り駅（例: 地下鉄東西線 二十四軒駅）",
        "access": "駅からの距離（例: 徒歩3分）",
        "building_type": "建物の種類",
        "structure": "構造（例: RC造）",
        "floors": "地上階数（数字のみ、例: 15）",
        "basement_floors": "地下階数（数字のみ）",
        "units": "総戸数・室数（数字のみ）",
        "site_area": "敷地面積（建築面積は入れない）",
        "total_floor_area": "延床面積",
        "developer": "事業主",
        "designer": "設計",
        "contractor": "施工（未定・不明なら null）",
        "construction_start": "着工時期",
        "completion": "竣工予定（建物の完成）",
        "opening": "開業・入居開始・引渡しの予定",
        "start_evidence": _START_EVIDENCE,
        "construction_status": "工事の状況：工事中 / 竣工済み / 着工前 / 中止 / 不明 のいずれか（開業・入居開始・主な建物の引渡しが済んでいれば竣工済み）",
        "progress": "工事の進捗とその時点（ページに書かれた事実のみ。「推定」「と思われる」などの推測は書かない）",
        "official_url": "公式ページ URL",
        "sources": [{"url": "URL", "title": "ページ名", "publisher": "運営者", "supports": ["floors", "units"]}],
    }
    known = {
        k: candidate.get(k)
        for k in ("name", "aliases", "address", "municipality", "building_type",
                  "summary", "progress", "contractor", "construction_start", "completion", "opening",
                  "official_url", "source_urls")
        if candidate.get(k)
    }
    return (
        f"本日は {today.isoformat() if today else '今日'} です。\n"
        "次の物件について公開情報を確認してください。\n"
        f"既知の情報（未確認を含む）:\n{json.dumps(known, ensure_ascii=False, indent=2)}\n\n"
        "出力形式:\n" + json.dumps(schema, ensure_ascii=False, indent=2)
    )


# --------------------------------------------------------------------------
# Step 3: article writing (no web access — only confirmed facts)
# --------------------------------------------------------------------------
WRITER_SYSTEM = (
    "あなたは札幌の買取店「パワフルトレードセンター（パワトレ）」の NEWS ブログ担当です。"
    "道央で建設中の建物を紹介し、建設現場で余った電線・建材などの買取につなげる短い記事を書きます。\n"
    "ルール:\n"
    "- 物件の事実は【確認済みの事実】に書かれた内容だけを使う。数字・日付・社名を補ったり推測したりしない。\n"
    "- construction_status が「工事中」なら、工事が始まっている建物として「建設中の」と書く"
    "（「計画されている」「建設される予定」とは書かない）。\n"
    "- 「予定」とある着工日・工期は予定として書き、「着工しました」「工事が進んでいます」と書かない。\n"
    "- completion は竣工（建物の完成）、opening は開業・入居開始の時期。opening しかないときは"
    "「開業（入居開始）は〜の予定です」と書き、竣工とは書かない。\n"
    "- 事実にない評価や印象（順調に、着々と、便利な、人気の、注目の、好立地 など）を加えない。\n"
    "- 参照元ページの文章を写さず、必ず自分の言葉で書き直す。同じ言い回しを続けて使わない。\n"
    "- 「一般的な工事で使われる資材・工具」の段落は一般論として書き、この物件で実際に使われるとは断定しない。\n"
    "- 強調したい語句（物件名、資材名の列挙、買取の呼びかけ）は **語句** で囲む。HTML は使わない。\n"
    "- です・ます調。絵文字は使わない。\n"
    "- 回答は JSON オブジェクトのみ。"
)

WRITER_EXAMPLE = {
    "title": "二十四軒駅近くで15階建てマンション工事　ファインレーベン札幌二十四軒 THE MID",
    "intro": (
        "今回は、札幌市中央区北9条西24丁目で建設中の**ファインレーベン札幌二十四軒 THE MID**を"
        "ご紹介します。地下鉄東西線二十四軒駅から徒歩3分の場所に、地上15階建て・総戸数84戸の"
        "分譲マンションが建設されています。竣工は2027年2月上旬の予定です。"
    ),
    "general_works": (
        "一般的な中高層マンション工事では、**VVFケーブル、CV・CVTケーブル、LAN・光ケーブル、"
        "火災報知用ケーブル、電線管、ケーブルラック、分電盤、照明器具、インターホン**などが使用されます。"
    ),
    "tools": (
        "工具・測定器では、**油圧圧着工具、ケーブルカッター、インパクトドライバー、ハンマードリル、"
        "レーザー墨出し器、絶縁抵抗計、検電器**などが活躍します。"
    ),
    "disposal": (
        "内装や設備の工事へ移る時期には、未使用の電線、余剰の電材、照明器具、予備の工具などが"
        "現場や倉庫に残ることがあります。"
        "**余った場合はパワフルトレードセンターへご相談ください。**"
    ),
    "excerpt": "札幌市中央区北9条西24丁目で建設中の15階建てマンションを紹介します。",
}
# The client's own NEWS posts run 470-720 characters between the two 引用元 links.
BODY_MIN_CHARS = 430


def writer_prompt(facts: dict, *, checked_on: date, source_titles: list[str],
                  extra_instruction: Optional[str] = None) -> str:
    place = title_place(facts)
    schema = {
        "title": f"一行のタイトル。『{place or '所在地の地名'}で{{規模・用途}}工事　{{物件名}}』の形（全角スペース区切り）。40〜60字"
                 + (f"。場所は「{place}」をそのまま使い、駅名などに変えない" if place else ""),
        "intro": "物件紹介 2〜4文。最初の文に所在地と物件名を必ず入れる。アクセス・規模・竣工予定・工事の進捗など"
                 "確認済みの事実だけ。物件名は **…** で囲む",
        "general_works": "『一般的な{建物種別}工事では、』で始まり、その種別で一般的に使われる電線・配線器具・設備・建材を具体的に10点前後挙げる1〜2文",
        "tools": "同じ種別の工事で一般的に使われる工具・測定器を7点前後挙げる1〜2文",
        "disposal": "工事の段階（内装・設備工事へ移る時期、竣工前の試験など）ごとに余りが出やすい資材・工具と、買取の案内で2〜3文。最後の文は『**余った場合はパワフルトレードセンターへご相談ください。**』",
        "excerpt": "検索結果向けの要約 60〜100字",
    }
    lines = [
        f"【確認日】{checked_on.isoformat()}",
        "【確認済みの事実】\n" + json.dumps(facts, ensure_ascii=False, indent=2),
        "【参照したページ】\n- " + "\n- ".join(source_titles or ["（なし）"]),
        "【記事の例（文体と構成の参考。内容は真似しない）】\n" + json.dumps(WRITER_EXAMPLE, ensure_ascii=False, indent=2),
        "【出力形式】\n" + json.dumps(schema, ensure_ascii=False, indent=2),
        "本文全体（intro + general_works + tools + disposal）は 480〜620 字にしてください。"
        "長さは資材・工具・段階の説明で調整し、物件の事実を膨らませたり補ったりしないでください。",
    ]
    if extra_instruction:
        lines.append(f"【追加の指示】{extra_instruction}")
    return "\n\n".join(lines)


def rewrite_instruction(overlaps: list[str]) -> str:
    joined = "\n- ".join(overlaps[:8])
    return (
        "次の文が参照元ページの文章とほぼ同じです。意味を保ったまま、語順や表現を大きく変えて"
        f"書き直してください:\n- {joined}"
    )


def length_instruction(length: int) -> str:
    return (
        f"前回の本文は{length}字で短すぎました。480〜620字になるよう、一般的な資材・工具の例と、"
        "工事の段階ごとに余りやすい物の説明を具体的にしてください。物件の事実は増やさないこと。"
    )


# --------------------------------------------------------------------------
# When is it completed? (only when no page gave a completion or opening date)
# --------------------------------------------------------------------------
def completion_instructions() -> str:
    return (
        "あなたは建設中物件の事実確認担当です。web 検索で、指定された物件の竣工（建物の完成）と"
        "開業・入居開始の時期、現在の状況を調べます。\n"
        "- 開業・オープン・入居開始・竣工の記事や公式発表がないかを必ず確認する。\n"
        + _DATE_RULES +
        "- ページに書かれている事実だけを返し、推測しない。分からなければ null。\n"
        + _URL_RULE + _JSON_ONLY
    )


def completion_prompt(facts: dict, today: date) -> str:
    about = {k: facts.get(k) for k in ("name", "aliases", "address", "building_type", "developer",
                                       "construction_start") if facts.get(k)}
    return (
        f"本日は {today.isoformat()} です。次の物件はまだ工事中ですか。竣工と、開業（入居開始）はいつですか。\n"
        f"物件: {json.dumps(about, ensure_ascii=False)}\n\n"
        '出力形式: {"status": "工事中 / 竣工済み / 不明", "completion": "竣工の時期（例: 2027年3月予定）", '
        '"opening": "開業・入居開始の時期", "url": "その根拠が書かれたページのURL"}'
    )


# --------------------------------------------------------------------------
# More pages: only one site confirmed the property, or none shows work has begun
# --------------------------------------------------------------------------
def more_sources_instructions() -> str:
    return (
        "あなたは建設中物件の事実確認担当です。web 検索で、指定された物件について書かれた公開ページを探します。\n"
        "- 既に確認済みのページとは別のサイトのページだけを返す。\n"
        "- 物件名（仮称・正式名称）または所在地がページ内に書かれているものに限る。\n"
        "- 工事が始まっていること（着工・建設中・工事の進捗）や竣工予定が書かれたページを優先する。\n"
        "- 事業者・施工会社のページ、自治体の公表資料、建設ニュース、不動産ポータル、"
        "個人の建設ウォッチブログなど、種類は問わない。\n"
        + _URL_RULE + _JSON_ONLY
    )


def more_sources_prompt(facts: dict, known_urls: list[str], today: Optional[date] = None) -> str:
    about = {k: facts.get(k) for k in ("name", "aliases", "address", "building_type", "developer",
                                       "contractor", "completion") if facts.get(k)}
    return (
        f"本日は {today.isoformat() if today else '今日'} です。\n"
        "次の物件について、確認済みのページ以外の情報源を最大4件探してください。\n"
        f"物件: {json.dumps(about, ensure_ascii=False)}\n"
        "確認済みのページ:\n- " + "\n- ".join(known_urls or ["（なし）"]) + "\n\n"
        '出力形式: {"sources": [{"url": "https://...", "title": "ページタイトル"}]}'
    )


# --------------------------------------------------------------------------
# Is a building already covered by one of our own NEWS posts?
# --------------------------------------------------------------------------
EXISTING_POST_SYSTEM = (
    "あなたはニュースサイトの編集者です。これから紹介しようとしている建設中の建物が、"
    "自社サイトに掲載済みの記事と同じ建物を扱っているかを判定します。"
    "仮称と正式名称、英語とカタカナの表記違い、同じ敷地の同じ工事は同じ建物です。"
    "同じ丁目でも名称・用途・規模が違う別の建物なら different。"
    "ホテルチェーンなど同じブランド名でも、所在地（条・丁目）が違えば別の建物なので different。"
    "記事の抜粋から判断できない場合は unknown。JSON のみで回答してください。"
)


def existing_post_prompt(candidate: dict, posts: list[dict]) -> str:
    return (
        "紹介しようとしている建物:\n" + json.dumps(candidate, ensure_ascii=False, indent=2)
        + "\n\n掲載済みの記事（抜粋）:\n" + json.dumps(posts, ensure_ascii=False, indent=2)
        + '\n\n各記事について判定してください。出力形式: '
        '{"results": [{"index": 0, "verdict": "same|different|unknown", "reason": "短い理由"}]}'
    )


# --------------------------------------------------------------------------
# Same-property tie-break (chat completion, cheap)
# --------------------------------------------------------------------------
SAME_PROPERTY_SYSTEM = (
    "あなたは不動産データの名寄せ担当です。二つの物件情報が同じ建物（同じ建設プロジェクト）を指すか判定します。"
    "仮称から正式名称への変更、英語とカタカナの表記違い、全角半角の違いは同じ物件として扱います。"
    "同じブランド名でも所在地や棟名が違えば別物件です。JSON のみで回答してください。"
)


def same_property_prompt(pairs: list[tuple[dict, dict]]) -> str:
    items = [
        {"id": i, "a": a, "b": b}
        for i, (a, b) in enumerate(pairs)
    ]
    return (
        "各ペアについて同じ物件かを判定してください。\n"
        + json.dumps(items, ensure_ascii=False, indent=2)
        + '\n\n出力形式: {"results": [{"id": 0, "same": true, "reason": "短い理由"}]}'
    )


# --------------------------------------------------------------------------
# After the writer: checks that need no AI
# --------------------------------------------------------------------------
NEAR_STATION_MINUTES = 5
_STATION_LEAD = re.compile(r"^[^\s　]{1,20}?駅(?:近く|前|付近|周辺|そば|至近)?(?=[でのに])")


def title_place(facts: dict) -> str:
    """Where a title says the building is.

    「○○駅近く」 only within ``NEAR_STATION_MINUTES`` on foot, else the address
    up to its 丁目, as in the client's own titles (札幌市北区北17条西3丁目で…)."""
    nearest = station_name(facts.get("nearest_station") or "")
    walks = []
    way = unicodedata.normalize("NFKC", f"{facts.get('nearest_station') or ''}、{facts.get('access') or ''}")
    for part in re.split(r"[、,/。]", way):
        minutes = re.search(r"徒歩\s*約?\s*(\d{1,3})\s*分", part)
        station = station_name(part) or nearest
        if minutes and station:
            walks.append((int(minutes.group(1)), station))
    if walks and min(walks)[0] <= NEAR_STATION_MINUTES:
        return f"{min(walks)[1]}駅近く"
    address = block_digits(re.sub(r"\s+", "", unicodedata.normalize("NFKC", facts.get("address") or "")))
    address = re.sub(r"^(?:〒?\d{3}-?\d{4})?(?:北海道)?", "", address)
    grid = re.match(r"\D{2,20}\d+条[東西]?\d+|\D{2,20}\d+(?=丁目)", address)
    if grid:
        return grid.group(0) + "丁目"
    town = re.match(r"[^\d(、,]{2,20}", address)
    return town.group(0) if town else ""


def fix_title(title: str, facts: dict) -> str:
    """No 「○○駅近くで」 for a building that is a long walk from the station."""
    place = title_place(facts)
    return title if not place or place.endswith("駅近く") else _STATION_LEAD.sub(place, title, count=1)


def name_the_building(intro: str, facts: dict, *, plan_only: bool = False) -> str:
    """The first paragraph always says which building it is about, and where."""
    name, address = facts.get("name") or "", facts.get("address") or ""
    said = news_status.plain(intro).replace("**", "")
    calls = {news_status.core_name(name), news_status.plain(max(news_status.name_words(name), key=len, default=""))}
    if name and not any(call and call in said for call in calls):
        lead = f"{address}で" if address else ""
        return f"{lead}{'計画されている' if plan_only else '建設中の'}**{name}**をご紹介します。{intro}"
    if news_status.address_words(address) not in said:
        return f"{intro}所在地は{address}です。"
    return intro


_OPINION_WORDS = ("順調に", "着々と", "着実に", "便利な", "人気の", "注目の", "話題の")


def drop_unsupported_opinions(text: str, source_texts: list[str]) -> str:
    """Remove opinion words the writer added that no source page uses."""
    for word in _OPINION_WORDS:
        if word in (text or "") and not any(word in (source or "") for source in source_texts):
            text = text.replace(word, "")
    return text


PLAN_ONLY_NOTE = "工期の予定だけを確認（着工済みかどうかは未確認）"
_STARTED_CLAIM = re.compile(r"着工され|着工しました|着工済|工事[はがも](?:現在も|既に|すでに)?(?:進|始ま|行われ|続)|進行し|進行中|進められ")


def claims_started(sections: dict) -> bool:
    return any(_STARTED_CLAIM.search(str(sections.get(k) or "")) for k in ("intro", "excerpt"))


def plan_only_instruction() -> str:
    return ("着工済みかどうかは確認できていません。「着工しました」「工事が進んでいます」などは書かず、"
            "工期は「〜の予定です」と書いてください。")


def plan_only_text(text: str) -> str:
    """Last safeguard: no claim that work has begun when only a plan is confirmed."""
    parts = [x for x in re.split(r"(?<=。)", text or "") if x]
    kept = [x for x in parts if not _STARTED_CLAIM.search(x)]
    text = "".join(kept or parts)
    return text.replace("建設中の", "建設計画が進む").replace("建設中です", "建設が計画されています")
