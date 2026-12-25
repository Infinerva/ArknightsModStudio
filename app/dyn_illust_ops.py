"""Dynamic Illustration Studio backend (Spine 3.8 Live2D-style Arknights dynamic art).

Capabilities:
  1. Full extraction from local `arts/dynchars/*.ab` (or arbitrary `.ab`):
     - Main dynamic illustration (`dyn_illust_*`) with multi-page textures & split `[alpha]` merged
     - Entrance animation (`entry_dyn_illust_*`) if present
     - Dynamic portrait (`dyn_portrait_*`) if present
     - Particle / environment effect textures (`fx_textures`) inside the bundle
  2. Lossless Atlas Part Unpack & Repack:
     - Crops individual parts upright (auto-unrotating `rotate: true` packed regions)
     - Repacks edited part PNGs back into their exact bounding box & rotation with zero bleed
     - Batch export/reimport via `parts_manifest.json`
  3. External 3-piece import (ZIP / folder / files) + Spine 3.8 version inspection
  4. Non-destructive JSON skeleton visual tweaker (root scale, XY offset, slot hiding)
  5. M4A modern Mod exporter (`spine/` + optional safe in-memory `dyn_fx/` AB copy for particle FX)
"""

from __future__ import annotations

import copy
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from PIL import Image

from app.ab_extractor import (
    _find_ab_in_dirs,
    check_ab_dependencies,
    decompress_lz4ak,
    extract_spine_from_ab,
)
from app.exporter import ExportResult, build_modinfo_ini, sanitize_filename
from app.image_ops import load_rgba_image, save_png
from app.naming import ModTargetSpec
from app.spine_ops import (
    SpineBundleSlot,
    is_alpha_texture_stem,
    merge_rgb_and_alpha,
    parse_atlas_pages,
    rewrite_atlas_pages,
    spine_base_key,
    spine_page_filenames,
    strip_alpha_suffix,
)
from app.spine_renderer import AtlasRegion, parse_atlas_regions

_HEX_AB_RE = re.compile(r"\.[0-9a-fA-F]{6}$")


# ----------------------------------------------------------------------
# Spine 3.8 Version Detection
# ----------------------------------------------------------------------

def _read_skel_varint(data: bytes, pos: int) -> Tuple[int, int]:
    result = 0
    shift = 0
    n = len(data)
    while pos < n and shift < 35:
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return result, pos


def _read_skel_string(data: bytes, pos: int) -> Tuple[str, int]:
    length, pos = _read_skel_varint(data, pos)
    if length == 0:
        return "", pos
    if length == 1:
        return "", pos
    byte_len = length - 1
    if pos + byte_len > len(data):
        return "", len(data)
    raw = data[pos : pos + byte_len]
    return raw.decode("utf-8", errors="ignore"), pos + byte_len


def detect_spine_version(skel_bytes: Optional[bytes], skel_ext: str = ".skel") -> Tuple[str, bool, str]:
    """Detect Spine version from `.json` or binary `.skel`.

    Returns `(version_str, is_arknights_38, human_message)`.
    """
    if not skel_bytes:
        return "", True, "尚未导入骨骼文件"

    ext = (skel_ext or "").lower()
    if ext == ".json" or skel_bytes.lstrip()[:1] == b"{":
        try:
            obj = json.loads(skel_bytes.decode("utf-8", errors="replace"))
            ver = str((obj.get("skeleton") or {}).get("spine") or "").strip()
        except Exception as exc:
            return "", False, f"JSON 骨骼解析失败：{exc}"
    else:
        # Spine 3.8 binary header starts with: hash (string), version (string)
        try:
            _hash, pos = _read_skel_string(skel_bytes, 0)
            ver, _pos = _read_skel_string(skel_bytes, pos)
            ver = ver.strip()
            # Fallback scan in first 128 bytes for `3.8.xx` or `4.x.xx`
            if not re.match(r"^\d+\.\d+", ver):
                m = re.search(rb"([234]\.\d+\.\d+)", skel_bytes[:128])
                ver = m.group(1).decode("ascii") if m else ""
        except Exception:
            ver = ""

    if not ver:
        return "未知", True, "未能读取骨骼版本号（请确认是否为 Spine 3.8 导出）"
    if ver.startswith("3.8"):
        return ver, True, f"Spine {ver}（兼容明日方舟 PC 端）"
    return (
        ver,
        False,
        f"检测到 Spine {ver}！明日方舟仅兼容 Spine 3.8.x，非 3.8 版本进游戏可能白块或无法加载。",
    )


