"""Operator Kit Studio backend: Skill Icons (.ab spritepack) + Display Text (direct_match).

Supports:
  1. Loading compact offline operator kit database (`data/operator_kit_table.json`):
     - Operator token (信物名称 / 描述 / 用途)
     - Operator skills (技能名称 / 各等级描述渲染 Lv1~专三 / 技能图标 ID)
     - Operator modules (模组名称 / 类型代号 / 故事描述 / 解锁任务)
     - Operator short profile (itemUsage / itemDesc)
  2. Lazy in-memory indexing & extraction of 128x128 skill icons from `spritepack/skill_icons_*.ab`.
  3. Safe in-memory patching of a copy of `skill_icons_N.ab` (NEVER touches game files!)
     exported as M4A native `type = ui` + `ui_kind = spritepack`.
  4. Exporting `text_type = direct_match` display text replacements (strict / contains).
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Tuple

from PIL import Image

from app.ab_extractor import check_ab_dependencies, decompress_lz4ak
from app.config import resolve_data_file
from app.exporter import ExportResult, sanitize_filename

MatchMode = Literal["strict", "contains"]

_HEX_AB_RE = re.compile(r"\.[0-9a-fA-F]{6}$")
# Matches Arknights blackboard placeholders including bracketed keys like {nian_s_3[self].atk:0%}
_PLACEHOLDER_RE = re.compile(r"\{(-?)([^:{}]+)(?::([^}]+))?\}")
_TAG_OPEN_RE = re.compile(r"<([@$])([A-Za-z0-9_.\-]+)>")
_TAG_CLOSE_RE = re.compile(r"</>")

# Standard Arknights Unity RichText color mapping from gamedata_const.json richTextStyles
_ARKNIGHTS_TAG_COLORS: Dict[str, str] = {
    "ba.vup": "#0098DC",
    "ba.vdown": "#FF6237",
    "ba.rem": "#F49800",
    "ba.kw": "#00B0FF",
    "ba.talpu": "#0098DC",
    "ba.gild": "#2FAC78",
    "ba.enemy": "#D83C3C",
    "tu.kw": "#0098DC",
    "cc.kw": "#00B0FF",
}


@dataclass
class SkillLevelInfo:
    name: str
    description: str
    blackboard: Dict[str, float] = field(default_factory=dict)
    sp_init: int = 0
    sp_cost: int = 0
    duration: float = 0.0


@dataclass
class OperatorSkillInfo:
    skill_id: str
    icon_id: str
    name: str
    levels: List[SkillLevelInfo] = field(default_factory=list)

    @property
    def texture_name(self) -> str:
        """Exact Texture2D / Sprite name inside spritepack/skill_icons_*.ab."""
        key = (self.icon_id or self.skill_id or "").strip()
        if not key:
            return ""
        return key if key.lower().startswith("skill_icon_") else f"skill_icon_{key}"


@dataclass
class OperatorTokenInfo:
    item_id: str
    name: str
    description: str
    usage: str


@dataclass
class OperatorModuleInfo:
    uni_equip_id: str
    name: str
    type_name: str
    desc: str
    missions: List[str] = field(default_factory=list)


@dataclass
class OperatorKitData:
    char_id: str
    name: str
    item_usage: str = ""
    item_desc: str = ""
    token: Optional[OperatorTokenInfo] = None
    skills: List[OperatorSkillInfo] = field(default_factory=list)
    modules: List[OperatorModuleInfo] = field(default_factory=list)


@dataclass
class DirectMatchRule:
    """One M4A `direct_match` display-text replacement rule."""

    category: str  # "skill_name" / "skill_desc" / "token" / "module" / "profile" / "custom"
    label: str
    src: str
    text: str
    match_mode: MatchMode = "strict"
    enabled: bool = True

    @property
    def is_effective(self) -> bool:
        return self.enabled and bool(self.src.strip()) and (self.text != self.src)


class OperatorKitStore:
    """Lazy loader for `data/operator_kit_table.json`."""

    def __init__(self) -> None:
        self._raw: Optional[Dict[str, dict]] = None
        self._cache: Dict[str, OperatorKitData] = {}

    def reload(self) -> int:
        self._raw = None
        self._cache.clear()
        return self._ensure_loaded()

    def _ensure_loaded(self) -> int:
        if self._raw is not None:
            return len(self._raw)
        path = resolve_data_file("operator_kit_table.json")
        if not path.is_file():
            self._raw = {}
            return 0
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self._raw = data if isinstance(data, dict) else {}
        except Exception:
            self._raw = {}
        return len(self._raw)

    @property
    def count(self) -> int:
        return self._ensure_loaded()

    def get(self, char_id: str) -> Optional[OperatorKitData]:
        self._ensure_loaded()
        cid = (char_id or "").strip()
        if not cid or not self._raw:
            return None
        if cid in self._cache:
            return self._cache[cid]
        raw = self._raw.get(cid)
        if not isinstance(raw, dict):
            return None

        tok_raw = raw.get("token")
        token = None
        if isinstance(tok_raw, dict):
            token = OperatorTokenInfo(
                item_id=str(tok_raw.get("itemId") or ""),
                name=str(tok_raw.get("name") or ""),
                description=str(tok_raw.get("description") or ""),
                usage=str(tok_raw.get("usage") or ""),
            )

        skills: List[OperatorSkillInfo] = []
        for sk in raw.get("skills") or []:
            if not isinstance(sk, dict):
                continue
            levels: List[SkillLevelInfo] = []
            for lv in sk.get("levels") or []:
                if not isinstance(lv, dict):
                    continue
                bb = {}
                for k, v in (lv.get("blackboard") or {}).items():
                    try:
                        bb[str(k).lower()] = float(v)
                    except (TypeError, ValueError):
                        pass
                levels.append(
                    SkillLevelInfo(
                        name=str(lv.get("name") or sk.get("name") or ""),
                        description=str(lv.get("description") or ""),
                        blackboard=bb,
                        sp_init=int(lv.get("spInit") or 0),
                        sp_cost=int(lv.get("spCost") or 0),
                        duration=float(lv.get("duration") or 0.0),
                    )
                )
            skills.append(
                OperatorSkillInfo(
                    skill_id=str(sk.get("skillId") or ""),
                    icon_id=str(sk.get("iconId") or sk.get("skillId") or ""),
                    name=str(sk.get("name") or ""),
                    levels=levels,
                )
            )

        modules: List[OperatorModuleInfo] = []
        for mod in raw.get("modules") or []:
            if not isinstance(mod, dict):
                continue
            modules.append(
                OperatorModuleInfo(
                    uni_equip_id=str(mod.get("uniEquipId") or ""),
                    name=str(mod.get("name") or ""),
                    type_name=str(mod.get("typeName") or ""),
                    desc=str(mod.get("desc") or ""),
                    missions=[str(m) for m in (mod.get("missions") or []) if m],
                )
            )

        kit = OperatorKitData(
            char_id=cid,
            name=str(raw.get("name") or cid),
            item_usage=str(raw.get("itemUsage") or ""),
            item_desc=str(raw.get("itemDesc") or ""),
            token=token,
            skills=skills,
            modules=modules,
        )
        self._cache[cid] = kit
        return kit


def _format_blackboard_value(val: float, fmt: Optional[str]) -> str:
    """Format a blackboard float using Arknights C# numeric format specifiers (`0%`, `0.0%`, `0.0`, etc.)."""
    if not fmt:
        if abs(val - round(val)) < 1e-6:
            return str(int(round(val)))
        return f"{val:.2f}".rstrip("0").rstrip(".")

    f = fmt.strip()
    if f.endswith("%"):
        pct = val * 100.0
        base = f[:-1]
        if "." in base:
            decimals = len(base.split(".", 1)[1])
            return f"{pct:.{decimals}f}%"
        return f"{int(round(pct))}%"

    if "." in f:
        decimals = len(f.split(".", 1)[1])
        return f"{val:.{decimals}f}"
    return str(int(round(val)))


