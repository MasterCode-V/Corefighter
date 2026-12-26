"""Workflow 4: image-analysis worker."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.storage import storage
from app.enums import ImageType, PurchaseStatus
from app.integrations.openai_client import openai_client
from app.models import Job, Purchase, PurchaseImage, PurchaseProduct

MAX_IMAGES_PER_CALL = 8

# Cable / wire size specs that often appear together on one photo.
_SIZE_RE = re.compile(
    r"(?:^|[^\d])(\d)\s*[×xX]\s*([\d.]+)\s*(?:mm²|mm2|㎟|mm)?",
    re.I,
)


def _clean_characteristics(value) -> str | None:
    if isinstance(value, list):
        return "\n".join(str(c) for c in value)
    return value


def _quantity(value) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return 1
    return parsed if parsed > 0 else 1


def _product_has_staff_data(product: PurchaseProduct) -> bool:
    return bool(product.manufacturer or product.product_name or product.model_number)


def _can_replace_products(purchase: Purchase) -> bool:
    """AI may create/replace rows only when staff left product fields blank."""
    if not purchase.products:
        return True
    return not any(_product_has_staff_data(p) for p in purchase.products)


def _product_from_extraction(item: dict, sort_order: int) -> PurchaseProduct:
    return PurchaseProduct(
        sort_order=sort_order,
        manufacturer=item.get("manufacturer"),
        product_name=item.get("product_name"),
        model_number=item.get("model_number"),
        category=item.get("category"),
        condition=item.get("condition"),
        characteristics=_clean_characteristics(item.get("characteristics")),
        quantity=_quantity(item.get("quantity")),
        quantity_unit=item.get("quantity_unit") or "点",
    )


def _item_text(item: dict) -> str:
    parts = [
        item.get("manufacturer"),
        item.get("product_name"),
        item.get("model_number"),
        item.get("category"),
        item.get("condition"),
        _clean_characteristics(item.get("characteristics")),
    ]
    return " ".join(str(p) for p in parts if p)


def _size_keys(text: str) -> list[str]:
    keys: list[str] = []
    for match in _SIZE_RE.finditer(text or ""):
        key = f"{match.group(1)}×{match.group(2)}"
        if key not in keys:
            keys.append(key)
    return keys


def _split_item_by_sizes(item: dict) -> list[dict]:
    """If one collapsed item mentions several sizes (2×1.6 / 3×1.6), explode it."""
    text = _item_text(item)
    sizes = _size_keys(text)
    if len(sizes) < 2:
        return [item]

    base_name = (item.get("product_name") or item.get("category") or "商品").strip()
    # Drop size tokens from the shared name so each row can carry its own size.
    cleaned_name = base_name
    for size in sizes:
        cleaned_name = re.sub(
            re.escape(size).replace("×", r"[×xX]"),
            " ",
            cleaned_name,
            flags=re.I,
        )
    cleaned_name = re.sub(r"\s+", " ", cleaned_name).strip(" /-、") or base_name

    split: list[dict] = []
    for size in sizes:
        row = dict(item)
        row["product_name"] = cleaned_name
        row["model_number"] = size
        # Per-size qty unknown once collapsed — default 1 rather than summing all.
        row["quantity"] = 1
        row["quantity_unit"] = item.get("quantity_unit") or "巻"
        chars = _clean_characteristics(item.get("characteristics")) or ""
        note = f"規格: {size}"
        row["characteristics"] = f"{chars}\n{note}".strip() if chars else note
        split.append(row)
    return split


def _top_level_as_product(extraction: dict) -> dict | None:
    if not any(
        extraction.get(k)
        for k in ("manufacturer", "product_name", "model_number", "category")
    ):
        return None
    return {
        "manufacturer": extraction.get("manufacturer"),
        "product_name": extraction.get("product_name"),
        "model_number": extraction.get("model_number"),
        "category": extraction.get("category"),
        "condition": extraction.get("condition"),
        "quantity": extraction.get("quantity"),
        "quantity_unit": extraction.get("quantity_unit"),
        "characteristics": extraction.get("characteristics"),
    }


def normalize_detected_products(extraction: dict) -> list[dict]:
    """Prefer products[]; fall back to top-level; split collapsed size variants."""
    raw = extraction.get("products")
    items: list[dict] = []
    if isinstance(raw, list):
        items = [item for item in raw if isinstance(item, dict)]
    if not items:
        top = _top_level_as_product(extraction)
        if top:
            items = [top]

    expanded: list[dict] = []
    for item in items:
        expanded.extend(_split_item_by_sizes(item))

    # Dedupe by maker + name + model/size.
    seen: set[str] = set()
    unique: list[dict] = []
    for item in expanded:
        key = "|".join(
            [
                str(item.get("manufacturer") or "").strip().lower(),
                str(item.get("product_name") or "").strip().lower(),
                str(item.get("model_number") or "").strip().lower(),
            ]
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _detected_products(extraction: dict) -> list[dict]:
    """Backward-compatible alias used by tests / callers."""
    return normalize_detected_products(extraction)


def _mirror_first_product(purchase: Purchase, products: list[PurchaseProduct]) -> None:
    if not products:
        return
    first = min(products, key=lambda p: p.sort_order)
    for field in ("manufacturer", "product_name", "model_number", "category", "condition"):
        value = getattr(first, field, None)
        if value and not getattr(purchase, field, None):
            setattr(purchase, field, value)
    if getattr(first, "quantity", None):
        purchase.quantity = first.quantity
    if getattr(first, "quantity_unit", None):
        purchase.quantity_unit = first.quantity_unit


async def _load(images: list[PurchaseImage]) -> tuple[list[bytes], list[str]]:
    payloads: list[bytes] = []
    content_types: list[str] = []
    for img in images[:MAX_IMAGES_PER_CALL]:
        payloads.append(await storage.download_bytes(img.storage_key))
        content_types.append(img.content_type or "image/jpeg")
    return payloads, content_types


def _apply_to_product(product: PurchaseProduct, extraction: dict) -> None:
    """Fill blank product fields from an extraction payload (never overwrite staff input)."""
    # Prefer products[0] when the model nested data there instead of top-level.
    source: dict[str, Any] = extraction
    detected = normalize_detected_products(extraction)
    if detected:
        source = detected[0]

    values = {
        "manufacturer": source.get("manufacturer"),
        "product_name": source.get("product_name"),
        "model_number": source.get("model_number"),
        "category": source.get("category"),
        "condition": source.get("condition"),
        "characteristics": _clean_characteristics(source.get("characteristics")),
    }
    for field, value in values.items():
        if value and not getattr(product, field):
            setattr(product, field, value)
    if source.get("quantity") and product.quantity in (0, 1):
        product.quantity = _quantity(source.get("quantity"))
    if source.get("quantity_unit") and product.quantity_unit in ("", "点"):
        product.quantity_unit = source["quantity_unit"]


def _replace_products_from_detected(purchase: Purchase, detected: list[dict]) -> int:
    purchase.products.clear()
    created = 0
    for idx, item in enumerate(detected):
        purchase.products.append(_product_from_extraction(item, idx))
        created += 1
    _mirror_first_product(purchase, list(purchase.products))
    return created


def _existing_keys(purchase: Purchase) -> set[str]:
    keys: set[str] = set()
    for product in purchase.products:
        keys.add(
            "|".join(
                [
                    (product.manufacturer or "").strip().lower(),
                    (product.product_name or "").strip().lower(),
                    (product.model_number or "").strip().lower(),
                ]
            )
        )
    return keys


def _merge_extra_products(purchase: Purchase, detected: list[dict], next_order: int) -> tuple[int, int]:
    """Append detected products that are not already present. Returns (added, next_order)."""
    existing = _existing_keys(purchase)
    added = 0
    by_index = {p.sort_order: p for p in purchase.products}
    for item in detected:
        key = "|".join(
            [
                str(item.get("manufacturer") or "").strip().lower(),
                str(item.get("product_name") or "").strip().lower(),
                str(item.get("model_number") or "").strip().lower(),
            ]
        )
        if key in existing:
            continue
        while next_order in by_index:
            next_order += 1
        extra = _product_from_extraction(item, next_order)
        purchase.products.append(extra)
        by_index[next_order] = extra
        existing.add(key)
        next_order += 1
        added += 1
    return added, next_order


async def _analyze_per_product(db, purchase: Purchase) -> dict:
    """Each product block owns its detail images, so extract them one by one."""
    groups: dict[int, list[PurchaseImage]] = {}
    for img in purchase.images:
        if img.image_type == ImageType.DETAIL and img.product_index is not None:
            groups.setdefault(img.product_index, []).append(img)

    by_index = {p.sort_order: p for p in purchase.products}
    analysed = 0
    extra_created = 0
    next_order = (max(by_index) + 1) if by_index else 0

    for index in sorted(groups):
        images = sorted(groups[index], key=lambda i: i.sort_order)
        payloads, content_types = await _load(images)
        if not payloads:
            continue
        extraction = await openai_client.analyze_images(
            payloads, content_types, hint=purchase.manual_notes
        )
        product = by_index.get(index)
        if product is None:
            product = PurchaseProduct(sort_order=index, quantity=1, quantity_unit="点")
            purchase.products.append(product)
            by_index[index] = product

        detected = normalize_detected_products(extraction)
        # One detail photo may contain several cable sizes (2×1.6 + 3×1.6). Expand
        # into additional product rows when staff left this block blank.
        if len(detected) >= 2 and not _product_has_staff_data(product):
            _apply_to_product(product, detected[0])
            for item in detected[1:]:
                while next_order in by_index:
                    next_order += 1
                extra = _product_from_extraction(item, next_order)
                purchase.products.append(extra)
                by_index[next_order] = extra
                next_order += 1
                extra_created += 1
        else:
            _apply_to_product(product, extraction if not detected else detected[0])
        analysed += 1

    # Main ARTICLE photos often show every reel together — scan them too.
    article_images = sorted(
        [img for img in purchase.images if img.image_type == ImageType.ARTICLE],
        key=lambda i: i.sort_order,
    )
    article_extras = 0
    if article_images and _can_replace_products(purchase):
        payloads, content_types = await _load(article_images)
        if payloads:
            extraction = await openai_client.analyze_images(
                payloads, content_types, hint=purchase.manual_notes
            )
            purchase.ai_extraction = extraction
            detected = normalize_detected_products(extraction)
            if len(detected) >= 2:
                if not purchase.products:
                    article_extras = _replace_products_from_detected(purchase, detected)
                else:
                    article_extras, next_order = _merge_extra_products(
                        purchase, detected, next_order
                    )
                extra_created += article_extras

    _mirror_first_product(purchase, list(purchase.products))
    return {
        "mode": "per_product",
        "products_analyzed": analysed,
        "extra_products_from_images": extra_created,
        "article_products_added": article_extras,
    }


async def _analyze_combined(db, purchase: Purchase) -> dict:
    images_sorted = sorted(
        purchase.images, key=lambda i: (i.image_type != ImageType.ARTICLE, i.sort_order)
    )
    payloads, content_types = await _load(images_sorted)
    extraction = await openai_client.analyze_images(
        payloads, content_types, hint=purchase.manual_notes
    )

    purchase.ai_extraction = extraction
    detected = normalize_detected_products(extraction)
    primary = detected[0] if detected else extraction
    mapping = {
        "manufacturer": primary.get("manufacturer"),
        "product_name": primary.get("product_name"),
        "model_number": primary.get("model_number"),
        "category": primary.get("category"),
        "condition": primary.get("condition"),
        "characteristics": _clean_characteristics(primary.get("characteristics")),
    }
    for field, value in mapping.items():
        if value and not getattr(purchase, field):
            setattr(purchase, field, value)

    created = 0
    if len(detected) >= 2 and _can_replace_products(purchase):
        created = _replace_products_from_detected(purchase, detected)
    elif len(detected) == 1 and _can_replace_products(purchase) and not purchase.products:
        purchase.products.append(_product_from_extraction(detected[0], 0))
        created = 1
        _mirror_first_product(purchase, list(purchase.products))
    elif len(detected) >= 2 and purchase.products and _can_replace_products(purchase):
        # Expand stubs that under-counted variants in one photo.
        if len(purchase.products) < len(detected):
            created = _replace_products_from_detected(purchase, detected)
    return {
        "mode": "combined",
        "extracted": mapping,
        "products_detected": created or len(detected),
    }


async def handle_image_analysis(db, job: Job, ctx: dict | None = None) -> dict:
    result = await db.execute(
        select(Purchase)
        .options(selectinload(Purchase.images), selectinload(Purchase.products))
        .where(Purchase.id == job.purchase_id)
    )
    purchase = result.scalar_one_or_none()
    if purchase is None:
        raise ValueError("画像解析対象の買取データが見つかりません")
    if not purchase.images:
        raise ValueError("解析する画像がありません")

    purchase.status = PurchaseStatus.IMAGE_ANALYSIS_RUNNING
    await db.commit()

    grouped = any(
        img.image_type == ImageType.DETAIL and img.product_index is not None
        for img in purchase.images
    )
    outcome = (
        await _analyze_per_product(db, purchase)
        if grouped
        else await _analyze_combined(db, purchase)
    )

    purchase.status = PurchaseStatus.ANALYZED
    await db.flush()
    return outcome
