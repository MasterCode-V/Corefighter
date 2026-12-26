"""Staff photos for the NEWS staff blog: make an upload safe to publish.

A photo straight from a phone says where it was taken (GPS position in its
EXIF / XMP data), may be stored sideways, and is far larger than a web page
needs. Every upload is therefore written again before it is stored:

* turned upright (the EXIF orientation is applied to the pixels),
* colours converted to sRGB (iPhone photos are Display P3),
* all metadata removed, the position included,
* scaled down to ``MAX_SIDE`` on its long side.

The work is CPU-bound: call these from ``asyncio.to_thread``.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

# At DEBUG level Pillow logs every EXIF tag it reads, the GPS position included.
logging.getLogger("PIL").setLevel(logging.INFO)

MAX_SIDE = 2048        # stored photo (also what WordPress receives)
THUMB_SIDE = 480       # lists and the photo panel
AI_MAX_SIDE = 1536     # the copy the vision model looks at
MAX_PIXELS = 100_000_000
JPEG_QUALITY = 88
# A PNG this large after scaling is a photograph, not a screenshot: store it as JPEG.
PNG_PHOTO_BYTES = 1_500_000

# Only these decoders are tried. (A multi-picture JPEG from a phone, "MPO", is
# opened by the JPEG decoder and reports that format.)
_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
# ISO-BMFF brands of the formats phones use that Pillow cannot read here.
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"avif", b"avis")


class PhotoError(ValueError):
    """The upload cannot be used. The message is shown to staff."""


@dataclass
class Photo:
    data: bytes
    content_type: str
    ext: str
    width: int
    height: int
    thumb: bytes  # small JPEG


def _open(data: bytes) -> Image.Image:
    if not data:
        raise PhotoError("画像ファイルが空です")
    if data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS:
        raise PhotoError("HEIC / AVIF 形式には対応していません。JPEG・PNG・WebP・GIF の写真を選んでください")
    try:
        img = Image.open(io.BytesIO(data), formats=_FORMATS)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise PhotoError("画像の縦横サイズが大きすぎます") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise PhotoError("対応していない画像形式です。JPEG・PNG・WebP・GIF の写真を選んでください") from exc
    if img.width * img.height > MAX_PIXELS:
        raise PhotoError("画像の縦横サイズが大きすぎます")
    return img


def _to_srgb(img: Image.Image) -> Image.Image:
    """Convert a picture that carries another colour profile (Display P3,
    Adobe RGB). Dropping the profile without converting would dull the colours."""
    profile = img.info.get("icc_profile")
    if not profile or img.mode not in ("RGB", "RGBA"):
        return img
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(profile))
        return ImageCms.profileToProfile(img, source, ImageCms.createProfile("sRGB"), outputMode=img.mode)
    except Exception:  # noqa: BLE001 - an odd profile: keep the pixels as they are
        return img


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info


def _pixels(data: bytes, max_side: int) -> tuple[Image.Image, str]:
    """The picture decoded, upright, in sRGB, without metadata, at most
    ``max_side`` long. Returns it with the format it came in."""
    img = _open(data)
    source = img.format or ""
    try:
        if source in ("JPEG", "MPO"):
            # Decode at a reduced size straight away: much less memory for a
            # 50-megapixel phone photo.
            img.draft("RGB", (max_side, max_side))
        img = ImageOps.exif_transpose(img)
        if img.mode == "CMYK":
            img = img.convert("RGB")
        elif _has_alpha(img):
            if img.mode != "RGBA":
                img = img.convert("RGBA")  # also applies a PNG / GIF transparent colour
        elif img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        img = _to_srgb(img)
    except PhotoError:
        raise
    except Exception as exc:  # noqa: BLE001 - a damaged file fails while decoding
        raise PhotoError("画像を読み込めませんでした（ファイルが壊れている可能性があります）") from exc
    # Pillow writes what is in ``info`` back out (JPEG comment and XMP, PNG
    # colour profile): nothing of the original file's metadata may survive.
    img.info.clear()
    return img, source


def _jpeg(img: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    if img.mode != "RGB":
        # Transparent parts become white, not black.
        flat = Image.new("RGB", img.size, (255, 255, 255))
        flat.paste(img, mask=img.getchannel("A") if img.mode == "RGBA" else None)
        img = flat
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def _png(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _thumb(img: Image.Image) -> bytes:
    small = img.copy()
    small.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.Resampling.LANCZOS)
    return _jpeg(small, 80)


def normalize(data: bytes) -> Photo:
    """The upload as it is stored and published."""
    head = _open(data)
    if head.format == "GIF" and getattr(head, "is_animated", False):
        # Re-writing would freeze the animation. A GIF holds no camera data.
        first, _ = _pixels(data, MAX_SIDE)
        return Photo(data=data, content_type="image/gif", ext="gif",
                     width=head.width, height=head.height, thumb=_thumb(first))
    img, source = _pixels(data, MAX_SIDE)
    if img.mode == "RGBA":
        body, content_type, ext = _png(img), "image/png", "png"
    elif source in ("PNG", "GIF"):
        body, content_type, ext = _png(img), "image/png", "png"
        if len(body) > PNG_PHOTO_BYTES:
            body, content_type, ext = _jpeg(img), "image/jpeg", "jpg"
    else:
        body, content_type, ext = _jpeg(img), "image/jpeg", "jpg"
    return Photo(data=body, content_type=content_type, ext=ext,
                 width=img.width, height=img.height, thumb=_thumb(img))


def ai_copy(data: bytes) -> bytes:
    """A smaller JPEG of a stored photo for the vision model."""
    img, _ = _pixels(data, AI_MAX_SIDE)
    return _jpeg(img, 82)