def _encode_skel_varint(value: int) -> bytes:
    out = bytearray()
    v = int(value)
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def patch_spine_version_for_3875(
    skel_bytes: bytes,
    skel_ext: str = ".skel",
    target_version: str = "3.8.75",
) -> Tuple[bytes, str, bool]:
    """Downgrade/normalize a Spine 3.8.xx skeleton header version to `3.8.75` for Spine 3.8.75 import.

    Returns `(patched_bytes, original_version, was_changed)`.
    Only modifies the header version string when the original version is in the `3.8.` series
    (identical binary schema across Spine 3.8.75..3.8.99).
    """
    ext = (skel_ext or "").lower()
    if ext == ".json" or skel_bytes.lstrip()[:1] == b"{":
        data = json.loads(skel_bytes.decode("utf-8", errors="replace"))
        sk = data.get("skeleton")
        if isinstance(sk, dict):
            orig = str(sk.get("spine") or "").strip()
            if orig.startswith("3.8") and orig != target_version:
                sk["spine"] = target_version
                out = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
                return out, orig, True
            return skel_bytes, orig, False
        return skel_bytes, "", False

    # Binary `.skel`: [hash string][version string][rest...]
    _hash_str, ver_start = _read_skel_string(skel_bytes, 0)
    orig_ver, ver_end = _read_skel_string(skel_bytes, ver_start)
    orig_ver_clean = orig_ver.strip()
    if orig_ver_clean.startswith("3.8") and orig_ver_clean != target_version:
        tb = target_version.encode("utf-8")
        encoded = _encode_skel_varint(len(tb) + 1) + tb
        patched = skel_bytes[:ver_start] + encoded + skel_bytes[ver_end:]
        return patched, orig_ver_clean, True
    return skel_bytes, orig_ver_clean, False


# ----------------------------------------------------------------------
# Data Structures
# ----------------------------------------------------------------------

@dataclass
class DynEffectTexture:
    """One non-atlas particle / background / environment Texture2D inside a `dynchars/*.ab`."""

    name: str
    width: int
    height: int
    original_image: Image.Image
    replacement_image: Optional[Image.Image] = None
    hidden_transparent: bool = False
    source_note: str = ""

    @property
    def is_modified(self) -> bool:
        return self.hidden_transparent or self.replacement_image is not None

    def effective_image(self) -> Image.Image:
        if self.hidden_transparent:
            return Image.new("RGBA", (max(4, self.width), max(4, self.height)), (0, 0, 0, 0))
        if self.replacement_image is not None:
            return self.replacement_image.convert("RGBA")
        return self.original_image.convert("RGBA")


@dataclass
class DynIllustProject:
    """Complete dynamic illustration editing state for one operator/skin."""

    source_ab: Optional[Path] = None
    main_slot: Optional[SpineBundleSlot] = None      # dyn_illust_*
    entry_slot: Optional[SpineBundleSlot] = None     # entry_dyn_illust_*
    portrait_slot: Optional[SpineBundleSlot] = None  # dyn_portrait_*
    fx_textures: List[DynEffectTexture] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def has_any_content(self) -> bool:
        return (
            (self.main_slot is not None and self.main_slot.has_content())
            or (self.entry_slot is not None and self.entry_slot.has_content())
            or (self.portrait_slot is not None and self.portrait_slot.has_content())
            or any(fx.is_modified for fx in self.fx_textures)
        )


# ----------------------------------------------------------------------
# Local AB Locator & Full Dynamic Bundle Extractor
# ----------------------------------------------------------------------

def locate_dyn_illust_ab(game_root: str | Path, spec: ModTargetSpec) -> Optional[Path]:
    """Locate `arts/dynchars/<key>.ab` preferring PersistentData hot updates."""
    if not game_root:
        return None
    data_root = Path(game_root) / "Arknights_Data"
    if not data_root.is_dir():
        return None
    dirs = [
        data_root / "PersistentData" / "Bundles" / "arts" / "dynchars",
        data_root / "StreamingAssets" / "AB" / "Windows" / "arts" / "dynchars",
    ]
    if spec.variant == "skin":
        skey = spec.resolved_skin_key
        if not skey:
            return None
        candidates = [skey, skey.replace("#", "_"), skey.replace("@", "_")]
    else:
        cid = spec.char_id.strip()
        if not cid:
            return None
        candidates = [f"{cid}_2", cid]

    for stem in candidates:
        hit = _find_ab_in_dirs(dirs, stem)
        if hit is not None:
            return hit
    return None


def _ensure_lz4ak() -> None:
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak


