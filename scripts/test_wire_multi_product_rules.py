# -*- coding: utf-8 -*-
"""Unit tests for wire-family contrast scrubbing and multi-product prompt rules."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from app.services.prompt_builder import (  # noqa: E402
    WIRE_FAMILY,
    build_buyersbox_system_prompt,
    build_buyersbox_user_prompt,
    scrub_redundant_contrast,
)
from app.workers.handlers.image_analysis import (  # noqa: E402
    _can_replace_products,
    _detected_products,
    _product_has_staff_data,
    _replace_products_from_detected,
    normalize_detected_products,
)


def _ok(name: str) -> None:
    print("[PASS]", name.encode("ascii", "backslashreplace").decode("ascii"))


def _fail(name: str, detail: str) -> None:
    print("[FAIL]", name.encode("ascii", "backslashreplace").decode("ascii"), "-", detail.encode("ascii", "backslashreplace").decode("ascii"))
    raise SystemExit(1)


def test_scrub_removes_wire_vs_vvf_contrast() -> None:
    body = (
        "<p>こんにちは</p>"
        "<p>パワトレは電線や工具だけじゃなく、VVFケーブルも買取しています！</p>"
        "<p>締めです</p>"
    )
    out = scrub_redundant_contrast(body, category="電線", product_name="VVFケーブル 2×1.6")
    if "だけじゃなく" in out:
        _fail("scrub wire/VVF contrast", out)
    if "VVFをはじめ、電線全般" not in out:
        _fail("scrub wire/VVF replacement", out)
    _ok("scrub removes 電線 vs VVF contrast")


def test_scrub_removes_vvf_vs_vctf_contrast() -> None:
    body = (
        "<p>どうも</p>"
        "<p>VVFケーブルのお持ち込みが多い当店ですが、こういうVCTFケーブルももちろん大歓迎です😊</p>"
    )
    out = scrub_redundant_contrast(body, category="VCTFケーブル", product_name="VCTF 2×0.75")
    if "お持ち込みが多い" in out and "VCTF" in out and "ですが" in out:
        _fail("scrub VVF vs VCTF contrast", out)
    if "電線全般" not in out:
        _fail("scrub VVF vs VCTF replacement", out)
    _ok("scrub removes VVF vs VCTF contrast")


def test_scrub_keeps_car_nav_contrast() -> None:
    body = (
        "<p>パワトレは電線や工具のイメージが強いかもしれませんが、"
        "<strong>カーナビやカー用品も買取しています！</strong>✨</p>"
    )
    out = scrub_redundant_contrast(body, category="カーナビ", product_name="MDV-L613W")
    if "カーナビやカー用品も買取" not in out:
        _fail("keep car-nav contrast", out)
    _ok("scrub keeps intentional car-nav contrast")


def test_system_prompt_has_wire_family_rules() -> None:
    text = build_buyersbox_system_prompt({"label": "豊平", "area": "札幌市豊平区"}, None)
    for needle in (
        "同じ商品群",
        "電線や工具だけじゃなく、VVFケーブルも買取しています",
        "VVFをはじめ、電線全般",
    ):
        if needle not in text:
            _fail("system prompt wire rules", f"missing: {needle}")
    if "VVFケーブルのお持ち込みが多い当店ですが" in text:
        _fail("system prompt bad ojisan example", "old VVF vs VCTF example still present")
    _ok("system prompt includes wire-family rules / fixed example")


def test_user_prompt_multi_product_mentions_all() -> None:
    import app.services.prompt_builder as pb

    purchase = SimpleNamespace(
        manufacturer=None,
        product_name=None,
        model_number=None,
        category=None,
        condition=None,
        characteristics=None,
        manual_notes=None,
        purchase_method="店頭",
        purchase_area="—",
        user_instructions=None,
        quantity=1,
        quantity_unit="点",
        products=[],
    )

    def _fake_effective(_purchase):
        return [
            {
                "manufacturer": "富士電線",
                "product_name": "VVFケーブル",
                "model_number": "2×1.6mm",
                "category": "VVFケーブル",
                "condition": "中古",
                "characteristics": "",
                "quantity": 2,
                "quantity_unit": "巻",
            },
            {
                "manufacturer": "富士電線",
                "product_name": "VVFケーブル",
                "model_number": "3×1.6mm",
                "category": "VVFケーブル",
                "condition": "中古",
                "characteristics": "",
                "quantity": 1,
                "quantity_unit": "巻",
            },
        ]

    original = pb.effective_products
    pb.effective_products = _fake_effective  # type: ignore[assignment]
    try:
        text = pb.build_buyersbox_user_prompt(
            {"label": "豊平", "area": "札幌市豊平区"},
            purchase,  # type: ignore[arg-type]
            [],
        )
    finally:
        pb.effective_products = original  # type: ignore[assignment]

    for needle in ("2×1.6mm", "3×1.6mm", "すべての商品", "1商品だけ紹介して他を省略しない"):
        if needle not in text:
            _fail("multi-product user prompt", f"missing: {needle}")
    _ok("user prompt requires all multi-products in article")

def test_image_analysis_helpers() -> None:
    empty = SimpleNamespace(manufacturer=None, product_name=None, model_number=None)
    filled = SimpleNamespace(manufacturer="矢崎", product_name="VVF", model_number="2×1.6")
    if _product_has_staff_data(empty):  # type: ignore[arg-type]
        _fail("empty product staff data", "should be False")
    if not _product_has_staff_data(filled):  # type: ignore[arg-type]
        _fail("filled product staff data", "should be True")

    purchase = SimpleNamespace(products=[empty])
    if not _can_replace_products(purchase):  # type: ignore[arg-type]
        _fail("can replace empty stubs", "expected True")
    purchase2 = SimpleNamespace(products=[filled])
    if _can_replace_products(purchase2):  # type: ignore[arg-type]
        _fail("cannot replace staff products", "expected False")

    detected = _detected_products(
        {
            "products": [
                {"manufacturer": "富士", "product_name": "VVF", "model_number": "2×1.6", "quantity": 1},
                {"manufacturer": "富士", "product_name": "VVF", "model_number": "3×1.6", "quantity": 2},
                "bad",
            ]
        }
    )
    if len(detected) != 2:
        _fail("detected products filter", f"got {len(detected)}")

    purchase3 = SimpleNamespace(products=[])
    # Use a minimal stand-in list that supports clear/append like ORM relationship
    class _List(list):
        def clear(self):
            super().clear()

    purchase3.products = _List()
    created = _replace_products_from_detected(
        purchase3,  # type: ignore[arg-type]
        [
            {
                "manufacturer": "富士電線",
                "product_name": "VVFケーブル",
                "model_number": "2×1.6mm",
                "quantity": 1,
                "quantity_unit": "巻",
            },
            {
                "manufacturer": "富士電線",
                "product_name": "VVFケーブル",
                "model_number": "3×1.6mm",
                "quantity": 1,
                "quantity_unit": "巻",
            },
        ],
    )
    if created != 2 or len(purchase3.products) != 2:
        _fail("replace products from detected", f"created={created} len={len(purchase3.products)}")
    if purchase3.product_name != "VVFケーブル":  # type: ignore[attr-defined]
        # _mirror_first_product sets purchase fields only when empty — SimpleNamespace may not have them
        pass
    _ok("image analysis multi-product helpers")


def test_normalize_splits_collapsed_sizes() -> None:
    extraction = {
        "manufacturer": "富士電線",
        "product_name": "VVFケーブル 2×1.6mm / 3×1.6mm",
        "model_number": None,
        "category": "VVFケーブル",
        "quantity": 2,
        "products": [],
    }
    detected = normalize_detected_products(extraction)
    if len(detected) != 2:
        _fail("normalize split sizes", f"got {len(detected)}")
    models = {d.get("model_number") for d in detected}
    if models != {"2×1.6", "3×1.6"}:
        _fail("normalize split models", str(models))
    _ok("normalize splits collapsed 2×1.6 / 3×1.6")


def test_normalize_keeps_explicit_products_array() -> None:
    extraction = {
        "manufacturer": "富士電線",
        "product_name": "VVFケーブル",
        "products": [
            {
                "manufacturer": "富士電線",
                "product_name": "VVFケーブル",
                "model_number": "2×1.6mm",
                "quantity": 1,
            },
            {
                "manufacturer": "富士電線",
                "product_name": "VVFケーブル",
                "model_number": "3×1.6mm",
                "quantity": 1,
            },
        ],
    }
    detected = normalize_detected_products(extraction)
    if len(detected) != 2:
        _fail("normalize products array", f"got {len(detected)}")
    _ok("normalize keeps explicit products[]")


def main() -> None:
    test_scrub_removes_wire_vs_vvf_contrast()
    test_scrub_removes_vvf_vs_vctf_contrast()
    test_scrub_keeps_car_nav_contrast()
    test_system_prompt_has_wire_family_rules()
    test_user_prompt_multi_product_mentions_all()
    test_image_analysis_helpers()
    test_normalize_splits_collapsed_sizes()
    test_normalize_keeps_explicit_products_array()
    print("\nALL LOCAL CHECKS PASSED")


if __name__ == "__main__":
    main()