def render_skill_description(
    template: str,
    blackboard: Dict[str, float],
    *,
    rich_text: bool = False,
    term_style: Literal["plain", "color", "underline_color"] = "plain",
    duration: Optional[float] = None,
) -> str:
    """Render an Arknights skill description template into plain text or Unity RichText."""
    if not template:
        return ""

    bb_low = {str(k).lower(): float(v) for k, v in (blackboard or {}).items()}
    if duration is not None and "duration" not in bb_low:
        bb_low["duration"] = float(duration)

    def _sub_placeholder(m: re.Match) -> str:
        neg = m.group(1) == "-"
        key = m.group(2).strip().lower()
        fmt = m.group(3)
        if key not in bb_low:
            # Handle keys prefixed with skill/ability path (e.g. "talent@atk")
            short_key = key.split("@")[-1]
            if short_key in bb_low:
                key = short_key
            else:
                return m.group(0)
        val = -bb_low[key] if neg else bb_low[key]
        return _format_blackboard_value(val, fmt)

    rendered = _PLACEHOLDER_RE.sub(_sub_placeholder, template)

    if rich_text:
        out_parts: List[str] = []
        close_stack: List[str] = []
        pos = 0
        token_re = re.compile(r"<([@$])([A-Za-z0-9_.\-]+)>|</>")
        for m in token_re.finditer(rendered):
            out_parts.append(rendered[pos : m.start()])
            if m.group(0) == "</>":
                if close_stack:
                    close_tag = close_stack.pop()
                    if close_tag:
                        out_parts.append(close_tag)
            else:
                kind = m.group(1)
                tag = m.group(2)
                if kind == "$":
                    if term_style == "color":
                        out_parts.append("<color=#00B0FF>")
                        close_stack.append("</color>")
                    elif term_style == "underline_color":
                        out_parts.append("<u><color=#00B0FF>")
                        close_stack.append("</color></u>")
                    else:
                        close_stack.append("")
                else:
                    color = _ARKNIGHTS_TAG_COLORS.get(tag)
                    if color:
                        out_parts.append(f"<color={color}>")
                        close_stack.append("</color>")
                    elif tag == "ba.pn":
                        out_parts.append("<i>")
                        close_stack.append("</i>")
                    else:
                        close_stack.append("")
            pos = m.end()
        out_parts.append(rendered[pos:])
        return "".join(out_parts).replace("\\n", "\n")

    cleaned = _TAG_OPEN_RE.sub("", rendered)
    cleaned = _TAG_CLOSE_RE.sub("", cleaned)
    return cleaned.replace("\\n", "\n")