def extract_dyn_illust_bundle(
    game_root: str | Path,
    spec: Optional[ModTargetSpec] = None,
    *,
    custom_ab_path: Optional[str | Path] = None,
    ab_bytes: Optional[bytes] = None,
    ab_label: str = "",
) -> DynIllustProject:
    """Extract main dynamic Spine, optional entry/portrait Spine, and all particle FX textures."""
    ab_path: Optional[Path] = Path(custom_ab_path) if custom_ab_path else None
    ab_source: Path | bytes
    if ab_bytes is not None:
        ab_source = ab_bytes
    else:
        if ab_path is None:
            if spec is None:
                raise ValueError("请先在左侧选择一位干员与形态，或手动选择 .ab 文件。")
            ab_path = locate_dyn_illust_ab(game_root, spec)
        if ab_path is None or not ab_path.is_file():
            label = spec.display_label if spec else "指定目标"
            raise FileNotFoundError(
                f"未在本机游戏 arts/dynchars 目录中找到「{label}」对应的动态立绘 .ab 文件。\n"
                "提示：并非所有干员/皮肤都有官方动态立绘；您也可以点击「导入外部动态」导入现成的动态立绘三件套或含 .ab 的压缩包。"
            )
        ab_source = ab_path

    project = DynIllustProject(source_ab=ab_path)

    # 1. Extract Spine sets using battle-tested PPtr graph extractor
    raw_slots = extract_spine_from_ab(ab_source, skin_filter="", merge_split_alpha=True)
    if "dyn_illust" in raw_slots:
        project.main_slot = raw_slots["dyn_illust"]
    if "dyn_entry" in raw_slots:
        project.entry_slot = raw_slots["dyn_entry"]

    # Also detect separate dyn_portrait Spine inside the same AB (newer skins like Mon3tr boc#11!)
    _ensure_lz4ak()
    import UnityPy

    env = UnityPy.load(ab_source if isinstance(ab_source, (bytes, bytearray)) else str(ab_source))
    by_pid = {obj.path_id: obj for obj in env.objects}

    # Gather atlas texture names already owned by Spine slots so we don't duplicate them in FX list
    spine_tex_stems: Set[str] = set()
    for sl in raw_slots.values():
        for tname, _im in sl.textures:
            spine_tex_stems.add(Path(tname).stem.lower())
        if sl.atlas_text:
            for pg in parse_atlas_pages(sl.atlas_text):
                spine_tex_stems.add(Path(pg).stem.lower())

    # Check if there's an explicit dyn_portrait SkeletonDataAsset / TextAssets
    portrait_skel: Optional[Tuple[str, bytes]] = None
    portrait_atlas: Optional[Tuple[str, str]] = None
    portrait_tex: Optional[Tuple[str, Image.Image]] = None
    all_textures: Dict[str, Tuple[str, Image.Image]] = {}
    alpha_textures: Dict[str, Image.Image] = {}

    for obj in env.objects:
        if obj.type.name == "TextAsset":
            try:
                ta = obj.read()
                tname = str(getattr(ta, "m_Name", "") or "").strip()
                low = tname.lower()
                if "dyn_portrait_" in low:
                    raw = getattr(ta, "m_Script", b"")
                    b = raw.encode("utf-8", "surrogateescape") if isinstance(raw, str) else bytes(raw)
                    if low.endswith((".skel", ".skel.bytes")):
                        portrait_skel = (tname, b)
                    elif low.endswith((".atlas", ".atlas.txt")):
                        portrait_atlas = (tname, b.decode("utf-8", errors="replace"))
            except Exception:
                continue
        elif obj.type.name == "Texture2D":
            try:
                tex = obj.read()
                tname = str(getattr(tex, "m_Name", "") or "").strip()
                if not tname:
                    continue
                img = tex.image
                if img is None or img.width <= 0 or img.height <= 0:
                    continue
                rgba = img.convert("RGBA")
                if is_alpha_texture_stem(tname):
                    alpha_textures[strip_alpha_suffix(tname).lower()] = rgba
                else:
                    all_textures[tname.lower()] = (tname, rgba)
            except Exception:
                continue

    # Merge any split alpha into all_textures
    for low_k, (tname, rgb_img) in list(all_textures.items()):
        if low_k in alpha_textures:
            all_textures[low_k] = (tname, merge_rgb_and_alpha(rgb_img, alpha_textures[low_k]))

    if portrait_skel or portrait_atlas:
        pslot = SpineBundleSlot(kind="dyn_illust", enabled=False)
        if portrait_skel:
            pslot.skel_source_name, pslot.skel_bytes = portrait_skel
            pslot.skel_ext = ".skel"
        if portrait_atlas:
            pslot.atlas_source_name, pslot.atlas_text = portrait_atlas
            for pg in parse_atlas_pages(pslot.atlas_text):
                pg_low = Path(pg).stem.lower()
                if pg_low in all_textures:
                    pslot.textures.append(all_textures[pg_low])
                    spine_tex_stems.add(pg_low)
        if not pslot.textures:
            for low_k, pair in all_textures.items():
                if "dyn_portrait_" in low_k:
                    pslot.textures.append(pair)
                    spine_tex_stems.add(low_k)
                    break
        if pslot.has_content():
            # Avoid duplicating if raw_slots["dyn_illust"] accidentally picked up portrait instead of illust
            if project.main_slot is None:
                project.main_slot = pslot
            elif project.main_slot.skel_source_name.lower() != pslot.skel_source_name.lower():
                project.portrait_slot = pslot

    # Remaining Texture2D objects are particle / environment effect textures
    for low_k, (tname, img) in sorted(all_textures.items(), key=lambda kv: kv[0]):
        if low_k in spine_tex_stems or low_k.startswith(("dyn_illust_", "dyn_portrait_")):
            continue
        if img.width <= 4 and img.height <= 4:
            continue
        project.fx_textures.append(
            DynEffectTexture(
                name=tname,
                width=img.width,
                height=img.height,
                original_image=img,
            )
        )

    if not project.has_any_content() and not project.fx_textures:
        src_name = ab_label or (ab_path.name if ab_path else "AB 数据")
        raise RuntimeError(f"在 {src_name} 中未解析到可用的动态立绘资源。")

    return project


# ----------------------------------------------------------------------
# Spine 3.8.75 Ready-to-Import Project Exporter
# ----------------------------------------------------------------------

def extract_region_for_spine_images(page_img: Image.Image, region: AtlasRegion) -> Image.Image:
    """Extract an upright region restored to its original untrimmed `(orig_w, orig_h)` Spine canvas.

    Restores whitespace trimmed during atlas packing (`offset_x` from left, `offset_y` from bottom)
    so Spine 3.8 mesh UVs and region centers align pixel-perfectly on Import Data.
    """
    upright = extract_region_upright(page_img, region)
    ow = max(upright.width, int(region.orig_w or upright.width))
    oh = max(upright.height, int(region.orig_h or upright.height))
    if ow == upright.width and oh == upright.height and region.offset_x == 0 and region.offset_y == 0:
        return upright

    canvas = Image.new("RGBA", (ow, oh), (0, 0, 0, 0))
    px = max(0, min(ow - upright.width, int(region.offset_x)))
    py = max(0, min(oh - upright.height, oh - int(region.offset_y) - upright.height))
    canvas.paste(upright, (px, py))
    return canvas


