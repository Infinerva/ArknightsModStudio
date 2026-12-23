"""Spine (chibi / dynamic illustration) naming, .atlas rewriting, alpha merge, and packaging."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Literal, Optional, Tuple

from PIL import Image

from app.image_ops import load_rgba_image
from app.naming import ModTargetSpec, validate_key


SpineKind = Literal["battle_front", "battle_back", "build", "dyn_illust", "dyn_entry"]

SPINE_KIND_META: Dict[SpineKind, Tuple[str, str]] = {
    "battle_front": ("战斗正面小人", "front_"),
    "battle_back": ("战斗背面小人", "back_"),
    "build": ("基建小人", "build_"),
    "dyn_illust": ("动态立绘", "dyn_illust_"),
    "dyn_entry": ("动态入场动画", "entry_dyn_illust_"),
}

SPINE_KIND_ORDER: List[SpineKind] = [
    "battle_front",
    "battle_back",
    "build",
    "dyn_illust",
    "dyn_entry",
]

_ALPHA_SUFFIX_RE = re.compile(r"(\[alpha\]|\[alphe\]|_alpha)$", re.IGNORECASE)
_IMAGE_PAGE_LINE_RE = re.compile(r"^[^\s].+\.(png|jpg|jpeg|webp)$", re.IGNORECASE)
_ATLAS_HEADER_KEY_RE = re.compile(r"^(size|format|filter|repeat|pma|scale)\s*:", re.IGNORECASE)


def spine_base_key(spec: ModTargetSpec) -> str:
    """Resolve M4A Spine base key (char_id for base outfit, skin_key for skin)."""
    if spec.variant == "skin":
        skey = spec.resolved_skin_key
        if not skey or not validate_key(skey):
            raise ValueError("皮肤 ID 无效，请先选择皮肤或输入皮肤后缀")
        return skey
    cid = spec.char_id.strip()
    if not cid:
        raise ValueError("未选择干员 ID")
    return cid


def spine_target_stem(spec: ModTargetSpec, kind: SpineKind) -> str:
    """Build the target filename stem (without extension) for a Spine slot."""
    _, prefix = SPINE_KIND_META[kind]
    return f"{prefix}{spine_base_key(spec)}"


def spine_page_filenames(stem: str, page_count: int) -> List[str]:
    """Return M4A multi-page PNG filenames: stem.png, stem2.png, stem3.png, ..."""
    if page_count <= 0:
        return []
    names = [f"{stem}.png"]
    for idx in range(2, page_count + 1):
        names.append(f"{stem}{idx}.png")
    return names


def is_alpha_texture_stem(stem: str) -> bool:
    return bool(_ALPHA_SUFFIX_RE.search(stem))


def strip_alpha_suffix(stem: str) -> str:
    return _ALPHA_SUFFIX_RE.sub("", stem)


def merge_rgb_and_alpha(rgb_img: Image.Image, alpha_img: Image.Image) -> Image.Image:
    """Merge an RGB texture and a separate grayscale [alpha] texture into RGBA."""
    rgb = rgb_img.convert("RGB")
    alpha = alpha_img.convert("L")
    if alpha.size != rgb.size:
        alpha = alpha.resize(rgb.size, Image.Resampling.BILINEAR)
    r, g, b = rgb.split()
    return Image.merge("RGBA", (r, g, b, alpha))


def parse_atlas_pages(atlas_text: str) -> List[str]:
    """Extract ordered texture page filenames referenced inside a Spine .atlas file."""
    lines = atlas_text.splitlines()
    pages: List[str] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or not _IMAGE_PAGE_LINE_RE.match(stripped):
            continue
        # Confirm next non-empty line looks like an atlas page header property (size:/format:/filter:)
        nxt = ""
        for j in range(i + 1, min(len(lines), i + 4)):
            if lines[j].strip():
                nxt = lines[j].strip()
                break
        if _ATLAS_HEADER_KEY_RE.match(nxt):
            pages.append(stripped)
    return pages


def rewrite_atlas_pages(atlas_text: str, new_page_filenames: List[str]) -> str:
    """Rewrite page image filenames inside a Spine .atlas so they match target PNG names."""
    if not new_page_filenames:
        return atlas_text

    newline = "\r\n" if "\r\n" in atlas_text else "\n"
    lines = atlas_text.splitlines()
    out_lines: List[str] = []
    page_idx = 0

    for i, line in enumerate(lines):
        stripped = line.strip()
        is_page = False
        if stripped and _IMAGE_PAGE_LINE_RE.match(stripped):
            nxt = ""
            for j in range(i + 1, min(len(lines), i + 4)):
                if lines[j].strip():
                    nxt = lines[j].strip()
                    break
            if _ATLAS_HEADER_KEY_RE.match(nxt):
                is_page = True

        if is_page and page_idx < len(new_page_filenames):
            out_lines.append(new_page_filenames[page_idx])
            page_idx += 1
        else:
            out_lines.append(line)

    result = newline.join(out_lines)
    if atlas_text.endswith(("\n", "\r")):
        result += newline
    return result


def classify_spine_kind_from_name(name: str) -> Optional[SpineKind]:
    """Infer SpineKind from filename or Unity container path."""
    low = name.lower().replace("\\", "/")
    base = Path(low).name

    if (
        base.startswith(("entry_dyn_illust_", "start_dyn_illust_", "entrance_dyn_illust_"))
        or "/entry/" in low
        or "/entrance/" in low
        or "dyn_start" in low
    ):
        return "dyn_entry"
    if base.startswith(("dyn_illust_", "dyn_portrait_")) or "/dynchars/" in low:
        return "dyn_illust"
    if base.startswith("build_") or "/building/" in low or "/build/" in low:
        return "build"
    if base.startswith(("back_", "face_back_")) or "/back/" in low:
        return "battle_back"
    if base.startswith(("front_", "face_front_")) or "/front/" in low:
        return "battle_front"
    return None


@dataclass
class SpineBundleSlot:
    """Holds one Spine asset set (skeleton + atlas + 1..N PNG textures) for a specific slot."""

    kind: SpineKind
    enabled: bool = True
    skel_bytes: Optional[bytes] = None
    skel_ext: str = ".skel"  # ".skel" or ".json"
    skel_source_name: str = ""
    atlas_text: Optional[str] = None
    atlas_source_name: str = ""
    # Ordered list of (source_label, RGBA PIL.Image)
    textures: List[Tuple[str, Image.Image]] = field(default_factory=list)
    # Optional explicit split alpha textures per page index (0-based)
    alpha_textures: Dict[int, Image.Image] = field(default_factory=dict)

    def has_content(self) -> bool:
        return (
            self.skel_bytes is not None
            or self.atlas_text is not None
            or len(self.textures) > 0
        )

    def summary_text(self) -> str:
        parts: List[str] = []
        if self.skel_bytes is not None:
            parts.append(f"骨骼({self.skel_ext})")
        if self.atlas_text is not None:
            parts.append("图集(.atlas)")
        if self.textures:
            w, h = self.textures[0][1].size
            extra = f" 等{len(self.textures)}页" if len(self.textures) > 1 else ""
            parts.append(f"贴图({w}×{h}{extra})")
        if self.alpha_textures:
            parts.append(f"Alpha×{len(self.alpha_textures)}")
        return " + ".join(parts) if parts else "未导入"

    def planned_files(self, spec: ModTargetSpec, subdir: str = "spine") -> List[str]:
        if not self.enabled or not self.has_content():
            return []
        stem = spine_target_stem(spec, self.kind)
        prefix = f"{subdir}/" if subdir else ""
        files: List[str] = []
        if self.skel_bytes is not None:
            files.append(f"{prefix}{stem}{self.skel_ext}")
        if self.atlas_text is not None:
            files.append(f"{prefix}{stem}.atlas")
        page_names = spine_page_filenames(stem, len(self.textures))
        for idx, pname in enumerate(page_names):
            files.append(f"{prefix}{pname}")
            if idx in self.alpha_textures:
                p_stem = pname[:-4]
                files.append(f"{prefix}{p_stem}[alpha].png")
        return files

    def build_outputs(
        self,
        spec: ModTargetSpec,
        subdir: str = "spine",
    ) -> Tuple[Dict[str, bytes], Dict[str, Image.Image]]:
        """Render final binary/text files and PNG images with M4A names and rewritten .atlas."""
        raw_files: Dict[str, bytes] = {}
        img_files: Dict[str, Image.Image] = {}
        if not self.enabled or not self.has_content():
            return raw_files, img_files

        stem = spine_target_stem(spec, self.kind)
        prefix = f"{subdir}/" if subdir else ""
        page_names = spine_page_filenames(stem, len(self.textures))

        if self.skel_bytes is not None:
            raw_files[f"{prefix}{stem}{self.skel_ext}"] = self.skel_bytes

        if self.atlas_text is not None:
            rewritten = (
                rewrite_atlas_pages(self.atlas_text, page_names)
                if page_names
                else self.atlas_text
            )
            raw_files[f"{prefix}{stem}.atlas"] = rewritten.encode("utf-8")

        for idx, pname in enumerate(page_names):
            _, pil_img = self.textures[idx]
            img_files[f"{prefix}{pname}"] = pil_img.convert("RGBA")
            if idx in self.alpha_textures:
                p_stem = pname[:-4]
                img_files[f"{prefix}{p_stem}[alpha].png"] = self.alpha_textures[idx].convert("RGBA")

        return raw_files, img_files


def load_spine_files_into_slots(
    paths: Iterable[str | Path],
    fallback_kind: SpineKind = "battle_front",
    merge_split_alpha: bool = True,
) -> Dict[SpineKind, SpineBundleSlot]:
    """Load and auto-classify dropped Spine files or directories into SpineBundleSlot dict."""
    collected: List[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    collected.append(child)
        elif p.is_file():
            collected.append(p)

    # Group files by inferred SpineKind
    grouped: Dict[SpineKind, List[Path]] = {}
    for fp in collected:
        ext = fp.suffix.lower()
        # Handle Unity-exported double extensions like foo.skel.bytes or foo.atlas.txt
        lower_name = fp.name.lower()
        is_skel = ext == ".skel" or lower_name.endswith(".skel.bytes") or ext == ".json"
        is_atlas = ext == ".atlas" or lower_name.endswith(".atlas.txt")
        is_img = ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        if not (is_skel or is_atlas or is_img):
            continue
        kind = classify_spine_kind_from_name(str(fp)) or fallback_kind
        grouped.setdefault(kind, []).append(fp)

    slots: Dict[SpineKind, SpineBundleSlot] = {}
    for kind, files in grouped.items():
        slot = SpineBundleSlot(kind=kind, enabled=True)
        main_imgs: Dict[str, Tuple[str, Image.Image]] = {}
        alpha_imgs: Dict[str, Image.Image] = {}

        for fp in sorted(files, key=lambda x: x.name.lower()):
            lower_name = fp.name.lower()
            ext = fp.suffix.lower()
            if ext == ".skel" or lower_name.endswith(".skel.bytes"):
                slot.skel_bytes = fp.read_bytes()
                slot.skel_ext = ".skel"
                slot.skel_source_name = fp.name
            elif ext == ".json" and slot.skel_bytes is None:
                # Only treat JSON as Spine skeleton if it contains "skeleton" or "bones"
                try:
                    raw_bytes = fp.read_bytes()
                    head = raw_bytes[:512].decode("utf-8", errors="ignore")
                    if '"skeleton"' in head or '"bones"' in head:
                        slot.skel_bytes = raw_bytes
                        slot.skel_ext = ".json"
                        slot.skel_source_name = fp.name
                except Exception:
                    pass
            elif ext == ".atlas" or lower_name.endswith(".atlas.txt"):
                slot.atlas_text = fp.read_text(encoding="utf-8", errors="replace")
                slot.atlas_source_name = fp.name
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                img = load_rgba_image(fp)
                stem = fp.stem
                if is_alpha_texture_stem(stem):
                    base_stem = strip_alpha_suffix(stem).lower()
                    alpha_imgs[base_stem] = img
                else:
                    main_imgs[stem.lower()] = (fp.name, img)

        # Order main textures to match .atlas page order when possible
        ordered_keys = list(main_imgs.keys())
        if slot.atlas_text:
            atlas_pages = [Path(pg).stem.lower() for pg in parse_atlas_pages(slot.atlas_text)]
            matched = [k for k in atlas_pages if k in main_imgs]
            remaining = [k for k in ordered_keys if k not in matched]
            ordered_keys = matched + remaining

        for idx, key in enumerate(ordered_keys):
            label, img = main_imgs[key]
            if key in alpha_imgs:
                if merge_split_alpha:
                    img = merge_rgb_and_alpha(img, alpha_imgs[key])
                else:
                    slot.alpha_textures[idx] = alpha_imgs[key]
            slot.textures.append((label, img))

        if slot.has_content():
            slots[kind] = slot

    return slots
