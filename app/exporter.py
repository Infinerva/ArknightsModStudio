"""M4A modern Mod folder and ZIP package exporter (Images + Spine)."""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image

from app.image_ops import (
    IllustTransform,
    NormCropRect,
    render_cropped_asset,
    render_illustration,
    save_png,
)
from app.naming import ModTargetSpec
from app.spine_ops import SpineBundleSlot, SpineKind
from app.voice_archive_ops import VoiceArchiveBundle


_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str, fallback: str = "ArknightsMod") -> str:
    cleaned = _INVALID_FILENAME_CHARS.sub("_", name.strip()).strip(". ")
    return cleaned or fallback


@dataclass
class ModSlotItem:
    """One configured operator form (E1 / E2 / Skin) with static images and/or Spine assets."""

    spec: ModTargetSpec
    illust_image: Optional[Image.Image] = None
    illust_source_label: str = ""
    include_illust: bool = True
    illust_transform: IllustTransform = field(default_factory=IllustTransform)

    include_portrait: bool = True
    portrait_crop: Optional[NormCropRect] = None
    portrait_custom_image: Optional[Image.Image] = None
    portrait_size: Tuple[int, int] = (180, 360)

    include_avatar: bool = True
    avatar_crop: Optional[NormCropRect] = None
    avatar_custom_image: Optional[Image.Image] = None
    avatar_size: Tuple[int, int] = (180, 180)

    # Optional Spine slots (battle_front / battle_back / build / dyn_illust / dyn_entry)
    spine_slots: Dict[SpineKind, SpineBundleSlot] = field(default_factory=dict)

    # Optional Voice Audio + Voice Text + Operator Archive bundle
    voice_archive: Optional[VoiceArchiveBundle] = None

    def has_any_content(self) -> bool:
        has_static = any(
            x is not None
            for x in (self.illust_image, self.portrait_custom_image, self.avatar_custom_image)
        )
        has_spine = any(s.enabled and s.has_content() for s in self.spine_slots.values())
        has_va = self.voice_archive is not None and self.voice_archive.has_any_content()
        return has_static or has_spine or has_va

    def planned_files(self) -> List[str]:
        """Return relative output file paths that will be generated for this slot."""
        result: List[str] = []
        has_static = (
            (self.include_illust and self.illust_image is not None)
            or (self.include_portrait and (self.portrait_custom_image is not None or self.illust_image is not None))
            or (self.include_avatar and (self.avatar_custom_image is not None or self.illust_image is not None))
        )
        if has_static:
            paths = self.spec.relative_paths()
            if self.include_illust and self.illust_image is not None:
                result.append(paths["illust"])
            if self.include_portrait and (
                self.portrait_custom_image is not None or self.illust_image is not None
            ):
                result.append(paths["portrait"])
            if self.include_avatar and (
                self.avatar_custom_image is not None or self.illust_image is not None
            ):
                result.append(paths["avatar"])

        for sp in self.spine_slots.values():
            result.extend(sp.planned_files(self.spec, subdir="spine"))

        if self.voice_archive is not None and self.voice_archive.has_any_content():
            skey = self.spec.resolved_skin_key if self.spec.variant == "skin" else ""
            result.extend(self.voice_archive.planned_files(self.spec.char_id, skin_key=skey))

        return result

    def render_all(self) -> Tuple[Dict[str, Image.Image], Dict[str, bytes]]:
        """Render all enabled assets into ({rel_path: PIL.Image}, {rel_path: raw_bytes})."""
        img_outputs: Dict[str, Image.Image] = {}
        raw_outputs: Dict[str, bytes] = {}

        has_static = (
            (self.include_illust and self.illust_image is not None)
            or (self.include_portrait and (self.portrait_custom_image is not None or self.illust_image is not None))
            or (self.include_avatar and (self.avatar_custom_image is not None or self.illust_image is not None))
        )
        if has_static:
            paths = self.spec.relative_paths()
            if self.include_illust and self.illust_image is not None:
                img_outputs[paths["illust"]] = render_illustration(
                    self.illust_image, self.illust_transform
                )

            if self.include_portrait:
                src_p = self.portrait_custom_image or self.illust_image
                if src_p is not None:
                    pw, ph = self.portrait_size
                    if self.portrait_custom_image is not None and self.portrait_crop is None:
                        img_outputs[paths["portrait"]] = src_p.convert("RGBA").resize(
                            (pw, ph), Image.Resampling.LANCZOS
                        )
                    else:
                        crop = self.portrait_crop or NormCropRect(0.0, 0.0, 1.0, 1.0)
                        img_outputs[paths["portrait"]] = render_cropped_asset(src_p, crop, pw, ph)

            if self.include_avatar:
                src_a = self.avatar_custom_image or self.illust_image
                if src_a is not None:
                    aw, ah = self.avatar_size
                    if self.avatar_custom_image is not None and self.avatar_crop is None:
                        img_outputs[paths["avatar"]] = src_a.convert("RGBA").resize(
                            (aw, ah), Image.Resampling.LANCZOS
                        )
                    else:
                        crop = self.avatar_crop or NormCropRect(0.0, 0.0, 1.0, 1.0)
                        img_outputs[paths["avatar"]] = render_cropped_asset(src_a, crop, aw, ah)

        for sp in self.spine_slots.values():
            sp_raw, sp_imgs = sp.build_outputs(self.spec, subdir="spine")
            raw_outputs.update(sp_raw)
            img_outputs.update(sp_imgs)

        if self.voice_archive is not None and self.voice_archive.has_any_content():
            skey = self.spec.resolved_skin_key if self.spec.variant == "skin" else ""
            raw_outputs.update(self.voice_archive.build_outputs(self.spec.char_id, skin_key=skey))

        return img_outputs, raw_outputs