def _safe_region_rel_path(region_name: str) -> Path:
    """Preserve Spine `images/` subdirectory structure (e.g. `A/H_Ahoge_b` -> `A/H_Ahoge_b.png`)."""
    parts = [p for p in region_name.replace("\\", "/").split("/") if p and p not in (".", "..")]
    if not parts:
        return Path("part.png")
    safe_parts = [sanitize_filename(p, fallback="part") for p in parts]
    safe_parts[-1] = f"{safe_parts[-1]}.png"
    return Path(*safe_parts)


def export_spine_3875_workspace(
    slot: SpineBundleSlot,
    out_dir: str | Path,
    *,
    stem: str = "dyn_illust",
    target_version: str = "3.8.75",
) -> Tuple[Path, int, str, bool]:
    """Export a Spine 3.8.75 ready-to-import project folder:

      <out_dir>/
        <stem>.skel (or .json)     <- header version normalized to 3.8.75
        images/<region_path>.png   <- all parts upright, untrimmed (orig_w x orig_h), subdirs preserved!
        reference_atlas/<stem>.atlas + .png
        Spine_3.8.75_导入说明.txt

    Returns `(skel_file_path, image_count, original_version, version_patched)`.
    """
    if slot is None or not slot.skel_bytes or not slot.atlas_text or not slot.textures:
        raise ValueError("当前槽位缺少完整的骨骼、图集或贴图，无法生成 Spine 工程包。")

    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    images_dir = dest / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    ref_dir = dest / "reference_atlas"
    ref_dir.mkdir(parents=True, exist_ok=True)

    safe_stem = sanitize_filename(stem, fallback="dyn_illust")

    # 1. Write Spine 3.8.75 compatible skeleton file
    patched_bytes, orig_ver, was_patched = patch_spine_version_for_3875(
        slot.skel_bytes, slot.skel_ext, target_version=target_version
    )
    skel_out = dest / f"{safe_stem}{slot.skel_ext}"
    skel_out.write_bytes(patched_bytes)

    # 2. Extract every atlas region into images/ preserving exact subdirs & untrimmed canvas
    _pages, regions = parse_atlas_regions(slot.atlas_text)
    page_imgs = [im for _lbl, im in slot.textures]
    img_count = 0
    for rname, reg in regions.items():
        if not (0 <= reg.page_index < len(page_imgs)):
            continue
        restored = extract_region_for_spine_images(page_imgs[reg.page_index], reg)
        rel_p = _safe_region_rel_path(rname)
        target_fp = images_dir / rel_p
        target_fp.parent.mkdir(parents=True, exist_ok=True)
        restored.save(target_fp, format="PNG")
        img_count += 1

    # 3. Save reference original atlas + pages
    page_names = spine_page_filenames(safe_stem, len(page_imgs))
    (ref_dir / f"{safe_stem}.atlas").write_text(
        rewrite_atlas_pages(slot.atlas_text, page_names), encoding="utf-8"
    )
    for idx, pname in enumerate(page_names):
        page_imgs[idx].convert("RGBA").save(ref_dir / pname, format="PNG")

    # 4. Write clear Chinese step-by-step guide
    ver_note = (
        f"已自动将骨骼版本从 {orig_ver} 兼容调整为 {target_version}，可直接导入 Spine {target_version}。"
        if was_patched
        else f"当前骨骼版本为 {orig_ver or target_version}，可直接导入 Spine {target_version}。"
    )
    guide = (
        f"=== Spine {target_version} 导入与回传工坊说明 ===\n\n"
        f"1. {ver_note}\n"
        f"2. 打开 Spine {target_version} 专业版 -> 左上角点击「Spine」图标 -> 「导入数据 (Import Data)」。\n"
        f"3. 选择本目录下的骨骼文件：{skel_out.name}，勾选「新建工程」并点导入。\n"
        f"4. 如果画面暂时显示红色缺失图，请在右侧层级树最底部的「图片 (Images)」节点里，\n"
        f"   点击路径浏览，选择本目录下的 images 文件夹（共 {img_count} 张已摆正并还原尺寸的零件图）。\n"
        f"5. 自由修改动作、换身子、增删部件后，在 Spine 中点击「导出」：\n"
        f"   - 格式选 JSON 或 二进制 (.skel)，勾选「打包图集 (Texture Atlas)」；\n"
        f"   - 将导出的 .skel/.json + .atlas + .png 拖回「方舟模组工坊 -> 动态立绘工坊 -> 导入外部动态」\n"
        f"     即可一键自动命名并打包进游戏！\n"
    )
    (dest / f"Spine_{target_version}_导入说明.txt").write_text(guide, encoding="utf-8")
    return skel_out, img_count, orig_ver, was_patched


# ----------------------------------------------------------------------
# Lossless Atlas Part Unpack & Repack
# ----------------------------------------------------------------------

def extract_region_upright(page_img: Image.Image, region: AtlasRegion) -> Image.Image:
    """Crop one Spine atlas region and rotate it upright for easy external editing."""
    return region.crop_from_page(page_img)


