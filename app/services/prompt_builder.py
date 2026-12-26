"""Builds the system/user prompts for article generation & regeneration
(workflows 5 & 8), assembling persona, brand rules, structure and prohibited
words per the specification.

Buyersbox-style prompts are tuned from live EXPERIENCE articles:
https://www.buyersbox.co.jp/experience
"""
from __future__ import annotations

from typing import List, Optional

from app.enums import ContentRuleType, RegenerationScope
from app.models import ContentRule, Persona, Purchase, Store
from app.services.article_template import effective_products

ARTICLE_JSON_SCHEMA = (
    "回答は必ず次のキーだけを持つJSONのみで返してください："
    "title（文字列）、introduction（文字列）、"
    "headings（{heading: 文字列, content: 文字列} の配列）、"
    "body（文字列：記事本文全体のHTML）、excerpt（文字列、120字以内）、"
    "category_suggestion（文字列）、tag_suggestions（文字列の配列）。"
)


def build_system_prompt(persona: Optional[Persona], store: Store) -> str:
    parts: List[str] = [
        "あなたは日本のリユースショップ（買取店）の熟練コピーライターです。",
        f"店舗「{store.name}」の買取・商品紹介記事を書きます。",
        "特に指示がない限り、自然で読みやすく、SEOを意識した日本語で書いてください。",
    ]
    if persona:
        parts.append(f"人格：{persona.name}。{persona.description}")
        if persona.tone:
            parts.append(f"トーン：{persona.tone}。")
        if persona.writing_style:
            parts.append(f"文体：{persona.writing_style}。")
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
    lines: List[str] = ["## 商品情報"]
    fields = {
        "メーカー": purchase.manufacturer,
        "商品名": purchase.product_name,
        "型番": purchase.model_number,
        "カテゴリー": purchase.category,
        "状態": purchase.condition,
        "特徴": purchase.characteristics,
        "価格": purchase.price,
        "備考": purchase.manual_notes,
    }
    for label, value in fields.items():
        if value not in (None, ""):
            lines.append(f"- {label}: {value}")
    if purchase.extra_info:
        for key, value in purchase.extra_info.items():
            lines.append(f"- {key}: {value}")

    prohibited = _rules_by_type(rules, ContentRuleType.PROHIBITED_WORD)
    if prohibited:
        lines.append("\n## 使用禁止ワード（絶対に使わない）")
        lines.append("、".join(prohibited))

    contexts = _rules_by_type(rules, ContentRuleType.PROHIBITED_CONTEXT)
    if contexts:
        lines.append("\n## 禁止コンテキスト（次の主張・話題は避ける）")
        lines.extend(f"- {c}" for c in contexts)

    brand = _rules_by_type(rules, ContentRuleType.BRAND_RULE)
    if brand:
        lines.append("\n## 共通ブランドルール")
        lines.extend(f"- {b}" for b in brand)

    structure = _rules_by_type(rules, ContentRuleType.STRUCTURE)
    lines.append("\n## 必須の記事構成")
    if structure:
        lines.extend(f"- {s}" for s in structure)
    else:
        lines.append("- タイトル、導入文、見出し付きの2〜4セクション、短い抜粋。")

    combined_instructions = user_instructions or purchase.user_instructions
    if combined_instructions:
        lines.append("\n## ユーザーからの追加指示")
        lines.append(combined_instructions)

    if regeneration_scope:
        lines.append("\n## 再生成の依頼")
        lines.append(_regeneration_directive(regeneration_scope, target_section))
        if regeneration_instruction:
            lines.append(f"指示：{regeneration_instruction}")
        if previous_body:
            lines.append("\n## 前回のバージョン（参考用。これとは違う内容にする）")
            lines.append(previous_body[:4000])

    lines.append("\n" + ARTICLE_JSON_SCHEMA)
    return "\n".join(lines)