def render_skill_description_variants(
    template: str,
    blackboard: Dict[str, float],
    *,
    include_rich: bool = True,
    duration: Optional[float] = None,
) -> List[str]:
    """Return deduplicated plain + Unity RichText variants for reliable M4A direct_match."""
    plain = render_skill_description(template, blackboard, rich_text=False, duration=duration)
    out: List[str] = [plain] if plain else []
    if include_rich and template:
        for tstyle in ("plain", "color", "underline_color"):
            v = render_skill_description(
                template,
                blackboard,
                rich_text=True,
                term_style=tstyle,
                duration=duration,
            )
            if v and v not in out:
                out.append(v)
    return out


def skill_rank_label(index: int) -> str:
    """Convert 0-based level index (0..9) to Chinese Arknights skill rank label."""
    if index < 7:
        return f"Lv.{index + 1}"
    return f"专精 {index - 6}"


# ----------------------------------------------------------------------
# Skill Icon AB Locator, On-Demand Extractor & Safe In-Memory Patcher
# ----------------------------------------------------------------------

def _ensure_lz4ak() -> None:
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak


def _strip_ab_hash(filename: str) -> str:
    """Turn `skill_icons_0.c46575.ab` into `skill_icons_0.ab` (M4A hash-agnostic stem)."""
    stem = _HEX_AB_RE.sub("", Path(filename).stem)
    return f"{stem}.ab"


