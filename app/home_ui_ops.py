"""Home UI Studio backend: Home Backgrounds, Home Themes (Buttons), and NameCard Skins.

Scans local Arknights .ab bundles lazily (0 disk cache), extracts sprites on demand,
supports 1-click wide-image auto-split for Home Backgrounds (910x1024 left + right),
and exports standard M4A modern PNG Mods.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

from PIL import Image

from app.ab_extractor import check_ab_dependencies, decompress_lz4ak
from app.config import resolve_data_file
from app.exporter import ExportResult, sanitize_filename
from app.image_ops import save_png

HomeUiCategory = Literal["background", "theme", "namecard"]

_HEX_AB_RE = re.compile(r"\.[0-9a-fA-F]{6}$")

# Friendly Chinese labels for common Home Theme UI button sprites
HOME_THEME_SPRITE_LABELS: Dict[str, str] = {
    "btn_battle": "作战大按钮",
    "btn_squad": "编队按钮",
    "btn_char_repo": "干员按钮",
    "btn_shop": "采购中心按钮",
    "btn_recruit_normal": "公开招募按钮",
    "btn_recruit_gacha": "干员寻访按钮",
    "btn_mission": "任务按钮",
    "btn_building": "基建按钮",
    "btn_inventory": "仓库按钮",
    "btn_friend": "好友按钮",
    "btn_archive": "档案按钮",
    "btn_terminal": "终端按钮",
    "btn_activity": "活动入口按钮",
    "btn_mail": "邮件按钮",
    "btn_notice": "公告按钮",
    "btn_setting": "设置按钮",
    "btn_calendar": "签到按钮",
}

# Exact NameCard sprite -> M4A slot suffix & friendly label
NAMECARD_SLOT_MAP: Dict[str, Tuple[str, str]] = {
    "bg": ("largebg", "大图背景 (1280×720)"),
    "largebg": ("largebg", "大图背景 (1280×720)"),
    "name_card_short": ("shortbg", "短卡片 (640×224)"),
    "shortbg": ("shortbg", "短卡片 (640×224)"),
    "name_card_long": ("longbg", "长卡片 (1000×172)"),
    "longbg": ("longbg", "长卡片 (1000×172)"),
    "sdk": ("sharebg", "分享竖卡 (248×720)"),
    "sharebg": ("sharebg", "分享竖卡 (248×720)"),
}


@dataclass
class HomeUiItemMeta:
    """One Home Background, Home Theme, or NameCard Skin entry."""

    category: HomeUiCategory
    item_id: str  # e.g. bg_anniversary_1, tm_arcade_1, nc_rhodes_default
    name: str
    desc: str = ""
    extra_type: str = ""
    ab_path: Optional[Path] = None

    @property
    def display_title(self) -> str:
        status = "" if self.ab_path else " [未安装AB]"
        return f"{self.name}  ({self.item_id}){status}"


@dataclass
class HomeUiSpriteSlot:
    """One extractable / replaceable PNG slot inside a Home UI bundle."""

    slot_key: str  # e.g. "left", "right", "player", "btn_battle", "largebg"
    label: str  # Friendly Chinese display label
    m4a_filename: str  # Exact M4A loose PNG filename (e.g. bg_anniversary_1_left.png)
    sprite_name: str  # Original Unity Sprite / Texture name
    width: int = 0
    height: int = 0
    original_image: Optional[Image.Image] = None
    replacement_image: Optional[Image.Image] = None
    replacement_source: str = ""

    @property
    def active_image(self) -> Optional[Image.Image]:
        return self.replacement_image if self.replacement_image is not None else self.original_image

    @property
    def is_replaced(self) -> bool:
        return self.replacement_image is not None


def _strip_uc_and_hash(filename: str) -> str:
    """Strip .ab, optional .6hex hot-update hash, and optional [uc] prefix."""
    stem = Path(filename).stem
    stem = _HEX_AB_RE.sub("", stem)
    if stem.lower().startswith("[uc]"):
        stem = stem[4:]
    return stem


def load_home_meta_table() -> Dict[str, Dict[str, dict]]:
    """Load data/home_meta_table.json with backgrounds, themes, namecards metadata."""
    path = resolve_data_file("home_meta_table.json")
    if not path.is_file():
        return {"backgrounds": {}, "themes": {}, "namecards": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {
            "backgrounds": raw.get("backgrounds") or {},
            "themes": raw.get("themes") or {},
            "namecards": raw.get("namecards") or {},
        }
    except Exception:
        return {"backgrounds": {}, "themes": {}, "namecards": {}}


def _scan_dir_for_abs(game_root: str | Path, rel_subdirs: List[str]) -> Dict[str, Path]:
    """Scan PersistentData (priority) and StreamingAssets for .ab files keyed by lowercase logical ID."""
    found: Dict[str, Path] = {}
    if not game_root:
        return found
    data_root = Path(game_root) / "Arknights_Data"
    if not data_root.is_dir():
        return found

    bases = [
        data_root / "PersistentData" / "Bundles",
        data_root / "StreamingAssets" / "AB" / "Windows",
    ]
    for base in bases:
        for rel in rel_subdirs:
            target = base / Path(rel)
            if not target.is_dir():
                continue
            try:
                children = sorted(target.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                if not child.is_file() or child.suffix.lower() != ".ab":
                    continue
                logical = _strip_uc_and_hash(child.name)
                key = logical.lower()
                if key not in found:
                    found[key] = child
    return found


def list_home_ui_items(
    game_root: str | Path,
    category: HomeUiCategory,
) -> List[HomeUiItemMeta]:
    """Return merged metadata + local AB paths for the requested Home UI category (zero disk write)."""
    meta = load_home_meta_table()
    if category == "background":
        table = meta["backgrounds"]
        ab_map = _scan_dir_for_abs(game_root, ["arts/ui/homebackground/wrapper"])
        prefix_filter = "bg_"
    elif category == "theme":
        table = meta["themes"]
        ab_map = _scan_dir_for_abs(game_root, ["arts/ui/hometheme"])
        prefix_filter = "tm_"
    else:
        table = meta["namecards"]
        ab_map = _scan_dir_for_abs(game_root, ["arts/ui/namecardskin"])
        prefix_filter = "nc_"

    items: List[HomeUiItemMeta] = []
    seen_low: set[str] = set()

    for item_id, info in table.items():
        low = item_id.lower()
        seen_low.add(low)
        ab_p = ab_map.get(low)
        items.append(
            HomeUiItemMeta(
                category=category,
                item_id=item_id,
                name=str(info.get("name") or item_id),
                desc=str(info.get("desc") or ""),
                extra_type=str(info.get("type") or ""),
                ab_path=ab_p,
            )
        )

    # Also include any brand-new local ABs not yet in the offline JSON table
    for low, ab_p in sorted(ab_map.items()):
        if low in seen_low:
            continue
        if not low.startswith(prefix_filter):
            continue
        logical = _strip_uc_and_hash(ab_p.name)
        items.append(
            HomeUiItemMeta(
                category=category,
                item_id=logical,
                name=logical,
                desc="（本机游戏新增资源）",
                ab_path=ab_p,
            )
        )

    # Sort items that exist locally first, preserving natural order within each group
    items.sort(key=lambda it: (0 if it.ab_path is not None else 1))
    return items


def _ensure_lz4ak() -> None:
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak


def _read_ab_sprites_and_textures(ab_path: Path) -> List[Tuple[str, Image.Image]]:
    """Extract all readable Sprite images (falling back to Texture2D if no Sprites) from one AB."""
    _ensure_lz4ak()
    import UnityPy

    env = UnityPy.load(str(ab_path))
    sprites: List[Tuple[str, Image.Image]] = []
    seen_names: set[str] = set()

    for obj in env.objects:
        if obj.type.name != "Sprite":
            continue
        try:
            sp = obj.read()
            name = str(getattr(sp, "m_Name", "") or "").strip()
            if not name or name.lower() in seen_names:
                continue
            img = sp.image
            if img is None or img.width <= 0 or img.height <= 0:
                continue
            seen_names.add(name.lower())
            sprites.append((name, img.convert("RGBA")))
        except Exception:
            continue

    if not sprites:
        for obj in env.objects:
            if obj.type.name != "Texture2D":
                continue
            try:
                tex = obj.read()
                name = str(getattr(tex, "m_Name", "") or "").strip()
                if not name or name.lower() in seen_names:
                    continue
                if "[alpha]" in name.lower() or name.lower().endswith("_alpha"):
                    continue
                img = tex.image
                if img is None or img.width <= 0 or img.height <= 0:
                    continue
                seen_names.add(name.lower())
                sprites.append((name, img.convert("RGBA")))
            except Exception:
                continue

    return sprites


def default_slots_for_item(item: HomeUiItemMeta) -> List[HomeUiSpriteSlot]:
    """Return standard expected slots even before inspecting a local AB (allows direct PNG replacement)."""
    iid = item.item_id.lower()
    if item.category == "background":
        return [
            HomeUiSpriteSlot(
                slot_key="left",
                label="主背景左半图 (推荐 910×1024)",
                m4a_filename=f"{iid}_left.png",
                sprite_name=f"{iid}_left",
                width=910,
                height=1024,
            ),
            HomeUiSpriteSlot(
                slot_key="right",
                label="主背景右半图 (推荐 910×1024)",
                m4a_filename=f"{iid}_right.png",
                sprite_name=f"{iid}_right",
                width=910,
                height=1024,
            ),
            HomeUiSpriteSlot(
                slot_key="player",
                label="前景小装饰层 (player，仅局部剪影，非整张背景)",
                m4a_filename=f"{iid}_player.png",
                sprite_name=f"{iid}_player",
                width=0,
                height=0,
            ),
        ]
    if item.category == "namecard":
        return [
            HomeUiSpriteSlot(
                slot_key="largebg",
                label="大图背景 (1280×720)",
                m4a_filename=f"namecardstyle_{iid}_largebg.png",
                sprite_name="bg",
                width=1280,
                height=720,
            ),
            HomeUiSpriteSlot(
                slot_key="shortbg",
                label="短卡片 (640×224)",
                m4a_filename=f"namecardstyle_{iid}_shortbg.png",
                sprite_name="name_card_short",
                width=640,
                height=224,
            ),
            HomeUiSpriteSlot(
                slot_key="longbg",
                label="长卡片 (1000×172)",
                m4a_filename=f"namecardstyle_{iid}_longbg.png",
                sprite_name="name_card_long",
                width=1000,
                height=172,
            ),
            HomeUiSpriteSlot(
                slot_key="sharebg",
                label="分享竖卡 (248×720)",
                m4a_filename=f"namecardstyle_{iid}_sharebg.png",
                sprite_name="sdk",
                width=248,
                height=720,
            ),
        ]
    return []


def inspect_home_ui_item_slots(item: HomeUiItemMeta) -> List[HomeUiSpriteSlot]:
    """Load real sprites from an item's .ab on demand (in memory only; 0 MB written to disk)."""
    if item.ab_path is None or not item.ab_path.is_file():
        return default_slots_for_item(item)

    raw_sprites = _read_ab_sprites_and_textures(item.ab_path)
    iid = item.item_id.lower()
    slots: List[HomeUiSpriteSlot] = []

    if item.category == "background":
        by_low = {name.lower(): (name, img) for name, img in raw_sprites}
        ordered_specs = [
            (f"{iid}_left", "left", "主背景左半图"),
            (f"{iid}_right", "right", "主背景右半图"),
            (f"{iid}_player", "player", "前景小装饰层 (非整张背景)"),
        ]
        used: set[str] = set()
        for expected_low, skey, title in ordered_specs:
            hit = by_low.get(expected_low)
            if hit is None:
                # Fallback suffix match
                for k, v in by_low.items():
                    if k.endswith(f"_{skey}") and k not in used:
                        hit = v
                        expected_low = k
                        break
            if hit is not None:
                used.add(expected_low)
                sname, img = hit
                slots.append(
                    HomeUiSpriteSlot(
                        slot_key=skey,
                        label=f"{title} ({img.width}×{img.height})",
                        m4a_filename=f"{iid}_{skey}.png",
                        sprite_name=sname,
                        width=img.width,
                        height=img.height,
                        original_image=img,
                    )
                )
        # Include any extra sprites (e.g., preview thumbnail or extra layers)
        for name, img in raw_sprites:
            low = name.lower()
            if low in used:
                continue
            label = f"预览小图 ({img.width}×{img.height})" if low == iid else f"附加层 {name} ({img.width}×{img.height})"
            m4a_fn = f"{name}.png" if low.startswith("bg_") else f"{iid}_{name}.png"
            slots.append(
                HomeUiSpriteSlot(
                    slot_key=name,
                    label=label,
                    m4a_filename=m4a_fn,
                    sprite_name=name,
                    width=img.width,
                    height=img.height,
                    original_image=img,
                )
            )
        return slots or default_slots_for_item(item)

    if item.category == "namecard":
        by_low = {name.lower(): (name, img) for name, img in raw_sprites}
        order = ["bg", "name_card_short", "name_card_long", "sdk"]
        used = set()
        for sp_key in order:
            hit = by_low.get(sp_key)
            if hit is not None:
                used.add(sp_key)
                sname, img = hit
                suffix, label_base = NAMECARD_SLOT_MAP[sp_key]
                slots.append(
                    HomeUiSpriteSlot(
                        slot_key=suffix,
                        label=f"{label_base.split(' (')[0]} ({img.width}×{img.height})",
                        m4a_filename=f"namecardstyle_{iid}_{suffix}.png",
                        sprite_name=sname,
                        width=img.width,
                        height=img.height,
                        original_image=img,
                    )
                )
        for name, img in raw_sprites:
            low = name.lower()
            if low in used:
                continue
            mapped = NAMECARD_SLOT_MAP.get(low)
            suffix = mapped[0] if mapped else low
            label_base = mapped[1].split(" (")[0] if mapped else f"附加图 {name}"
            slots.append(
                HomeUiSpriteSlot(
                    slot_key=suffix,
                    label=f"{label_base} ({img.width}×{img.height})",
                    m4a_filename=f"namecardstyle_{iid}_{suffix}.png",
                    sprite_name=name,
                    width=img.width,
                    height=img.height,
                    original_image=img,
                )
            )
        return slots or default_slots_for_item(item)

    # category == "theme"
    # Sort major buttons first, then remaining sprites alphabetically
    priority_keys = list(HOME_THEME_SPRITE_LABELS.keys())

    def _theme_sort_key(pair: Tuple[str, Image.Image]) -> Tuple[int, str]:
        low = pair[0].lower()
        for idx, pk in enumerate(priority_keys):
            if low == pk or low.endswith(f"_{pk}"):
                return (idx, low)
        return (len(priority_keys) + (0 if "btn" in low else 1), low)

    for name, img in sorted(raw_sprites, key=_theme_sort_key):
        low = name.lower()
        friendly = HOME_THEME_SPRITE_LABELS.get(low, "")
        if not friendly:
            for pk, lbl in HOME_THEME_SPRITE_LABELS.items():
                if low.endswith(f"_{pk}"):
                    friendly = lbl
                    break
        label = f"{friendly} · {name} ({img.width}×{img.height})" if friendly else f"{name} ({img.width}×{img.height})"
        m4a_fn = f"{name}.png" if low.startswith(f"{iid}_") else f"{iid}_{name}.png"
        slots.append(
            HomeUiSpriteSlot(
                slot_key=name,
                label=label,
                m4a_filename=m4a_fn,
                sprite_name=name,
                width=img.width,
                height=img.height,
                original_image=img,
            )
        )
    return slots


