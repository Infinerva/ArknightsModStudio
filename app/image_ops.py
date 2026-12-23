"""Image processing utilities for Arknights M4A illustrations, portraits, and avatars."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from PIL import Image, ImageOps


@dataclass
class NormCropRect:
    """Normalized crop rectangle in [0.0, 1.0] coordinates relative to source image."""

    x: float
    y: float
    w: float
    h: float

    def clamp(self) -> "NormCropRect":
        w = max(0.05, min(1.0, self.w))
        h = max(0.05, min(1.0, self.h))
        x = max(0.0, min(1.0 - w, self.x))
        y = max(0.0, min(1.0 - h, self.y))
        return NormCropRect(x, y, w, h)

    def to_pixels(self, img_w: int, img_h: int) -> Tuple[int, int, int, int]:
        r = self.clamp()
        left = int(round(r.x * img_w))
        top = int(round(r.y * img_h))
        right = max(left + 1, int(round((r.x + r.w) * img_w)))
        bottom = max(top + 1, int(round((r.y + r.h) * img_h)))
        right = min(img_w, right)
        bottom = min(img_h, bottom)
        return left, top, right, bottom


@dataclass
class IllustTransform:
    """Transform parameters when fitting an illustration into a square canvas."""

    square_fit: bool = True
    canvas_size: int = 2048
    scale: float = 1.0  # 0.25 .. 2.5
    offset_x: float = 0.0  # normalized to canvas_size (-0.5 .. 0.5)
    offset_y: float = 0.0  # normalized to canvas_size (-0.5 .. 0.5)


def load_rgba_image(path: str | Path) -> Image.Image:
    """Load an image file with EXIF orientation applied and converted to RGBA."""
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        return img.convert("RGBA")


def smart_crop_for_subject(
    img: Image.Image,
    target_aspect: float,
    mode: str = "portrait",
) -> NormCropRect:
    """Compute a subject-aware initial crop using the non-transparent bounding box.

    For transparent character illustrations, this focuses on the character's upper body
    (for 1:2 squad portrait) or head/face region (for 1:1 avatar) instead of the entire
    padded canvas.
    """
    rgba = img.convert("RGBA")
    img_w, img_h = rgba.size
    if img_w <= 0 or img_h <= 0:
        return NormCropRect(0.0, 0.0, 1.0, 1.0)

    # Use alpha >= 16 mask to ignore faint halo/noise when finding the character bounds
    alpha = rgba.getchannel("A")
    mask = alpha.point(lambda p: 255 if p >= 16 else 0)
    bbox = mask.getbbox() or (0, 0, img_w, img_h)
    bx0, by0, bx1, by1 = bbox
    bw = max(1, bx1 - bx0)
    bh = max(1, by1 - by0)

    # Estimate horizontal center using the upper 35% of the subject (where head/torso usually sit)
    upper_y1 = min(by1, by0 + max(1, int(bh * 0.35)))
    upper_bbox = mask.crop((bx0, by0, bx1, upper_y1)).getbbox()
    if upper_bbox:
        ux0, _uy0, ux1, _uy1 = upper_bbox
        subject_cx = bx0 + (ux0 + ux1) / 2.0
    else:
        subject_cx = (bx0 + bx1) / 2.0

    if mode == "avatar":
        # Tight 1:1 headshot near top of subject
        desired_h = bh * 0.28
        desired_w = desired_h * target_aspect
        top_y = by0 + bh * 0.02
    else:
        # 1:2 upper-body / bust squad card
        desired_h = bh * 0.56
        desired_w = desired_h * target_aspect
        top_y = by0 + bh * 0.01

    # Clamp dimensions to fit inside the image while strictly keeping target_aspect
    max_w = min(float(img_w), float(img_h) * target_aspect)
    min_w = max(24.0, max_w * 0.12)
    crop_w = max(min_w, min(max_w, desired_w))
    crop_h = crop_w / target_aspect

    left = max(0.0, min(img_w - crop_w, subject_cx - crop_w / 2.0))
    top = max(0.0, min(img_h - crop_h, top_y))

    return NormCropRect(
        left / img_w,
        top / img_h,
        crop_w / img_w,
        crop_h / img_h,
    ).clamp()


def default_crop_for_aspect(
    img_w: int,
    img_h: int,
    target_aspect: float,
    vertical_bias: float = 0.12,
    fill_ratio: float = 0.72,
) -> NormCropRect:
    """Compute a sensible initial crop rectangle with given width/height aspect ratio.

    Args:
        img_w, img_h: Source image pixel dimensions.
        target_aspect: Desired crop width / height (e.g. 0.5 for 1:2 portrait, 1.0 for 1:1 avatar).
        vertical_bias: Top bias (smaller places crop higher near character head/upper body).
        fill_ratio: Fraction of max inscribed box to use initially.
    """
    if img_w <= 0 or img_h <= 0:
        return NormCropRect(0.0, 0.0, 1.0, 1.0)

    # Max inscribed box of target_aspect inside (img_w, img_h)
    if img_w / img_h >= target_aspect:
        max_h = float(img_h)
        max_w = max_h * target_aspect
    else:
        max_w = float(img_w)
        max_h = max_w / target_aspect

    crop_w = max_w * fill_ratio
    crop_h = max_h * fill_ratio

    norm_w = crop_w / img_w
    norm_h = crop_h / img_h
    norm_x = (1.0 - norm_w) / 2.0
    norm_y = min(max(0.0, vertical_bias), max(0.0, 1.0 - norm_h))
    return NormCropRect(norm_x, norm_y, norm_w, norm_h).clamp()


def render_illustration(src: Image.Image, transform: IllustTransform) -> Image.Image:
    """Render the final illustration RGBA image."""
    rgba = src.convert("RGBA")
    if not transform.square_fit:
        return rgba

    size = max(256, int(transform.canvas_size))
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    src_w, src_h = rgba.size
    if src_w <= 0 or src_h <= 0:
        return canvas

    base_fit = min(size / src_w, size / src_h)
    final_scale = max(0.1, base_fit * max(0.1, transform.scale))
    new_w = max(1, int(round(src_w * final_scale)))
    new_h = max(1, int(round(src_h * final_scale)))

    resized = rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)

    paste_x = int(round((size - new_w) / 2.0 + transform.offset_x * size))
    paste_y = int(round((size - new_h) / 2.0 + transform.offset_y * size))
    canvas.alpha_composite(resized, (paste_x, paste_y))
    return canvas


def render_cropped_asset(
    src: Image.Image,
    crop: NormCropRect,
    target_w: int,
    target_h: int,
) -> Image.Image:
    """Crop source image by normalized rectangle and resize smoothly to target dimensions."""
    rgba = src.convert("RGBA")
    box = crop.to_pixels(*rgba.size)
    cropped = rgba.crop(box)
    return cropped.resize((max(1, target_w), max(1, target_h)), Image.Resampling.LANCZOS)


def save_png(img: Image.Image, dest: Path) -> None:
    """Save an RGBA image as standard PNG."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGBA").save(dest, format="PNG", optimize=True)