# ==========================================================================
# Buyersbox EXPERIENCE style (from live articles on buyersbox.co.jp)
# ==========================================================================
BUYERSBOX_JSON_SCHEMA = (
    "回答は必ず次のキーだけを持つJSONのみで返してください：\n"
    "body（文字列：<p> 段落のみのHTML。<strong> と絵文字は使用可。"
    "<h1>・<h2>・電話番号・店舗住所・LINEリンク・VVF／フッターのブロックは入れない）、\n"
    "excerpt（文字列、日本語で60〜120字：商品名＋店舗／エリア＋買取の案内（CTA）を含める。"
    "SEOのメタディスクリプションになる）、\n"
    "category_suggestion（文字列：許可された WordPress 商品カテゴリー一覧にある名称を1つ以上、"
    "読点「、」でつなぐ。例：建材、ペアコイル）、\n"
    "tag_suggestions（日本語の文字列2〜5個の配列：メーカーと商品の種類のみ。"
    "札幌市東区・豊平区のような市・区・都道府県・エリア名は入れない）。"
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
<p>VVFケーブルのお持ち込みが多い当店ですが、こういう<strong>VCTFケーブル</strong>ももちろん大歓迎です😊</p>
<p>私は勝手に「包まれ系電線」なんて呼んでるんですが、この丸っこい見た目、なんだか安心感があるんですよね（笑）</p>
<p>なんとも言えない手触りの梱包紙で、結構好きですね。</p>
<p>札幌市東区でVCTFケーブル買取・電線買取ならパワトレ苗穂店へ！<br />
矢崎はもちろん、VVF・IV・CV・LANケーブルなど各種電線を積極買取中です。</p>
<p>「VVFじゃないから売れないかな？」と思っている電線こそ、一度お持ちください。一本一本しっかり査定させていただきます👍</p>"""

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


def _competitor_brands(category: str) -> str:
    cat = category or ""
    if any(k in cat for k in ("ナビ", "カー", "電化")):
        return "カロッツェリア・パナソニック・アルパインなど"
    if any(k in cat for k in ("電線", "ケーブル", "VVF", "VCTF", "IV", "CV")):
        return "矢崎・富士・弥栄・愛知電線など"
    if any(k in cat for k in ("工具", "ドリル", "インパクト", "電動")):
        return "マキタ・ハイコーキ・ボッシュ・リョービなど"
    return "各メーカー"


def build_buyersbox_system_prompt(cfg: dict, persona: Optional[Persona]) -> str:
    key = _persona_key(persona, cfg)
    intro = _persona_intro(key, cfg)

    parts = [
        "あなたは札幌の買取店「パワフルトレードセンター（通称パワトレ）」の",
        "EXPERIENCEブログ（https://www.buyersbox.co.jp/experience）専用コピーライターです。",
        "出力は日本語のみ。口調・長さ・絵文字量は実店舗の公開記事に合わせます。",
        "",
        "## 文体ルール（厳守）",
        "- 短文・1段落あたり1〜3文。本文はおおむね 450〜800字（HTMLタグ除く・フッター除く）。",
        "- 商品名＋「買取」を本文中に自然に2回以上入れる（SEO）。",
        "- 店舗エリア（例：札幌市豊平区）と店舗名を締めの段落で1回入れる。",
        "- 「です・ます」調。馴れ馴れしくても誇大表現・虚偽のスペックは禁止。",
        "- 絵文字は段落あたり最大1〜2個。並べすぎない。",
        "- 商品名・型番は入力どおり正確に。推測で型番を作らない。不明なら書かない。",
        "- 価格・保証・査定額は絶対に書かない。",
        "- HTMLは <p> / <br /> / <strong> のみ。見出し・リスト・リンク禁止。",
        "- 電話番号・LINE・店舗住所・VVF価格・フッターは本文に入れない（システム側が付与）。",
        "- 強調したい商品名・キーフレーズは <strong>…</strong> で囲む。",
        "",
    ]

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
    brands = _competitor_brands(category)
    store_call = f"{label}店" if label else "当店"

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
        for i, pr in enumerate(products, 1):
            seg = " ".join(
                x for x in (pr["manufacturer"], pr["product_name"], pr["model_number"]) if x
            )
            q = f'（{pr["quantity"]}{pr["quantity_unit"]}）' if (pr["quantity"] or 1) > 1 else ""
            extra = f' / 状態:{pr["condition"]}' if pr["condition"] else ""
            lines.append(f"{i}. {seg or pr['category'] or '商品'}{q}{extra}")

    lines.append("\n## 必須の段落構成（この順で 5〜7 の <p>）")
    if multi:
        lines.append(
            "※ 複数商品のため、②では代表商品ではなく『まとめてお売りいただいた』旨を述べ、"
            "続く段落で各商品を1〜2文ずつ自然に紹介する（型番の羅列にしない）。"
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
    else:
        lines.append(f'1. 冒頭の自己紹介（システム指定どおり）')
        lines.append(
            f'2. 「本日は{store_call}にて、<strong>{product_phrase}</strong>を'
            f'{qty}{unit}買取させていただきました」＋絵文字1つ'
        )
        if condition:
            lines.append(f'   （状態が分かる場合は自然に「{condition}」と触れてよい）')

    lines.append("3. 商品に紐づく短い人間味コメント（1〜2文）。スペック羅列は禁止。")
    lines.append(
        f'4. 「パワトレは電線や工具のイメージが強いかもしれませんが、'
        f'<strong>{category}も買取しています！</strong>」に近い文'
        "（カテゴリが電線・工具そのものの場合は自然に言い換える）"
    )
    if area:
        lines.append(
            f'5. 「{area}で{category}買取ならパワトレへ📍」＋'
            f'「{maker or "当メーカー"}をはじめ、{brands}も大歓迎」'
        )
    lines.append(
        "6. 締め："
        "「新品・未使用品はもちろん、余剰在庫や倉庫整理品 / 状態の良い中古もお気軽に」"
        "のいずれか近い表現。お持ち込みありがとうで終えてよい。"
    )

    lines.append("\n## 品質チェック")
    lines.append("- 入力にない型番・数量・状態を追加していないか")
    lines.append("- 電話番号 / LINE / 定型フッターを本文に入れていないか")
    lines.append("- 例文のコピペではなく、今回の商品向けに言い換えたか")
    lines.append("- 類似記事と表現が丸かぶりしない程度に新鮮な言い回しか")

    prohibited = _rules_by_type(rules, ContentRuleType.PROHIBITED_WORD)
    if prohibited:
        lines.append("\n## 使用禁止ワード")
        lines.append("、".join(prohibited))
    contexts = _rules_by_type(rules, ContentRuleType.PROHIBITED_CONTEXT)
    if contexts:
        lines.append("\n## 禁止コンテキスト")
        lines.extend(f"- {c}" for c in contexts)

    combined = user_instructions or purchase.user_instructions
    if combined:
        lines.append("\n## スタッフ追加指示（優先）")
        lines.append(combined)
        if "【本文に織り交ぜる追加ネタ" in combined:
            lines.append(
                "チェック済みの追加ネタは本文の自然な流れの中に短く織り交ぜること。"
                "商品紹介が主役であり、ネタで本文を埋め尽くさないこと。"
            )

    if regeneration_instruction:
        lines.append("\n## 再生成の指示")
        lines.append(regeneration_instruction)
    if previous_body:
        lines.append("\n## 前回本文（丸写し禁止・差異を出せ）")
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
        RegenerationScope.FULL: "記事全体を新しい言い回しで書き直してください。",
        RegenerationScope.TITLE: "タイトルだけを作り直してください。他の項目は内容を変えずに保ちます。",
        RegenerationScope.INTRODUCTION: "導入文だけを作り直してください。",
        RegenerationScope.SECTION: f"次のセクションだけを作り直してください：{target_section}。",
        RegenerationScope.DIFFERENT_TONE: "はっきりと違うトーンで記事を書き直してください。",
        RegenerationScope.MORE_DIFFERENT: (
            "事実は正確に保ったまま、過去の記事・公開済みの記事とは構成も言い回しも"
            "大きく異なるように書き直してください。"
        ),
    }.get(scope, "記事全体を作り直してください。")