def split_wide_image_to_home_bg_pair(
    img: Image.Image,
    half_width: int = 910,
    height: int = 1024,
) -> Tuple[Image.Image, Image.Image]:
    """Scale and center-crop a wide image to (2*half_width, height) and split into (left, right)."""
    rgba = img.convert("RGBA")
    total_w = max(1, int(half_width) * 2)
    total_h = max(1, int(height))

    scale = max(total_w / max(1, rgba.width), total_h / max(1, rgba.height))
    new_w = max(total_w, int(round(rgba.width * scale)))
    new_h = max(total_h, int(round(rgba.height * scale)))
    resized = rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)

    left_x = (new_w - total_w) // 2
    top_y = (new_h - total_h) // 2
    cropped = resized.crop((left_x, top_y, left_x + total_w, top_y + total_h))

    left_img = cropped.crop((0, 0, half_width, total_h))
    right_img = cropped.crop((half_width, 0, total_w, total_h))
    return left_img, right_img


def export_home_ui_mod(
    replacements: Dict[str, Image.Image],
    mod_name: str,
    output_dir: str | Path,
    *,
    export_zip: bool = True,
    export_folder: bool = False,
) -> ExportResult:
    """Export replaced Home UI PNGs as a standard M4A modern Mod ZIP and/or folder."""
    if not replacements:
        raise ValueError("当前没有任何已替换的主界面图片，请先导入图片再导出。")
    if not export_zip and not export_folder:
        raise ValueError("请至少勾选一种导出格式（ZIP、文件夹或直装模组库）。")

    safe_name = sanitize_filename(mod_name, fallback="HomeUI_Mod")
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    modinfo_text = "[mod]\ntype = modern\n"
    normalized: Dict[str, Image.Image] = {}
    for fn, im in replacements.items():
        clean_fn = Path(fn).name
        if not clean_fn.lower().endswith(".png"):
            clean_fn += ".png"
        normalized[clean_fn] = im.convert("RGBA")

    file_list = ["modinfo.ini"] + sorted(normalized.keys())
    result = ExportResult(mod_name=safe_name, file_list=file_list)

    if export_folder:
        folder = out_root / safe_name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "modinfo.ini").write_text(modinfo_text, encoding="utf-8")
        for rel_path, im in normalized.items():
            save_png(im, folder / rel_path)
        result.folder_path = folder

    if export_zip:
        zip_path = out_root / f"{safe_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("modinfo.ini", modinfo_text.encode("utf-8"))
            for rel_path, im in normalized.items():
                buf = io.BytesIO()
                im.save(buf, format="PNG", optimize=True)
                zf.writestr(rel_path, buf.getvalue())
        result.zip_path = zip_path

    return result
