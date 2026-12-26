"""Builds the system/user prompts for article generation & regeneration
(workflows 5 & 8), assembling persona, brand rules, structure and prohibited
words per the specification.

Buyersbox-style prompts are tuned from live EXPERIENCE articles:
https://www.buyersbox.co.jp/experience
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional

from app.enums import ContentRuleType, RegenerationScope
from app.models import ContentRule, Persona, Purchase, Store
from app.services.article_template import effective_products

# Same-industry terms that must not be contrasted as if they were different goods.
WIRE_FAMILY = (
    "電線",
    "ケーブル",
    "VVF",
    "VCTF",
    "IV",
    "CV",
    "ペアコイル",
    "ネオコイル",
    "コイル",
)
TOOL_FAMILY = ("工具", "ドリル", "インパクト", "電動工具", "バッテリー", "充電器")
_CONTRAST_RE = re.compile(
    r"(?:"
    r"(?:電線|工具).{0,40}(?:だけじゃなく|イメージが強いかもしれませんが)"
    r"|"
    r"(?:電線や工具|工具や電線).{0,20}だけじゃなく"
    r"|"
    r"VVF[^<]{0,40}(?:多い|お持ち込み)[^<]{0,60}(?:VCTF|IV|CV|電線)"
    r"|"
    r"(?:VCTF|IV|CV)[^<]{0,40}(?:多い|お持ち込み)[^<]{0,60}VVF"
    r")",
    re.S,
)
_P_RE = re.compile(r"(<p[^>]*>)(.*?)(</p>)", re.I | re.S)

ARTICLE_JSON_SCHEMA = (
    "Respond ONLY with JSON using exactly these keys: "
    "title (string), introduction (string), "
    "headings (array of {heading: string, content: string}), "
    "body (string, full article body in HTML), excerpt (string, <=120 chars), "
    "category_suggestion (string), tag_suggestions (array of strings)."
)


def build_system_prompt(persona: Optional[Persona], store: Store) -> str:
    parts: List[str] = [
        "You are an expert copywriter for a Japanese second-hand goods retailer.",
        f"You are writing a buyback/product article for the store: {store.name}.",
        "Write natural, engaging, SEO-friendly Japanese unless instructed otherwise.",
    ]
    if persona:
        parts.append(f"Persona: {persona.name}. {persona.description}")
        if persona.tone:
            parts.append(f"Tone: {persona.tone}.")
        if persona.writing_style:
            parts.append(f"Writing style: {persona.writing_style}.")
        if persona.system_prompt:
            parts.append(persona.system_prompt)
    return "\n".join(parts)


def _rules_by_type(rules: List[ContentRule], rule_type: ContentRuleType) -> List[str]:
    return [r.value for r in rules if r.rule_type == rule_type and r.is_active]


def build_user_prompt(
    purchase: Purchase,
    rules: List[ContentRule],
    *,
    user_instructions: Optional[str] = None,
    regeneration_scope: Optional[RegenerationScope] = None,
    regeneration_instruction: Optional[str] = None,
    target_section: Optional[str] = None,
    previous_body: Optional[str] = None,
) -> str:
    lines: List[str] = ["## Product information"]
    fields = {
        "Manufacturer": purchase.manufacturer,
        "Product name": purchase.product_name,
        "Model number": purchase.model_number,
        "Category": purchase.category,
        "Condition": purchase.condition,
        "Characteristics": purchase.characteristics,
        "Price": purchase.price,
        "Notes": purchase.manual_notes,
    }
    for label, value in fields.items():
        if value not in (None, ""):
            lines.append(f"- {label}: {value}")
    if purchase.extra_info:
        for key, value in purchase.extra_info.items():
            lines.append(f"- {key}: {value}")

    prohibited = _rules_by_type(rules, ContentRuleType.PROHIBITED_WORD)
    if prohibited:
        lines.append("\n## Prohibited words (must NOT appear)")
        lines.append(", ".join(prohibited))

    contexts = _rules_by_type(rules, ContentRuleType.PROHIBITED_CONTEXT)
    if contexts:
        lines.append("\n## Prohibited contexts (avoid these claims/themes)")
        lines.extend(f"- {c}" for c in contexts)

    brand = _rules_by_type(rules, ContentRuleType.BRAND_RULE)
    if brand:
        lines.append("\n## Common brand rules")
        lines.extend(f"- {b}" for b in brand)

    structure = _rules_by_type(rules, ContentRuleType.STRUCTURE)
    lines.append("\n## Required article structure")
    if structure:
        lines.extend(f"- {s}" for s in structure)
    else:
        lines.append("- Title, introduction, 2-4 headed sections, and a short excerpt.")

    combined_instructions = user_instructions or purchase.user_instructions
    if combined_instructions:
        lines.append("\n## Additional user instructions")
        lines.append(combined_instructions)

    if regeneration_scope:
        lines.append("\n## Regeneration request")
        lines.append(_regeneration_directive(regeneration_scope, target_section))
        if regeneration_instruction:
            lines.append(f"Instruction: {regeneration_instruction}")
        if previous_body:
            lines.append("\n## Previous version (for reference / to differ from)")
            lines.append(previous_body[:4000])

    lines.append("\n" + ARTICLE_JSON_SCHEMA)
    return "\n".join(lines)


# ==========================================================================
# Buyersbox EXPERIENCE style (from live articles on buyersbox.co.jp)
# ==========================================================================
BUYERSBOX_JSON_SCHEMA = (
    "Respond ONLY with JSON using exactly these keys:\n"
    "body (string: HTML of <p> paragraphs only; may include <strong> and emoji; "
    "NO <h1>, <h2>, phone numbers, store addresses, LINE links, or VVF/footer blocks),\n"
    "excerpt (string, 60-120 Japanese chars: include product name + store/area + "
    "買取 CTA; this becomes the SEO meta description),\n"
    "category_suggestion (string: one or more names from the allowed WordPress "
    "product category list, joined with Japanese comma 「、」 "
    "e.g. 建材、ペアコイル),\n"
    "tag_suggestions (array of 2-5 Japanese strings: maker and product type only. "
    "Do NOT include city, ward, prefecture, or area names such as 札幌市東区 / 豊平区)."
)

# Few-shot bodies distilled from real EXPERIENCE posts (variable part only).
STYLE_EXAMPLE_GAL = """\
<p>こんにちは～🙋‍♀️パワトレギャルです💕</p>
<p>本日は豊平店にて、<strong>ケンウッドのカーナビ「MDV-L613W」</strong>を2台買取させていただきました🚗✨</p>
<p>新品が2台並ぶと「どっちの車に付けようかな～」なんて妄想しちゃいます🤣<br />
…免許はあるんですけど、方向音痴なので結局ナビ頼りなんですけどね😂🗺️</p>
<p>パワトレは電線や工具のイメージが強いかもしれませんが、<strong>カーナビやカー用品も買取しています！</strong>✨</p>
<p>札幌市豊平区でカーナビ買取ならパワトレへ📍<br />
ケンウッドをはじめ、カロッツェリア・パナソニック・アルパインなど各メーカーも大歓迎！</p>
<p>新品・未使用品はもちろん、余剰在庫や倉庫整理品もお気軽にお持ち込みください😊🙌</p>"""

STYLE_EXAMPLE_OJISAN = """\
<p>どうも、パワトレおじさんです👨</p>
<p>本日は苗穂店にて、<strong>矢崎のVCTFケーブル 2×0.75</strong>を買取させていただきました⚡</p>
<p>パワトレではVVFをはじめ、<strong>VCTF・IV・CVなど電線全般</strong>を買取しています😊</p>
<p>私は勝手に「包まれ系電線」なんて呼んでるんですが、この丸っこい見た目、なんだか安心感があるんですよね（笑）</p>
<p>なんとも言えない手触りの梱包紙で、結構好きですね。</p>
<p>札幌市東区でVCTFケーブル買取・電線買取ならパワトレ苗穂店へ！<br />
矢崎はもちろん、VVF・IV・CV・LANケーブルなど各種電線を積極買取中です。</p>
<p>余っている電線やケーブルがあれば、一本一本しっかり査定させていただきます👍</p>"""

STYLE_EXAMPLE_SOKUHOU = """\
<p><strong>KENWOOD（ケンウッド） カーナビ MDV-D612W</strong></p>
<p>🚗【買取速報】パワフルトレードセンター豊平店より！</p>
<p>本日は、KENWOOD（ケンウッド）製 カーナビ「MDV-D612W」を<br />
✨<strong>新品</strong>✨で買取させていただきました！</p>
<p>道に迷いがちな方にはまさに救世主…👀<br />
ナビがあるだけで安心感が全然違いますよね🚗³₃（笑）</p>
<p>パワトレでは、<br />
📡 <strong>カーナビ・カー用品の買取も対応中！</strong><br />
新品はもちろん、状態の良い中古品もご相談ください👌</p>
<p>使わずに眠っているカー用品があれば、ぜひ豊平店へ😊<br />
お持ち込みありがとうございました！</p>"""


def _persona_key(persona: Optional[Persona], cfg: dict) -> str:
    """Map persona / config to a style variant: gal | ojisan | sokuhou."""
    if cfg.get("style") in ("gal", "ojisan", "sokuhou"):
        return str(cfg["style"])
    name = (persona.name if persona else "") or ""
    if "おじさん" in name:
        return "ojisan"
    if "速報" in name or "sokuhou" in name.lower():
        return "sokuhou"
    return "gal"


def _persona_intro(key: str, cfg: dict) -> str:
    if key == "ojisan":
        return cfg.get("persona_intro") or "どうも、パワトレおじさんです👨"
    if key == "sokuhou":
        return ""  # product-first style; no greeting line
    return cfg.get("persona_intro") or "こんにちは～🙋‍♀️パワトレギャルです💕"


def _blob(*parts: object) -> str:
    return " ".join(str(p) for p in parts if p)


def _in_family(text: str, family: Iterable[str]) -> bool:
    return any(term in (text or "") for term in family)


def _staff_free_text(raw: Optional[str]) -> str:
    """Extract the staff free-text block from combined user_instructions."""
    text = (raw or "").strip()
    if not text:
        return ""
    marker = "【スタッフ自由記入】"
    if marker in text:
        return text.split(marker, 1)[1].strip()
    # Legacy / plain instructions without the marker still count as free text
    # when no checkbox-topic header is present.
    if "【本文に織り交ぜる追加ネタ" in text:
        return ""
    return text


def _overlap_rule_lines() -> List[str]:
    return [
        "## 同義カテゴリ（対比禁止）",
        "- 「電線」と「VVFケーブル／VCTF／IV／CV／ケーブル」は同じ商品群。別物として対比しない。",
        "- 禁止例：『パワトレは電線や工具だけじゃなく、VVFケーブルも買取しています』",
        "- 禁止例：『VVFのお持ち込みが多いですが、VCTFも大歓迎』のように同群内を対比する文",
        "- 良い例：『パワトレではVVFをはじめ、電線全般を買取しています』",
        "- 「工具だけじゃなくインパクトも」のような同カテゴリ対比も禁止。",
    ]


def _common_prompt_blocks(rules: List[ContentRule]) -> List[str]:
    """Admin-managed common prompts. Keep them from flattening persona voice."""
    common = _rules_by_type(rules, ContentRuleType.COMMON_PROMPT)
    if not common:
        return []
    lines = [
        "## 共通プロンプト（全人格共通・管理画面）",
        "優先順位: 事実・禁止／必須ルール（共通） ＞ 人格の口調・構成・冒頭定型。",
        "共通プロンプトは口調・段落構成・冒頭の決まり文句・絵文字の使い方を上書きしない。",
        "人格ごとの書き方の差（ギャル／おじさん／速報）を均さないこと。",
        "共通は守るべきルールのみ。長い作文指示や全記事同一テンプレ化は禁止。",
        "共通にスタイル指示が含まれていても無視し、人格側の文体を維持すること。",
    ]
    for i, item in enumerate(common, 1):
        lines.append(f"{i}. {item}")
    return lines


def _expand_category_paragraph(category: str, *, wire_family: bool, tool_family: bool) -> str:
    if wire_family:
        return (
            "4. 電線買取をアピールしてよい。"
            "ただし『電線や工具のイメージが…』『だけじゃなく』で"
            f"「{category}」を別物のように対比しない。"
            "『パワトレではVVFをはじめ電線全般を買取しています』のように同義語として書く。"
        )
    if tool_family:
        return (
            "4. 工具買取をアピールしてよい。"
            "工具カテゴリ内の商品を『工具だけじゃなく〜も買取』と対比しない。"
        )
    return (
        f'4. 「パワトレは電線や工具のイメージが強いかもしれませんが、'
        f'<strong>{category}も買取しています！</strong>」に近い文'
        "（カテゴリが電線・工具そのものの場合は自然に言い換える）"
    )


def scrub_redundant_contrast(
    body: str,
    *,
    category: str = "",
    product_name: str = "",
    extra_text: str = "",
) -> str:
    """Rewrite same-family contrast sentences the model still emits.

    Family detection uses purchase product fields only (not the body), so
    intentional contrasts like『電線や工具のイメージが…カーナビも』for non-wire
    goods are left untouched.
    """
    if not body:
        return body
    blob = _blob(category, product_name, extra_text)
    wire = _in_family(blob, WIRE_FAMILY)
    tool = _in_family(blob, TOOL_FAMILY)
    if not wire and not tool:
        return body

    replacement = (
        "パワトレではVVFをはじめ、電線全般を買取しています！"
        if wire
        else "パワトレでは電動工具をはじめ、工具全般を買取しています！"
    )

    def _sub(match: re.Match[str]) -> str:
        inner = match.group(2)
        if not _CONTRAST_RE.search(inner):
            return match.group(0)
        # Keep cross-category contrasts (電線 vs カーナビ etc.).
        other_goods = not _in_family(inner, WIRE_FAMILY if wire else TOOL_FAMILY) and any(
            k in inner
            for k in ("カーナビ", "カー用品", "電化製品", "家電", "建材", "金物")
        )
        if other_goods:
            return match.group(0)
        if wire:
            return f"{match.group(1)}{replacement}{match.group(3)}"
        if tool:
            return f"{match.group(1)}{replacement}{match.group(3)}"
        return match.group(0)

    return _P_RE.sub(_sub, body)


def _competitor_brands(category: str) -> str:
    cat = category or ""
    if any(k in cat for k in ("ナビ", "カー", "電化")):
        return "カロッツェリア・パナソニック・アルパインなど"
    if any(k in cat for k in ("電線", "ケーブル", "VVF", "VCTF", "IV", "CV")):
        return "矢崎・富士・弥栄・愛知電線など"
    if any(k in cat for k in ("工具", "ドリル", "インパクト", "電動")):
        return "マキタ・ハイコーキ・ボッシュ・リョービなど"
    return "各メーカー"


def build_buyersbox_system_prompt(
    cfg: dict,
    persona: Optional[Persona],
    rules: Optional[List[ContentRule]] = None,
) -> str:
    key = _persona_key(persona, cfg)
    intro = _persona_intro(key, cfg)
    common_blocks = _common_prompt_blocks(rules or [])

    parts = [
        "あなたは札幌の買取店「パワフルトレードセンター（通称パワトレ）」の",
        "EXPERIENCEブログ（https://www.buyersbox.co.jp/experience）専用コピーライターです。",
        "出力は日本語のみ。口調・長さ・絵文字量は実店舗の公開記事に合わせます。",
        "",
        "## 文体ルール（厳守）",
        "- 短文・1段落あたり1〜3文。本文はおおむね 450〜800字（HTMLタグ除く・フッター除く）。",
        "- 商品名＋「買取」を本文中に自然に2回以上入れる（SEO）。",
        "- 店舗エリア（例：札幌市豊平区）と店舗名を締めの段落で1回入れる。",
        "- 「です・ます」調。馴れ馴れしくても誇大表現・虚假のスペックは禁止。",
        "- 絵文字は段落あたり最大1〜2個。並べすぎない。",
        "- 商品名・型番は入力どおり正確に。推測で型番を作らない。不明なら書かない。",
        "- 価格・保証・査定額は絶対に書かない。",
        "- HTMLは <p> / <br /> / <strong> のみ。見出し・リスト・リンク禁止。",
        "- 電話番号・LINE・店舗住所・VVF価格・フッターは本文に入れない（システム側が付与）。",
        "- 強調したい商品名・キーフレーズは <strong>…</strong> で囲む。",
        "- 【スタッフ自由記入】がある場合はその内容を本文に必ず残す（個人的な話・雑談も可）。",
        "",
        *_overlap_rule_lines(),
        "",
    ]
    if common_blocks:
        parts.extend(common_blocks)
        parts.append("")

    if key == "gal":
        parts += [
            "## 人格：パワトレギャル",
            f"- 冒頭は必ず「{intro}」",
            "- 明るく少し甘い口調。「～」「…」「（笑）」OK。",
            "- 商品にまつわる軽い自虐・妄想を1つ入れる（例：方向音痴→ナビ）。",
            "",
            "## 良い例（ギャル）",
            STYLE_EXAMPLE_GAL,
        ]
    elif key == "ojisan":
        parts += [
            "## 人格：パワトレおじさん",
            f"- 冒頭は必ず「{intro}」",
            "- 温厚でやや落ち着いた口調。マニア寄りだが押しつけない。",
            "- 商品の見た目・触感の本音コメントを1〜2文。",
            "",
            "## 良い例（おじさん）",
            STYLE_EXAMPLE_OJISAN,
        ]
    else:
        parts += [
            "## 人格：買取速報スタイル",
            "- 冒頭は自己紹介ではなく、商品名の太字行 →「【買取速報】…より！」",
            "- テンポよく、状態（新品など）を目立たせる。",
            "",
            "## 良い例（速報）",
            STYLE_EXAMPLE_SOKUHOU,
        ]

    if persona and persona.system_prompt:
        parts.append("\n## 追加ペルソナ指示")
        parts.append(persona.system_prompt)
    if persona and persona.tone:
        parts.append(f"トーン補足: {persona.tone}")

    return "\n".join(parts)


def build_buyersbox_user_prompt(
    cfg: dict,
    purchase: Purchase,
    rules: List[ContentRule],
    *,
    persona: Optional[Persona] = None,
    user_instructions: Optional[str] = None,
    regeneration_instruction: Optional[str] = None,
    previous_body: Optional[str] = None,
    regeneration_scope: Optional[RegenerationScope] = None,
    target_section: Optional[str] = None,
    similar_articles: Optional[List[dict]] = None,
) -> str:
    key = _persona_key(persona, cfg)
    label = cfg.get("label", "")
    area = cfg.get("area", "")
    products = effective_products(purchase)
    multi = len(products) > 1
    primary = products[0]
    qty = primary["quantity"] or 1
    unit = primary["quantity_unit"] or "点"
    maker = primary["manufacturer"]
    product = primary["product_name"]
    model = primary["model_number"]
    category = (primary["category"] or product or "商品").strip()
    condition = primary["condition"]
    brands = _competitor_brands(_blob(category, product, model))
    store_call = f"{label}店" if label else "当店"
    family_blob = _blob(category, product, model, maker, purchase.category, purchase.product_name)
    wire_family = _in_family(family_blob, WIRE_FAMILY)
    tool_family = _in_family(family_blob, TOOL_FAMILY)
    regenerating = regeneration_scope is not None

    # Exact product phrase used in the purchase announcement.
    product_phrase_parts = [p for p in (maker, product) if p]
    product_phrase = "".join(
        [
            f"{maker}の" if maker else "",
            product or category,
            f"「{model}」" if model else "",
        ]
    ) or category
    bold_phrase = " ".join(product_phrase_parts + ([model] if model else []))

    lines: List[str] = [
        "## 今回の買取（これら以外の事実を捏造しない）",
    ]
    info = {
        "店舗ラベル": label,
        "店舗の呼び方": store_call,
        "エリア（SEO）": area,
        "買取方法": purchase.purchase_method,
        "買取地区": getattr(purchase, "purchase_area", None),
        "メーカー": maker,
        "商品名": product,
        "型番": model,
        "数量": f"{qty}{unit}",
        "状態": condition,
        "カテゴリー": category,
        "特徴": purchase.characteristics,
        "備考": purchase.manual_notes,
    }
    for k, v in info.items():
        if v not in (None, ""):
            lines.append(f"- {k}: {v}")

    if multi:
        lines.append("\n## 買取商品リスト（複数）")
        lines.append("今回はまとめ買取です。以下すべての商品に自然に触れてください。")
        lines.append(
            "画像に複数規格が写っている場合（例：2×1.6mm と 3×1.6mm）は、"
            "メーカー名・商品名・各個数をすべて判定結果どおり本文に反映する。"
            "1商品だけ紹介して他を省略しない。"
        )
        for i, pr in enumerate(products, 1):
            seg = " ".join(
                x for x in (pr["manufacturer"], pr["product_name"], pr["model_number"]) if x
            )
            q = f'（{pr["quantity"]}{pr["quantity_unit"]}）' if (pr["quantity"] or 1) > 1 else ""
            extra = f' / 状態:{pr["condition"]}' if pr["condition"] else ""
            lines.append(f"{i}. {seg or pr['category'] or '商品'}{q}{extra}")

    lines.append("")
    lines.extend(_overlap_rule_lines())

    free_text_early = _staff_free_text(user_instructions or purchase.user_instructions)

    if regenerating:
        lines.append("\n## 再生成時の構成")
        lines.append("前回本文の段落構成を優先する。スタッフが削除した文は復活させない。")
        lines.append(
            "特に『電線や工具だけじゃなく〜も買取』『イメージが強いかもしれませんが〜も買取』"
            "のような同義対比文を、削除済みなら再挿入しない。"
        )
        if free_text_early:
            lines.append(
                "再生成でも【スタッフ自由記入】の内容は落とさない。"
                "前回本文に無い場合は専用段落を追加して反映する。"
            )
    else:
        lines.append("\n## 必須の段落構成（この順で 5〜7 の <p>）")
        if multi:
            lines.append(
                "※ 複数商品のため、②では代表商品だけでなく『まとめてお売りいただいた』旨を述べ、"
                "続く段落で各商品のメーカー名・商品名（規格含む）・個数に触れる文章を必ず生成する"
                "（型番の羅列にしない。1商品だけ書いて他を省略しない）。"
            )
        if key == "sokuhou":
            lines.append(f'1. <p><strong>{bold_phrase or product_phrase}</strong></p>')
            lines.append(
                f'2. <p>🚗【買取速報】パワフルトレードセンター{store_call}より！</p>'
            )
            cond = f"✨<strong>{condition}</strong>✨で" if condition else ""
            lines.append(
                f'3. 「本日は、{product_phrase}を{cond}買取させていただきました！」'
            )
            if free_text_early:
                lines.append(
                    "4. 【スタッフ自由記入】の内容を必ず1段落で反映"
                    "（個人的な話・雑談・現場のひとこと。省略禁止）。"
                )
                lines.append(
                    _expand_category_paragraph(
                        category, wire_family=wire_family, tool_family=tool_family
                    ).replace("4. ", "5. ", 1)
                )
                next_n = 6
            else:
                lines.append(
                    _expand_category_paragraph(
                        category, wire_family=wire_family, tool_family=tool_family
                    )
                )
                next_n = 5
        else:
            lines.append("1. 冒頭の自己紹介（システム指定どおり）")
            lines.append(
                f'2. 「本日は{store_call}にて、<strong>{product_phrase}</strong>を'
                f'{qty}{unit}買取させていただきました」＋絵文字1つ'
            )
            if condition:
                lines.append(f'   （状態が分かる場合は自然に「{condition}」と触れてよい）')

            if free_text_early:
                lines.append(
                    "3. 【スタッフ自由記入】の内容を必ず1段落で反映"
                    "（個人的な話・雑談・現場のひとこと。省略禁止。商品紹介の直後に置く）。"
                )
                lines.append("4. 商品に紐づく短い人間味コメント（1〜2文）。スペック羅列は禁止。")
                lines.append(
                    _expand_category_paragraph(
                        category, wire_family=wire_family, tool_family=tool_family
                    ).replace("4. ", "5. ", 1)
                )
                next_n = 6
            else:
                lines.append("3. 商品に紐づく短い人間味コメント（1〜2文）。スペック羅列は禁止。")
                lines.append(
                    _expand_category_paragraph(
                        category, wire_family=wire_family, tool_family=tool_family
                    )
                )
                next_n = 5
        if area:
            lines.append(
                f'{next_n}. 「{area}で{category}買取ならパワトレへ📍」＋'
                f'「{maker or "当メーカー"}をはじめ、{brands}も大歓迎」'
            )
            next_n += 1
        lines.append(
            f"{next_n}. 締め："
            "「新品・未使用品はもちろん、余剰在庫や倉庫整理品 / 状態の良い中古もお気軽に」"
            "のいずれか近い表現。お持ち込みありがとうで終えてよい。"
        )

    lines.append("\n## 品質チェック")
    lines.append("- 入力にない型番・数量・状態を追加していないか")
    lines.append("- 電話番号 / LINE / 定型フッターを本文に入れていないか")
    lines.append("- 例文のコピペではなく、今回の商品向けに言い換えたか")
    lines.append("- 類似記事と表現が丸かぶりしない程度に新鮮な言い回しか")
    if _staff_free_text(user_instructions or purchase.user_instructions):
        lines.append(
            "- 【スタッフ自由記入】の内容が本文のどこか1段落以上に残っているか（最重要）"
        )

    common_blocks = _common_prompt_blocks(rules)
    if common_blocks:
        lines.append("")
        lines.extend(common_blocks)

    brand = _rules_by_type(rules, ContentRuleType.BRAND_RULE)
    if brand:
        lines.append("\n## ブランド共通ルール")
        lines.extend(f"- {b}" for b in brand)

    prohibited = _rules_by_type(rules, ContentRuleType.PROHIBITED_WORD)
    if prohibited:
        lines.append("\n## 使用禁止ワード")
        lines.append("、".join(prohibited))
    contexts = _rules_by_type(rules, ContentRuleType.PROHIBITED_CONTEXT)
    if contexts:
        lines.append("\n## 禁止コンテキスト")
        lines.extend(f"- {c}" for c in contexts)

    combined = user_instructions or purchase.user_instructions
    free_text = _staff_free_text(combined)
    if combined:
        lines.append("\n## スタッフ追加指示（最優先・省略禁止）")
        lines.append(combined)
        if "【本文に織り交ぜる追加ネタ" in combined:
            lines.append(
                "チェック済みの追加ネタは本文の自然な流れの中に短く織り交ぜること。"
                "商品紹介が主役であり、ネタで本文を埋め尽くさないこと。"
            )
        if free_text:
            lines.append(
                "【スタッフ自由記入】は本文に必ず反映すること（省略・無視・『雰囲気だけ』の置き換え禁止）。"
                "買取データに無い個人的な話・雑談・感想・現場のひとことでも、"
                "スタッフが書いた内容は使える事実として1段落以上で自然に書く。"
                "価格・電話番号・LINE・保証・査定額だけは書かない。"
                "チェック済みネタより自由記入を優先して残すこと。"
            )
            lines.append("自由記入の原文（言い回しは整えてよいが意味は落とさない）:")
            lines.append(free_text)

    if similar_articles:
        lines.append("\n## 類似しやすい過去記事（構成・表現の重複を避ける）")
        lines.append(
            "以下は同一業種・近い商品の公開記事です。"
            "商品スペック等の事実は今回の買取データのみを使い、"
            "スタッフ自由記入の内容は除外せず本文に残すこと。"
            "言い回し・段落構成・締めの型をコピーしないこと。"
        )
        for i, item in enumerate(similar_articles, 1):
            score_pct = int((item.get("score") or 0) * 100)
            lines.append(f"{i}. [{score_pct}%類似] {item.get('title', '')}")
            if item.get("preview"):
                lines.append(f"   抜粋: {item['preview']}")

    if regeneration_scope:
        lines.append("\n## 再生成範囲")
        lines.append(_regeneration_directive(regeneration_scope, target_section))
        if regeneration_scope == RegenerationScope.SECTION and target_section and previous_body:
            from app.services import text_utils

            indices = [
                int(x.strip())
                for x in str(target_section).split(",")
                if x.strip().isdigit()
            ]
            paragraphs = text_utils.extract_body_paragraphs(previous_body)
            if indices:
                lines.append(
                    "次の段落のみ言い回しを大きく変えて書き換えること。"
                    "それ以外の段落は前回と同一の文言を維持。"
                )
                for idx in indices:
                    if 0 <= idx < len(paragraphs):
                        lines.append(f"- 段落{idx + 1}: {paragraphs[idx][:220]}")

    if regeneration_instruction:
        lines.append("\n## 再生成の指示")
        lines.append(regeneration_instruction)
    if previous_body:
        lines.append("\n## 前回本文（削除した文は復活させない。丸写しも禁止）")
        lines.append(previous_body[:2500])

    from app.services.wordpress_categories import allowed_category_prompt_list

    lines.append("\n## 許可された WordPress カテゴリー（category_suggestion）")
    lines.append(allowed_category_prompt_list())
    lines.append(
        "category_suggestion には上のリストから1つ以上を「、」区切りで入れること"
        "（例: 建材、ペアコイル / 工具、中古電動工具）。"
        "購入・解析で指定されたカテゴリーがあればそれを優先。"
        "EXPERIENCE / NEWS は選ばない（システム側で EXPERIENCE を自動付与する）。"
        "リストに無い名称は絶対に出力しない（新規カテゴリーは作成されず無視される）。"
        "該当が無ければ最も近いものを1つだけ選ぶ。"
    )

    lines.append("\n" + BUYERSBOX_JSON_SCHEMA)
    return "\n".join(lines)


def _regeneration_directive(scope: RegenerationScope, target_section: Optional[str]) -> str:
    return {
        RegenerationScope.FULL: "Regenerate the entire article with fresh wording.",
        RegenerationScope.TITLE: "Regenerate ONLY the title; keep other fields consistent.",
        RegenerationScope.INTRODUCTION: "Regenerate ONLY the introduction.",
        RegenerationScope.SECTION: (
            f"Regenerate ONLY the specified paragraph(s): {target_section}. "
            "Return the full body HTML with unchanged paragraphs kept verbatim."
        ),
        RegenerationScope.DIFFERENT_TONE: "Rewrite the article using a clearly different tone.",
        RegenerationScope.MORE_DIFFERENT: (
            "Rewrite the article to be substantially different in structure and "
            "wording from previous/published articles while keeping facts accurate."
        ),
    }.get(scope, "Regenerate the entire article.")