def locate_skill_icon_abs(game_root: str | Path) -> List[Path]:
    """Locate all `spritepack/skill_icons_*.ab` bundles, preferring PersistentData over StreamingAssets."""
    if not game_root:
        return []
    data_root = Path(game_root) / "Arknights_Data"
    if not data_root.is_dir():
        return []

    bases = [
        data_root / "PersistentData" / "Bundles" / "spritepack",
        data_root / "StreamingAssets" / "AB" / "Windows" / "spritepack",
    ]
    found: Dict[str, Path] = {}
    for d in bases:
        if not d.is_dir():
            continue
        try:
            children = sorted(d.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            if not child.is_file() or child.suffix.lower() != ".ab":
                continue
            low = child.name.lower()
            if not low.startswith("skill_icons_"):
                continue
            logical = _strip_ab_hash(child.name).lower()
            if logical not in found:
                found[logical] = child
    return [found[k] for k in sorted(found.keys())]


class SkillIconIndex:
    """Lazy in-memory index mapping `skill_icon_<id>` (lowercase) -> local AB Path.

    Reads only Texture2D headers (never decodes pixels during indexing, 0 MB written to disk).
    """

    def __init__(self) -> None:
        self._game_root: str = ""
        self._tex_to_ab: Dict[str, Path] = {}

    def invalidate(self) -> None:
        self._game_root = ""
        self._tex_to_ab.clear()

    def ensure_indexed(self, game_root: str | Path) -> int:
        root_str = str(Path(game_root)) if game_root else ""
        if root_str == self._game_root and self._tex_to_ab:
            return len(self._tex_to_ab)

        self._game_root = root_str
        self._tex_to_ab.clear()
        abs_list = locate_skill_icon_abs(root_str)
        if not abs_list:
            return 0

        _ensure_lz4ak()
        import UnityPy

        for ab_path in abs_list:
            try:
                env = UnityPy.load(str(ab_path))
                for obj in env.objects:
                    if obj.type.name != "Texture2D":
                        continue
                    try:
                        # peek_name reads only header m_Name without decoding texture pixels!
                        name = str(obj.peek_name() or "").strip()
                    except Exception:
                        try:
                            name = str(getattr(obj.read(), "m_Name", "") or "").strip()
                        except Exception:
                            name = ""
                    if name:
                        self._tex_to_ab.setdefault(name.lower(), ab_path)
            except Exception:
                continue
        return len(self._tex_to_ab)

    def find_ab(self, game_root: str | Path, texture_name: str) -> Optional[Path]:
        if not texture_name:
            return None
        self.ensure_indexed(game_root)
        low = texture_name.strip().lower()
        if not low.startswith("skill_icon_"):
            low = f"skill_icon_{low}"
        return self._tex_to_ab.get(low)

    def extract_icon(self, game_root: str | Path, texture_name: str) -> Optional[Image.Image]:
        """Extract one 128x128 skill icon RGBA image from the matching local AB on demand."""
        ab_path = self.find_ab(game_root, texture_name)
        if ab_path is None or not ab_path.is_file():
            return None

        target_low = texture_name.strip().lower()
        if not target_low.startswith("skill_icon_"):
            target_low = f"skill_icon_{target_low}"

        _ensure_lz4ak()
        import UnityPy

        env = UnityPy.load(str(ab_path))
        for obj in env.objects:
            if obj.type.name != "Texture2D":
                continue
            try:
                name = str(obj.peek_name() or "").strip().lower()
            except Exception:
                name = ""
            if name and name != target_low:
                continue
            try:
                tex = obj.read()
                tname = str(getattr(tex, "m_Name", "") or "").strip().lower()
                if tname != target_low:
                    continue
                img = tex.image
                if img is not None:
                    return img.convert("RGBA")
            except Exception:
                continue
        return None


def build_patched_skill_icon_abs(
    game_root: str | Path,
    replacements: Dict[str, Image.Image],
    *,
    index: Optional[SkillIconIndex] = None,
) -> Dict[str, bytes]:
    """Patch copies of `skill_icons_N.ab` in memory with custom skill icon PNGs.

    NEVER modifies any file inside the game directory!
    Returns `{clean_ab_filename: lz4_ab_bytes}` (e.g. `{"skill_icons_0.ab": b"..."}`).
    """
    if not replacements:
        return {}

    idx = index or SkillIconIndex()
    idx.ensure_indexed(game_root)

    # Group icon replacements by source AB so multiple icons in the same bundle are patched together
    by_ab: Dict[Path, Dict[str, Image.Image]] = {}
    missing: List[str] = []
    for raw_key, img in replacements.items():
        tname = raw_key.strip()
        if not tname.lower().startswith("skill_icon_"):
            tname = f"skill_icon_{tname}"
        ab_path = idx.find_ab(game_root, tname)
        if ab_path is None:
            missing.append(tname)
            continue
        by_ab.setdefault(ab_path, {})[tname.lower()] = img.convert("RGBA")

    if missing and not by_ab:
        raise FileNotFoundError(
            f"未在本机游戏 spritepack/skill_icons_*.ab 中找到技能图标：{', '.join(missing)}"
        )

    _ensure_lz4ak()
    import UnityPy

    patched_outputs: Dict[str, bytes] = {}
    for ab_path, target_map in by_ab.items():
        env = UnityPy.load(str(ab_path))
        replaced_count = 0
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
            new_img = target_map[tname]
            orig_w = int(getattr(tex, "m_Width", 0) or 128)
            orig_h = int(getattr(tex, "m_Height", 0) or 128)
            if new_img.size != (orig_w, orig_h):
                new_img = new_img.resize((orig_w, orig_h), Image.Resampling.LANCZOS)
            tex.image = new_img
            tex.save()
            replaced_count += 1

        if replaced_count > 0:
            clean_name = _strip_ab_hash(ab_path.name)
            patched_outputs[clean_name] = env.file.save(packer="lz4")

    return patched_outputs


# ----------------------------------------------------------------------
# Direct-Match Display Text Serialization & Mod Export
# ----------------------------------------------------------------------

def serialize_direct_match_txt(rules: Sequence[DirectMatchRule], *, comment_header: str = "") -> str:
    """Serialize direct_match rules into M4A grouped text format."""
    lines: List[str] = [
        "# Arknights Mod Studio - M4A direct_match display text replacement",
    ]
    if comment_header:
        lines.append(f"# {comment_header}")
    lines.append("")

    seen_pairs: set[Tuple[str, str]] = set()
    for r in rules:
        if not r.is_effective:
            continue
        mode: MatchMode = "contains" if r.match_mode == "contains" else "strict"
        src_clean = r.src.replace("\r\n", "\n")
        txt_clean = r.text.replace("\r\n", "\n")
        dedup_key = (mode, src_clean)
        if dedup_key in seen_pairs:
            continue
        seen_pairs.add(dedup_key)

        if r.label:
            lines.append(f"# {r.label}")
        lines.append("[entry]")
        lines.append(f"match_mode = {mode}")
        lines.append("src <<<")
        lines.append(src_clean)
        lines.append(">>>")
        lines.append("text <<<")
        lines.append(txt_clean)
        lines.append(">>>")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def build_direct_match_mod_ini(priority: int = 0) -> str:
    return (
        "[mod]\n"
        "type = text\n"
        "text_type = direct_match\n"
        "text_root = text\n"
        "auto_map_by_stem = true\n"
        f"priority = {int(priority)}\n"
    )


def build_spritepack_ui_mod_ini() -> str:
    """M4A 2.5.1 native UI spritepack AssetBundle mod.ini."""
    return (
        "[mod]\n"
        "type = ui\n"
        "ui_kind = spritepack\n"
        "bundle_root = bundles\n"
        "auto_map_by_stem = true\n"
    )


def export_operator_kit_mod(
    *,
    char_id: str,
    mod_name: str,
    output_dir: str | Path,
    game_root: str | Path = "",
    text_rules: Sequence[DirectMatchRule] = (),
    skill_icon_replacements: Optional[Dict[str, Image.Image]] = None,
    skill_icon_index: Optional[SkillIconIndex] = None,
    export_zip: bool = True,
    export_folder: bool = False,
) -> ExportResult:
    """Export an Operator Kit Mod containing direct_match text rules and/or patched skill_icons_N.ab."""
    effective_rules = [r for r in text_rules if r.is_effective]
    icon_map = dict(skill_icon_replacements or {})

    if not effective_rules and not icon_map:
        raise ValueError("当前没有修改任何显示文本或替换任何技能图标，无法导出。")
    if not export_zip and not export_folder:
        raise ValueError("请至少勾选一种导出格式（ZIP、文件夹或直装模组库）。")

    raw_files: Dict[str, bytes] = {}
    safe_name = sanitize_filename(mod_name, fallback="OperatorKit_Mod")
    cid_clean = sanitize_filename(char_id or "operator_kit", fallback="operator_kit")

    # 1. Direct-match display text subfolder (isolated mod.ini per M4A rules!)
    if effective_rules:
        raw_files["kit_text/mod.ini"] = build_direct_match_mod_ini().encode("utf-8")
        txt_content = serialize_direct_match_txt(
            effective_rules,
            comment_header=f"target = {char_id or 'custom'}",
        )
        raw_files[f"kit_text/text/{cid_clean}_kit.txt"] = txt_content.encode("utf-8")

    # 2. Skill icons spritepack AB subfolder (isolated mod.ini!)
    if icon_map:
        patched_abs = build_patched_skill_icon_abs(
            game_root,
            icon_map,
            index=skill_icon_index,
        )
        if not patched_abs:
            raise RuntimeError("未能从本机游戏技能图标包生成替换 .ab，请检查游戏目录设置。")
        raw_files["skill_icons/mod.ini"] = build_spritepack_ui_mod_ini().encode("utf-8")
        for ab_filename, ab_bytes in patched_abs.items():
            raw_files[f"skill_icons/bundles/{ab_filename}"] = ab_bytes

    modinfo_lines = ["[mod]", "type = modern"]
    if char_id:
        modinfo_lines.append(f"character = {char_id}")
    modinfo_text = "\n".join(modinfo_lines) + "\n"

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    file_list = ["modinfo.ini"] + sorted(raw_files.keys())
    result = ExportResult(mod_name=safe_name, file_list=file_list)

    if export_folder:
        folder = out_root / safe_name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "modinfo.ini").write_text(modinfo_text, encoding="utf-8")
        for rel_path, data in raw_files.items():
            dest = folder / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        result.folder_path = folder

    if export_zip:
        zip_path = out_root / f"{safe_name}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("modinfo.ini", modinfo_text.encode("utf-8"))
            for rel_path, data in raw_files.items():
                zf.writestr(rel_path, data)
        result.zip_path = zip_path

    return result