@dataclass
class ExportResult:
    mod_name: str
    folder_path: Optional[Path] = None
    zip_path: Optional[Path] = None
    file_list: List[str] = field(default_factory=list)


def build_modinfo_ini(char_ids: List[str]) -> str:
    """Build MODLAB-compatible modinfo.ini content."""
    unique_ids = list(dict.fromkeys(cid for cid in char_ids if cid))
    lines = [
        "[mod]",
        "type = modern",
    ]
    if len(unique_ids) == 1:
        lines.append(f"character = {unique_ids[0]}")
    elif unique_ids:
        lines.append(f"character = {', '.join(unique_ids)}")
    return "\n".join(lines) + "\n"


def export_mod_package(
    slots: List[ModSlotItem],
    mod_name: str,
    output_dir: str | Path,
    *,
    export_zip: bool = True,
    export_folder: bool = False,
) -> ExportResult:
    """Render and package all slots into a M4A modern Mod folder and/or ZIP."""
    if not slots:
        raise ValueError("没有可导出的内容，请先选择干员并导入图片或小人资源。")
    if not export_zip and not export_folder:
        raise ValueError("请至少勾选一种导出格式（ZIP 压缩包或 Mod 文件夹）。")

    safe_name = sanitize_filename(mod_name)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    rendered_images: Dict[str, Image.Image] = {}
    raw_files: Dict[str, bytes] = {}
    char_ids: List[str] = []
    for slot in slots:
        char_ids.append(slot.spec.char_id)
        imgs, raws = slot.render_all()
        rendered_images.update(imgs)
        raw_files.update(raws)

    if not rendered_images and not raw_files:
        raise ValueError("当前配置没有生成任何资源文件，请先导入立绘图片或小人/动态立绘文件。")

    modinfo_text = build_modinfo_ini(char_ids)
    all_names = sorted(set(rendered_images.keys()) | set(raw_files.keys()))
    file_list = ["modinfo.ini"] + all_names
    result = ExportResult(mod_name=safe_name, file_list=file_list)

    if export_folder:
        folder = out_root / safe_name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "modinfo.ini").write_text(modinfo_text, encoding="utf-8")
        for rel_path, data in raw_files.items():
            dest = folder / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        for rel_path, img in rendered_images.items():
            save_png(img, folder / rel_path)
        result.folder_path = folder

    if export_zip:
        zip_path = out_root / f"{safe_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("modinfo.ini", modinfo_text.encode("utf-8"))
            for rel_path, data in raw_files.items():
                zf.writestr(rel_path, data)
            for rel_path, img in rendered_images.items():
                buf = io.BytesIO()
                img.convert("RGBA").save(buf, format="PNG", optimize=True)
                zf.writestr(rel_path, buf.getvalue())
        result.zip_path = zip_path

    return result