def repack_region_into_page(
    page_img: Image.Image,
    region: AtlasRegion,
    edited_upright_img: Image.Image,
) -> Image.Image:
    """Paste an edited upright part PNG back into its exact atlas slot & rotation with zero bleed."""
    canvas = page_img.convert("RGBA").copy()
    part = edited_upright_img.convert("RGBA")

    # Ensure logical upright dimensions match atlas region before re-rotating
    target_w = max(1, int(region.width))
    target_h = max(1, int(region.height))
    if part.size != (target_w, target_h):
        part = part.resize((target_w, target_h), Image.Resampling.LANCZOS)

    # Reverse crop_from_page rotation
    if region.rotate == 90:
        # Upright -> 90 deg CCW packed
        packed = part.transpose(Image.Transpose.ROTATE_90)
    elif region.rotate == 180:
        packed = part.transpose(Image.Transpose.ROTATE_180)
    elif region.rotate == 270:
        packed = part.transpose(Image.Transpose.ROTATE_270)
    else:
        packed = part

    px, py, pw, ph = region.packed_rect
    if packed.size != (pw, ph):
        packed = packed.resize((pw, ph), Image.Resampling.LANCZOS)

    # Clear exact slot rect first (no ghost pixels from original part!), then paste strictly inside rect
    clear_box = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    canvas.paste(clear_box, (px, py))
    canvas.paste(packed, (px, py))
    return canvas


def export_all_regions_to_dir(
    atlas_text: str,
    page_images: Sequence[Image.Image],
    out_dir: str | Path,
) -> List[Path]:
    """Export every atlas region as an upright transparent PNG + `parts_manifest.json`."""
    _pages, regions = parse_atlas_regions(atlas_text)
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)

    manifest: Dict[str, str] = {}
    saved: List[Path] = []
    used_names: Set[str] = set()

    for idx, (rname, reg) in enumerate(regions.items(), start=1):
        if not (0 <= reg.page_index < len(page_images)):
            continue
        safe_stem = sanitize_filename(rname.replace("/", "_"), fallback=f"part_{idx:03d}")
        fname = f"{safe_stem}.png"
        n = 1
        while fname.lower() in used_names:
            fname = f"{safe_stem}_{n}.png"
            n += 1
        used_names.add(fname.lower())

        upright = extract_region_upright(page_images[reg.page_index], reg)
        fp = dest / fname
        upright.save(fp, format="PNG")
        manifest[fname] = rname
        saved.append(fp)

    (dest / "parts_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return saved


def repack_regions_from_dir(
    atlas_text: str,
    page_images: Sequence[Image.Image],
    in_dir: str | Path,
) -> Tuple[List[Image.Image], int]:
    """Batch-repack PNGs from a folder back into the atlas pages using `parts_manifest.json` or stem match."""
    _pages, regions = parse_atlas_regions(atlas_text)
    src_dir = Path(in_dir)
    updated_pages = [im.convert("RGBA").copy() for im in page_images]

    manifest_path = src_dir / "parts_manifest.json"
    fname_to_region: Dict[str, str] = {}
    if manifest_path.is_file():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                fname_to_region = {str(k).lower(): str(v) for k, v in raw.items()}
        except Exception:
            pass

    regions_by_low = {k.lower(): k for k in regions.keys()}
    regions_by_safe = {sanitize_filename(k.replace("/", "_")).lower(): k for k in regions.keys()}

    repacked_count = 0
    for fp in sorted(src_dir.iterdir(), key=lambda p: p.name.lower()):
        if not fp.is_file() or fp.suffix.lower() not in {".png", ".webp", ".jpg", ".jpeg"}:
            continue
        rname = fname_to_region.get(fp.name.lower())
        if not rname:
            rname = regions_by_low.get(fp.stem.lower()) or regions_by_safe.get(fp.stem.lower())
        if not rname or rname not in regions:
            continue
        reg = regions[rname]
        if not (0 <= reg.page_index < len(updated_pages)):
            continue
        edited = load_rgba_image(fp)
        updated_pages[reg.page_index] = repack_region_into_page(updated_pages[reg.page_index], reg, edited)
        repacked_count += 1

    return updated_pages, repacked_count


# ----------------------------------------------------------------------
# External Dynamic Illust Importer (ZIP / Folder / Loose Files)
# ----------------------------------------------------------------------

def import_dyn_illust_from_paths(paths: Iterable[str | Path]) -> DynIllustProject:
    """Import external `.skel`/`.json` + `.atlas` + `.png`, `.ab`, or `.zip` (including Android `.ab` zips)."""
    project = DynIllustProject()
    files_by_bucket: Dict[str, List[Tuple[str, bytes]]] = {
        "main": [],
        "entry": [],
        "portrait": [],
    }
    ab_candidates: List[Tuple[int, str, Optional[Path], Optional[bytes]]] = []

    def _classify_bucket(name_or_path: str) -> str:
        low = name_or_path.lower().replace("\\", "/")
        base = Path(low).name
        if base.startswith(("entry_", "start_", "entrance_")) or "/entry/" in low:
            return "entry"
        if "dyn_portrait_" in base or "/dynportraits/" in low:
            return "portrait"
        return "main"

    def _ingest_entry(rel_name: str, data: bytes) -> None:
        low = rel_name.lower()
        ext = Path(low).suffix
        if ext == ".ab":
            # Prefer dynchars/ bundles and larger files when a ZIP contains multiple ABs
            prio = 2 if ("dynchars" in low or "dyn_illust" in low) else 1
            ab_candidates.append((prio * 10_000_000 + len(data), rel_name, None, data))
            return
        if not (
            ext in {".skel", ".json", ".atlas", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}
            or low.endswith((".skel.bytes", ".atlas.txt"))
        ):
            return
        bucket = _classify_bucket(rel_name)
        files_by_bucket[bucket].append((Path(rel_name).name, data))

    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix.lower() == ".ab":
            low = str(p).lower()
            prio = 2 if ("dynchars" in low or "dyn_illust" in low) else 1
            ab_candidates.append((prio * 10_000_000 + p.stat().st_size, p.name, p, None))
        elif p.is_file() and p.suffix.lower() == ".zip":
            with zipfile.ZipFile(p, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    _ingest_entry(info.filename, zf.read(info))
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    if child.suffix.lower() == ".ab":
                        low = str(child).lower()
                        prio = 2 if ("dynchars" in low or "dyn_illust" in low) else 1
                        ab_candidates.append((prio * 10_000_000 + child.stat().st_size, child.name, child, None))
                    else:
                        _ingest_entry(str(child.relative_to(p)), child.read_bytes())
        elif p.is_file():
            _ingest_entry(p.name, p.read_bytes())

    # If loose .skel/.json/.atlas files are missing but an Android/PC `.ab` was found inside ZIP/folder, extract it!
    has_loose_spine = any(
        Path(fn).suffix.lower() in {".skel", ".json", ".atlas"} or fn.lower().endswith((".skel.bytes", ".atlas.txt"))
        for bucket in files_by_bucket.values()
        for fn, _d in bucket
    )
    if not has_loose_spine and ab_candidates:
        ab_candidates.sort(key=lambda t: t[0], reverse=True)
        _score, ab_name, ab_path_opt, ab_data_opt = ab_candidates[0]
        return extract_dyn_illust_bundle(
            "",
            None,
            custom_ab_path=ab_path_opt,
            ab_bytes=ab_data_opt,
            ab_label=ab_name,
        )

    def _build_slot(bucket_key: str, kind_name: str) -> Optional[SpineBundleSlot]:
        entries = files_by_bucket[bucket_key]
        if not entries:
            return None
        slot = SpineBundleSlot(kind=kind_name, enabled=True)  # type: ignore[arg-type]
        main_imgs: Dict[str, Tuple[str, Image.Image]] = {}
        alpha_imgs: Dict[str, Image.Image] = {}

        for fname, data in sorted(entries, key=lambda x: x[0].lower()):
            low = fname.lower()
            ext = Path(low).suffix
            if ext == ".skel" or low.endswith(".skel.bytes"):
                slot.skel_bytes = data
                slot.skel_ext = ".skel"
                slot.skel_source_name = fname
            elif ext == ".json" and slot.skel_bytes is None:
                head = data[:512].decode("utf-8", errors="ignore")
                if '"skeleton"' in head or '"bones"' in head:
                    slot.skel_bytes = data
                    slot.skel_ext = ".json"
                    slot.skel_source_name = fname
            elif ext == ".atlas" or low.endswith(".atlas.txt"):
                slot.atlas_text = data.decode("utf-8", errors="replace")
                slot.atlas_source_name = fname
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                img = Image.open(io.BytesIO(data)).convert("RGBA")
                stem = Path(fname).stem
                if is_alpha_texture_stem(stem):
                    alpha_imgs[strip_alpha_suffix(stem).lower()] = img
                else:
                    main_imgs[stem.lower()] = (fname, img)

        ordered_keys = list(main_imgs.keys())
        if slot.atlas_text:
            atlas_pages = [Path(pg).stem.lower() for pg in parse_atlas_pages(slot.atlas_text)]
            matched = [k for k in atlas_pages if k in main_imgs]
            remaining = [k for k in ordered_keys if k not in matched]
            ordered_keys = matched + remaining

        for key in ordered_keys:
            label, img = main_imgs[key]
            if key in alpha_imgs:
                img = merge_rgb_and_alpha(img, alpha_imgs[key])
            slot.textures.append((label, img))

        return slot if slot.has_content() else None

    project.main_slot = _build_slot("main", "dyn_illust")
    project.entry_slot = _build_slot("entry", "dyn_entry")
    project.portrait_slot = _build_slot("portrait", "dyn_illust")
    return project


# ----------------------------------------------------------------------
# JSON Skeleton Visual Tweaker (Scale / XY Offset / Hide Slots)
# ----------------------------------------------------------------------

@dataclass
class JsonSkeletonSummary:
    version: str
    root_scale: float
    root_x: float
    root_y: float
    animations: List[str]
    slots: List[Tuple[str, str]]  # (slot_name, attachment_name)


def inspect_json_skeleton(skel_bytes: Optional[bytes]) -> Optional[JsonSkeletonSummary]:
    """Read root transform, animation names, and slots from a Spine `.json` skeleton."""
    if not skel_bytes or skel_bytes.lstrip()[:1] != b"{":
        return None
    try:
        data = json.loads(skel_bytes.decode("utf-8", errors="replace"))
    except Exception:
        return None
    bones = data.get("bones") or []
    root = bones[0] if bones and isinstance(bones[0], dict) else {}
    ver = str((data.get("skeleton") or {}).get("spine") or "")
    scale = float(root.get("scaleX", 1.0))
    rx = float(root.get("x", 0.0))
    ry = float(root.get("y", 0.0))
    anims = sorted((data.get("animations") or {}).keys())
    slots: List[Tuple[str, str]] = []
    for sl in data.get("slots") or []:
        if isinstance(sl, dict) and sl.get("name"):
            slots.append((str(sl["name"]), str(sl.get("attachment") or "")))
    return JsonSkeletonSummary(ver, scale, rx, ry, anims, slots)


def apply_json_skeleton_tweaks(
    skel_bytes: bytes,
    *,
    scale_mul: float = 1.0,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
    hidden_slots: Optional[Set[str]] = None,
) -> bytes:
    """Return a modified copy of a Spine `.json` skeleton with root scale/offset & hidden slots."""
    data = json.loads(skel_bytes.decode("utf-8", errors="replace"))
    bones = data.get("bones") or []
    if bones and isinstance(bones[0], dict):
        root = bones[0]
        base_sx = float(root.get("scaleX", 1.0))
        base_sy = float(root.get("scaleY", 1.0))
        base_x = float(root.get("x", 0.0))
        base_y = float(root.get("y", 0.0))
        if abs(scale_mul - 1.0) > 1e-4:
            root["scaleX"] = round(base_sx * scale_mul, 4)
            root["scaleY"] = round(base_sy * scale_mul, 4)
        if abs(offset_x) > 1e-4:
            root["x"] = round(base_x + offset_x, 2)
        if abs(offset_y) > 1e-4:
            root["y"] = round(base_y + offset_y, 2)

    hidden = set(hidden_slots or ())
    if hidden:
        for sl in data.get("slots") or []:
            if isinstance(sl, dict) and str(sl.get("name") or "") in hidden:
                sl.pop("attachment", None)
        # Also remove attachment timelines in all animations so hidden slots stay hidden!
        for anim in (data.get("animations") or {}).values():
            if not isinstance(anim, dict):
                continue
            slot_anims = anim.get("slots")
            if isinstance(slot_anims, dict):
                for sname in hidden:
                    if sname in slot_anims and isinstance(slot_anims[sname], dict):
                        slot_anims[sname].pop("attachment", None)

    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def reorder_json_skeleton_slots_by_regions(
    skel_bytes: bytes,
    top_to_bottom_regions: Sequence[str],
) -> bytes:
    """Reorder `slots` inside a Spine `.json` skeleton to match a top-to-bottom region draw order.

    In Spine JSON, `slots[0]` draws at the bottom and `slots[-1]` draws on top.
    """
    data = json.loads(skel_bytes.decode("utf-8", errors="replace"))
    slots = data.get("slots")
    if not isinstance(slots, list) or not slots:
        return skel_bytes

    # Build bottom-to-top rank map from top_to_bottom_regions
    bottom_to_top = list(reversed(top_to_bottom_regions))
    rank_by_region = {rname: idx for idx, rname in enumerate(bottom_to_top)}

    # Also build slot_name -> candidate region names from skins default attachments
    slot_skin_regions: Dict[str, List[str]] = {}
    skins = data.get("skins")
    if isinstance(skins, list):
        for sk in skins:
            if isinstance(sk, dict) and isinstance(sk.get("attachments"), dict):
                for sname, att_map in sk["attachments"].items():
                    if isinstance(att_map, dict):
                        for aname, ainfo in att_map.items():
                            path = str(ainfo.get("path") or ainfo.get("name") or aname) if isinstance(ainfo, dict) else str(aname)
                            slot_skin_regions.setdefault(str(sname), []).append(path)
    elif isinstance(skins, dict):
        for sk_map in skins.values():
            if isinstance(sk_map, dict):
                for sname, att_map in sk_map.items():
                    if isinstance(att_map, dict):
                        for aname, ainfo in att_map.items():
                            path = str(ainfo.get("path") or ainfo.get("name") or aname) if isinstance(ainfo, dict) else str(aname)
                            slot_skin_regions.setdefault(str(sname), []).append(path)

    # Assign each slot a target rank; slots not in top_to_bottom_regions keep their relative position
    assigned: List[Tuple[int, int, dict]] = []
    unmatched_indices: Set[int] = set()
    matched_slots: List[Tuple[int, int, dict]] = []

    for orig_idx, sl in enumerate(slots):
        if not isinstance(sl, dict):
            unmatched_indices.add(orig_idx)
            continue
        sname = str(sl.get("name") or "")
        att = str(sl.get("attachment") or "")
        candidates = [att, sname] + slot_skin_regions.get(sname, [])
        best_rank: Optional[int] = None
        for cand in candidates:
            if cand and cand in rank_by_region:
                best_rank = rank_by_region[cand]
                break
        if best_rank is not None:
            matched_slots.append((best_rank, orig_idx, sl))
        else:
            unmatched_indices.add(orig_idx)

    if not matched_slots:
        return skel_bytes

    matched_slots.sort(key=lambda t: (t[0], t[1]))
    matched_iter = iter(sl for _r, _i, sl in matched_slots)
    new_slots = []
    for orig_idx, sl in enumerate(slots):
        if orig_idx in unmatched_indices:
            new_slots.append(sl)
        else:
            new_slots.append(next(matched_iter))

    data["slots"] = new_slots
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ----------------------------------------------------------------------
# Safe In-Memory Particle FX AB Patcher & Full Dynamic Illust Exporter
# ----------------------------------------------------------------------

def _build_patched_fx_ab(source_ab: Path, modified_fx: Sequence[DynEffectTexture]) -> Tuple[str, bytes]:
    """Patch modified particle/effect Texture2Ds inside an in-memory copy of `arts/dynchars/<ab>`."""
    _ensure_lz4ak()
    import UnityPy

    target_map = {fx.name.lower(): fx.effective_image() for fx in modified_fx}
    env = UnityPy.load(str(source_ab))
    patched = 0
    for obj in env.objects:
        if obj.type.name != "Texture2D":
            continue
        try:
            peek = str(obj.peek_name() or "").strip().lower()
        except Exception:
            peek = ""
        if peek and peek not in target_map:
            continue
        tex = obj.read()
        tname = str(getattr(tex, "m_Name", "") or "").strip().lower()
        if tname not in target_map:
            continue
        new_im = target_map[tname]
        ow = int(getattr(tex, "m_Width", 0) or new_im.width)
        oh = int(getattr(tex, "m_Height", 0) or new_im.height)
        if new_im.size != (ow, oh):
            new_im = new_im.resize((ow, oh), Image.Resampling.LANCZOS)
        tex.image = new_im
        tex.save()
        patched += 1

    if patched <= 0:
        raise RuntimeError("未能匹配到对应的粒子特效贴图，请确认源 .ab 文件有效。")

    clean_stem = _HEX_AB_RE.sub("", source_ab.stem)
    return f"{clean_stem}.ab", env.file.save(packer="lz4")


def export_dyn_illust_mod(
    *,
    project: DynIllustProject,
    spec: ModTargetSpec,
    mod_name: str,
    output_dir: str | Path,
    only_textures: bool = False,
    export_zip: bool = True,
    export_folder: bool = False,
) -> ExportResult:
    """Export a complete M4A modern Dynamic Illustration Mod (ZIP and/or folder)."""
    if not project.has_any_content():
        raise ValueError("当前动态立绘工坊没有可导出的内容，请先提取、导入或生成动态立绘。")
    if not export_zip and not export_folder:
        raise ValueError("请至少勾选一种导出格式（ZIP、文件夹或直装模组库）。")

    raw_files: Dict[str, bytes] = {}
    img_files: Dict[str, Image.Image] = {}
    base_key = spine_base_key(spec)

    def _pack_slot(slot: Optional[SpineBundleSlot], prefix_name: str) -> None:
        if slot is None or not slot.enabled or not slot.has_content():
            return
        stem = f"{prefix_name}{base_key}"
        page_names = spine_page_filenames(stem, len(slot.textures))
        if not only_textures:
            if slot.skel_bytes is not None:
                raw_files[f"spine/{stem}{slot.skel_ext}"] = slot.skel_bytes
            if slot.atlas_text is not None:
                rewritten = (
                    rewrite_atlas_pages(slot.atlas_text, page_names)
                    if page_names
                    else slot.atlas_text
                )
                raw_files[f"spine/{stem}.atlas"] = rewritten.encode("utf-8")
        for idx, pname in enumerate(page_names):
            _, pil_img = slot.textures[idx]
            img_files[f"spine/{pname}"] = pil_img.convert("RGBA")

    _pack_slot(project.main_slot, "dyn_illust_")
    _pack_slot(project.entry_slot, "entry_dyn_illust_")
    _pack_slot(project.portrait_slot, "dyn_portrait_")

    # Optional particle / environment FX AB patch (isolated subfolder with M4A assetbundle mod.ini)
    modified_fx = [fx for fx in project.fx_textures if fx.is_modified]
    if modified_fx and project.source_ab is not None and project.source_ab.is_file():
        ab_name, ab_bytes = _build_patched_fx_ab(project.source_ab, modified_fx)
        raw_files["dyn_fx/mod.ini"] = (
            "[mod]\n"
            "type = assetbundle\n"
            "key_root = Arknights_Data/StreamingAssets/AB/Windows/arts/dynchars\n"
            "bundle_root = bundles\n"
            "auto_map_by_stem = true\n"
        ).encode("utf-8")
        raw_files[f"dyn_fx/bundles/{ab_name}"] = ab_bytes

    if not raw_files and not img_files:
        raise ValueError("当前没有勾选任何可导出的槽位或贴图。")

    safe_name = sanitize_filename(mod_name, fallback=f"{spec.char_name}_动态立绘")
    modinfo_text = build_modinfo_ini([spec.char_id])
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    file_list = ["modinfo.ini"] + sorted(set(raw_files.keys()) | set(img_files.keys()))
    result = ExportResult(mod_name=safe_name, file_list=file_list)

    if export_folder:
        folder = out_root / safe_name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "modinfo.ini").write_text(modinfo_text, encoding="utf-8")
        for rel, data in raw_files.items():
            dest = folder / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        for rel, im in img_files.items():
            save_png(im, folder / rel)
        result.folder_path = folder

    if export_zip:
        zip_path = out_root / f"{safe_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("modinfo.ini", modinfo_text.encode("utf-8"))
            for rel, data in raw_files.items():
                zf.writestr(rel, data)
            for rel, im in img_files.items():
                buf = io.BytesIO()
                im.convert("RGBA").save(buf, format="PNG", optimize=True)
                zf.writestr(rel, buf.getvalue())
        result.zip_path = zip_path

    return result
