"""Categorized Mod Library Manager & Safe M4A Launcher Bridge.

Uses M4A's native directory scanning rules:
  - Multi-level category folders inside mod_base_dir are scanned recursively.
  - Any folder prefixed with 'DISABLE_' is skipped cleanly by M4A (zero-copy toggle + F10 hot reload!).
  - Reserved M4A folders ('logs', 'dump', 'bulletin', 'channel') are never touched.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from app.exporter import sanitize_filename


RESERVED_M4A_DIRS: Set[str] = {"logs", "dump", "bulletin", "channel"}
DISABLE_PREFIX = "DISABLE_"
CATEGORY_META_FILE = ".ak_packer_categories.json"
PANIC_STATE_FILE = ".ak_packer_panic_state.json"
ROOT_CATEGORY_LABEL = "未分类"

_MOD_MARKER_FILES = {"modinfo.ini", "mod.ini"}
_MOD_SUBDIR_NAMES = {
    "illustration",
    "portrait",
    "avatar",
    "spine",
    "bundles",
    "archive",
    "voice_audio",
    "voice_text",
    "wav",
    "text",
}
_MOD_ASSET_EXTS = {".png", ".skel", ".atlas", ".wav", ".ab"}


@dataclass
class ModConflictInfo:
    """Conflict summary for one enabled ManagedModItem."""

    # List of (other_label, shared_keys, this_mod_wins)
    peer_conflicts: List[Tuple[str, List[str], bool]] = field(default_factory=list)
    # Asset keys duplicated across subfolders within this same mod (e.g. root vs 差分)
    internal_keys: List[str] = field(default_factory=list)

    @property
    def has_conflict(self) -> bool:
        return bool(self.peer_conflicts or self.internal_keys)

    @property
    def is_overridden(self) -> bool:
        """True if at least one asset in this mod is ignored by M4A because another mod loaded first."""
        return any(not wins for _other, _keys, wins in self.peer_conflicts)

    @property
    def total_shared_keys(self) -> int:
        keys: Set[str] = set(self.internal_keys)
        for _other, ks, _wins in self.peer_conflicts:
            keys.update(ks)
        return len(keys)

    def short_badge(self) -> str:
        if self.is_overridden:
            return "⚠ 被覆盖"
        if self.peer_conflicts:
            return "⚠ 冲突(生效)"
        if self.internal_keys:
            return "⚠ 内部差分冲突"
        return ""

    def detail_tooltip(self) -> str:
        lines: List[str] = []
        for other, ks, wins in self.peer_conflicts:
            role = "当前先加载生效，对方将被忽略" if wins else "对方先加载生效，当前将被 M4A 忽略"
            sample = ", ".join(ks[:3]) + (f" 等 {len(ks)} 项" if len(ks) > 3 else "")
            lines.append(f"• 与「{other}」撞车（{role}）\n  冲突资源：{sample}")
        if self.internal_keys:
            sample = ", ".join(self.internal_keys[:3]) + (
                f" 等 {len(self.internal_keys)} 项" if len(self.internal_keys) > 3 else ""
            )
            lines.append(f"• 本模组内部子目录存在重复资源（如差分包未禁用）：{sample}")
        return "\n".join(lines)


@dataclass
class ConflictGroup:
    """One actionable conflict unit (peer mod collision or internal subfolder diff collision)."""

    kind: str  # "peer" or "internal"
    shared_keys: List[str]
    winner: "ManagedModItem"
    winner_preview: Optional[Path] = None
    loser: Optional["ManagedModItem"] = None
    loser_preview: Optional[Path] = None
    internal_sub_dir: Optional[Path] = None
    internal_file_pairs: List[Tuple[Path, Path]] = field(default_factory=list)


@dataclass
class ManagedModItem:
    """One Mod folder discovered inside the Mod Library."""

    name: str  # display name without DISABLE_ prefix
    category: str  # category folder name, or ROOT_CATEGORY_LABEL if at root
    path: Path  # actual directory path on disk
    enabled: bool
    tags: List[str] = field(default_factory=list)  # e.g. ["立绘", "小人", "语音", "档案", "AB"]
    file_count: int = 0
    size_bytes: int = 0
    conflict: Optional[ModConflictInfo] = None
    _asset_keys: Optional[Set[str]] = field(default=None, repr=False, compare=False)
    _internal_dup_keys: Optional[Set[str]] = field(default=None, repr=False, compare=False)
    _key_files: Optional[Dict[str, List[Path]]] = field(default=None, repr=False, compare=False)

    @property
    def display_label(self) -> str:
        if self.category and self.category != ROOT_CATEGORY_LABEL:
            return f"{self.category} / {self.name}"
        return self.name

    @property
    def size_text(self) -> str:
        mb = self.size_bytes / (1024.0 * 1024.0)
        if mb >= 1.0:
            return f"{mb:.1f} MB"
        kb = self.size_bytes / 1024.0
        return f"{kb:.0f} KB"


def _strip_disable(name: str) -> Tuple[str, bool]:
    if name.startswith(DISABLE_PREFIX):
        return name[len(DISABLE_PREFIX) :], False
    return name, True


def _load_declared_categories(library_root: Path) -> Set[str]:
    meta_path = library_root / CATEGORY_META_FILE
    if not meta_path.is_file():
        return set()
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return {str(x).strip() for x in raw if str(x).strip()}
    except Exception:
        pass
    return set()


def _save_declared_categories(library_root: Path, categories: Set[str]) -> None:
    library_root.mkdir(parents=True, exist_ok=True)
    meta_path = library_root / CATEGORY_META_FILE
    cleaned = sorted(c for c in categories if c and c != ROOT_CATEGORY_LABEL)
    meta_path.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")


def _looks_like_mod_dir(folder: Path) -> bool:
    """Heuristic to distinguish a Mod directory from a Category directory."""
    if not folder.is_dir():
        return False
    try:
        children = list(folder.iterdir())
    except OSError:
        return False

    if not children:
        return False

    for child in children:
        low = child.name.lower()
        if child.is_file():
            if (
                low in _MOD_MARKER_FILES
                or child.suffix.lower() in _MOD_ASSET_EXTS
                or (child.suffix.lower() == ".txt" and low.startswith("char_"))
            ):
                return True
        elif child.is_dir() and low in _MOD_SUBDIR_NAMES:
            return True
    return False


_BASE_ELITE_KEY_RE = re.compile(r"(char_\d+_[a-z0-9]+)[#_]([12])$", re.IGNORECASE)
_CHAR_ID_RE = re.compile(r"(char_\d+_[a-z0-9]+)", re.IGNORECASE)


def _normalize_m4a_asset_key(stem: str) -> str:
    """Normalize M4A asset stems so #1/#2 and _1/_2 on base elite forms match identically."""
    low = stem.strip().lower()
    return _BASE_ELITE_KEY_RE.sub(r"\1_\2", low)


def _parse_mod_ini_meta(ini_path: Path) -> Tuple[str, str]:
    """Read (ini_type, character_id) from a M4A mod.ini file."""
    ini_type = ""
    ini_char = ""
    try:
        txt = ini_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", ""
    for line in txt.splitlines():
        ls = line.strip()
        if not ls or ls.startswith(("#", ";")) or "=" not in ls:
            continue
        k_part, v_part = ls.split("=", 1)
        k_low = k_part.strip().lower()
        v_val = v_part.split("#", 1)[0].strip().strip('"').lower()
        if k_low == "text_type":
            ini_type = f"text:{v_val}"
        elif k_low == "type" and not ini_type:
            ini_type = v_val
        elif k_low == "character":
            ini_char = v_val
    return ini_type, ini_char


def _inspect_mod_stats_and_keys(
    folder: Path,
    collect_keys: bool = True,
) -> Tuple[List[str], int, int, Set[str], Set[str], Dict[str, List[Path]]]:
    """Single-pass scan of a Mod folder for content tags, file stats, and active M4A asset keys.

    Skips nested DISABLE_ directories when collecting active conflict keys (matching M4A).
    """
    tags_found: List[str] = []
    has_illust = False
    has_dyn_illust = False
    has_spine = False
    has_voice = False
    has_archive = False
    has_home_ui = False
    has_direct_text = False
    has_ab = False
    file_count = 0
    total_size = 0

    seen_keys: Set[str] = set()
    internal_dups: Set[str] = set()
    key_files: Dict[str, List[Path]] = {}
    # Inherit mod.ini metadata from parent directory to child directories (e.g. voice_audio/mod.ini -> wav/)
    dir_meta: Dict[Path, Tuple[str, str]] = {}

    def _add_key(k: str, fp: Path) -> None:
        if k in seen_keys:
            internal_dups.add(k)
        else:
            seen_keys.add(k)
        key_files.setdefault(k, []).append(fp)

    for root_str, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        root_p = Path(root_str)
        rel_parts = root_p.relative_to(folder).parts
        parts_low = [p.lower() for p in rel_parts]
        in_disabled_sub = any(p.startswith(DISABLE_PREFIX) for p in rel_parts)
        rlow = root_str.lower().replace("\\", "/")

        # Inherit parent mod.ini metadata, overridden if this directory has its own mod.ini
        parent_meta = dir_meta.get(root_p.parent, ("", ""))
        ini_type, ini_char = parent_meta
        for fn in files:
            if fn.lower() == "mod.ini":
                t_val, c_val = _parse_mod_ini_meta(root_p / fn)
                if t_val:
                    ini_type = t_val
                if c_val:
                    ini_char = c_val
                if ini_type == "text:archive":
                    has_archive = True
                elif ini_type == "text:direct_match":
                    has_direct_text = True
                elif ini_type in ("text:voice", "audio"):
                    has_voice = True
                elif ini_type in ("assetbundle", "ui"):
                    has_ab = True
                break
        dir_meta[root_p] = (ini_type, ini_char)

        for fn in sorted(files, key=lambda s: s.lower()):
            fp = root_p / fn
            try:
                total_size += fp.stat().st_size
            except OSError:
                pass
            file_count += 1
            low = fn.lower()
            stem = Path(fn).stem

            if (
                "dyn_illust_" in low
                or "entry_dyn_illust_" in low
                or "dyn_portrait_" in low
            ) and (low.endswith((".skel", ".json", ".atlas", ".png"))):
                has_dyn_illust = True
            elif low.endswith(".skel") or low.endswith(".atlas") or "/spine" in rlow:
                has_spine = True
            elif low.endswith(".wav") or "/voice" in rlow:
                has_voice = True
            elif "/archive" in rlow:
                has_archive = True
            elif low.endswith(".ab"):
                has_ab = True
            elif low.endswith(".png") and (
                low.startswith("bg_")
                or low.startswith("tm_")
                or low.startswith("namecardstyle_")
                or low.startswith("avg_")
            ):
                has_home_ui = True
            elif low.endswith(".png") and (
                "illust_" in low
                or "charportraits_" in low
                or "charavatars_" in low
                or "/illustration" in rlow
            ):
                has_illust = True

            if not collect_keys or in_disabled_sub:
                continue

            if low.endswith(".png"):
                s_low = stem.lower()
                if (
                    s_low.startswith("illust_")
                    or s_low.startswith("charportraits_")
                    or s_low.startswith("charavatars_")
                ):
                    _add_key(_normalize_m4a_asset_key(s_low), fp)
                elif (
                    s_low.startswith("bg_")
                    or s_low.startswith("tm_")
                    or s_low.startswith("namecardstyle_")
                    or s_low.startswith("avg_")
                ):
                    _add_key(f"ui:{s_low}", fp)
            elif low.endswith(".skel"):
                _add_key(f"spine:{_normalize_m4a_asset_key(stem)}", fp)
            elif low.endswith(".ab"):
                if "bundles" in parts_low:
                    bidx = parts_low.index("bundles")
                    rel_ab = "/".join(parts_low[bidx + 1 :] + [low])
                else:
                    rel_ab = low
                _add_key(f"ab:{rel_ab}", fp)
            elif low.endswith(".txt"):
                if "archive" in parts_low or ini_type == "text:archive":
                    _add_key(f"archive:{stem.lower()}", fp)
                elif (
                    "voice" in parts_low
                    or "voice_text" in parts_low
                    or ini_type == "text:voice"
                    or "语音" in rlow
                ):
                    _add_key(f"voice_text:{stem.lower()}", fp)
            elif low.endswith(".wav"):
                # Only track voice audio collisions when bound to a specific character via mod.ini or filename
                cid = ini_char
                if not cid:
                    cm = _CHAR_ID_RE.search(stem)
                    if cm:
                        cid = cm.group(1).lower()
                if cid:
                    _add_key(f"voice_audio:{cid}:{stem.lower()}", fp)

    if has_illust:
        tags_found.append("立绘")
    if has_dyn_illust:
        tags_found.append("动态立绘")
    if has_spine:
        tags_found.append("小人")
    if has_voice:
        tags_found.append("语音")
    if has_archive:
        tags_found.append("档案")
    if has_home_ui:
        tags_found.append("主界面/UI")
    if has_direct_text:
        tags_found.append("显示文本")
    if has_ab:
        tags_found.append("AB")
    if not tags_found:
        tags_found.append("资源")
    return tags_found, file_count, total_size, seen_keys, internal_dups, key_files


def _inspect_mod_stats(folder: Path) -> Tuple[List[str], int, int]:
    """Scan a Mod folder to summarize its content tags, file count, and total size."""
    tags, fcnt, sz, _keys, _dups, _kfiles = _inspect_mod_stats_and_keys(folder, collect_keys=False)
    return tags, fcnt, sz


def _collect_mod_asset_keys(folder: Path) -> Tuple[Set[str], Set[str], Dict[str, List[Path]]]:
    """Collect active M4A replacement asset keys and file paths inside one enabled Mod folder."""
    _tags, _fcnt, _sz, keys, dups, kfiles = _inspect_mod_stats_and_keys(folder, collect_keys=True)
    return keys, dups, kfiles


def _pick_preview_for_keys(key_files: Optional[Dict[str, List[Path]]], shared_keys: List[str], pick_index: int = 0) -> Optional[Path]:
    """Pick the best PNG preview file (illust > portrait > avatar) for a list of conflicting keys."""
    if not key_files:
        return None
    priority_prefixes = ("illust_", "charportraits_", "charavatars_")
    for pref in priority_prefixes:
        for k in shared_keys:
            if k.startswith(pref):
                paths = key_files.get(k) or []
                if len(paths) > pick_index and paths[pick_index].suffix.lower() == ".png":
                    return paths[pick_index]
                if paths and paths[0].suffix.lower() == ".png":
                    return paths[0]
    # Fallback: any PNG inside key_files for the shared keys
    for k in shared_keys:
        for p in key_files.get(k) or []:
            if p.suffix.lower() == ".png":
                return p
    return None


def _ensure_mod_keys(mod: ManagedModItem) -> Tuple[Set[str], Set[str], Dict[str, List[Path]]]:
    if mod._asset_keys is None or mod._internal_dup_keys is None or mod._key_files is None:
        keys, dups, kfiles = _collect_mod_asset_keys(mod.path)
        mod._asset_keys = keys
        mod._internal_dup_keys = dups
        mod._key_files = kfiles
    return mod._asset_keys, mod._internal_dup_keys, mod._key_files


def detect_mod_conflicts(
    mods: List[ManagedModItem],
    library_root: Optional[str | Path] = None,
) -> Dict[Path, ModConflictInfo]:
    """Detect M4A asset key conflicts among all currently ENABLED mods.

    Follows M4A's alphabetical directory scan order so the earlier-scanned mod
    is marked as winning (taking effect) and later duplicates are marked as overridden.
    Disabled mods are never considered conflicting.
    """
    enabled_mods = [m for m in mods if m.enabled and m.path.is_dir()]
    if not enabled_mods:
        for m in mods:
            m.conflict = None
        return {}

    root_p = Path(library_root).resolve() if library_root else None

    def _scan_order_key(item: ManagedModItem) -> str:
        try:
            if root_p is not None:
                return str(item.path.resolve().relative_to(root_p)).replace("\\", "/").lower()
        except Exception:
            pass
        return str(item.path).replace("\\", "/").lower()

    ordered = sorted(enabled_mods, key=_scan_order_key)

    first_owner: Dict[str, ManagedModItem] = {}
    pair_keys: Dict[Tuple[Path, Path], List[str]] = {}
    internal_by_path: Dict[Path, List[str]] = {}
    by_path: Dict[Path, ManagedModItem] = {m.path: m for m in ordered}

    for mod in ordered:
        keys, internal_dups, _kfiles = _ensure_mod_keys(mod)
        if internal_dups:
            internal_by_path[mod.path] = sorted(internal_dups)
        for k in sorted(keys):
            owner = first_owner.get(k)
            if owner is None:
                first_owner[k] = mod
            elif owner.path != mod.path:
                pair_keys.setdefault((owner.path, mod.path), []).append(k)

    conflicts: Dict[Path, ModConflictInfo] = {}
    for (win_p, lose_p), shared in pair_keys.items():
        win_mod = by_path[win_p]
        lose_mod = by_path[lose_p]
        conflicts.setdefault(win_p, ModConflictInfo()).peer_conflicts.append(
            (lose_mod.display_label, shared, True)
        )
        conflicts.setdefault(lose_p, ModConflictInfo()).peer_conflicts.append(
            (win_mod.display_label, shared, False)
        )

    for p, dups in internal_by_path.items():
        conflicts.setdefault(p, ModConflictInfo()).internal_keys.extend(dups)

    for m in mods:
        info = conflicts.get(m.path)
        m.conflict = info if (info and info.has_conflict) else None

    return conflicts


def build_conflict_groups(
    mods: List[ManagedModItem],
    library_root: Optional[str | Path] = None,
) -> List[ConflictGroup]:
    """Build actionable side-by-side ConflictGroup entries for all currently conflicting enabled mods."""
    enabled_mods = [m for m in mods if m.enabled and m.path.is_dir()]
    if not enabled_mods:
        return []

    root_p = Path(library_root).resolve() if library_root else None

    def _scan_order_key(item: ManagedModItem) -> str:
        try:
            if root_p is not None:
                return str(item.path.resolve().relative_to(root_p)).replace("\\", "/").lower()
        except Exception:
            pass
        return str(item.path).replace("\\", "/").lower()

    ordered = sorted(enabled_mods, key=_scan_order_key)
    first_owner: Dict[str, ManagedModItem] = {}
    pair_keys: Dict[Tuple[Path, Path], List[str]] = {}
    by_path: Dict[Path, ManagedModItem] = {m.path: m for m in ordered}
    groups: List[ConflictGroup] = []

    for mod in ordered:
        keys, internal_dups, kfiles = _ensure_mod_keys(mod)
        if internal_dups:
            dup_list = sorted(internal_dups)
            file_pairs: List[Tuple[Path, Path]] = []
            sub_dir: Optional[Path] = None
            for k in dup_list:
                fps = sorted(kfiles.get(k) or [], key=lambda p: (len(p.relative_to(mod.path).parts), str(p).lower()))
                if len(fps) >= 2:
                    file_pairs.append((fps[0], fps[1]))
                    if sub_dir is None:
                        rel_parts = fps[1].relative_to(mod.path).parts
                        if len(rel_parts) >= 2:
                            sub_dir = mod.path / rel_parts[0]
            win_img = file_pairs[0][0] if (file_pairs and file_pairs[0][0].suffix.lower() == ".png") else None
            diff_img = file_pairs[0][1] if (file_pairs and file_pairs[0][1].suffix.lower() == ".png") else None
            groups.append(
                ConflictGroup(
                    kind="internal",
                    shared_keys=dup_list,
                    winner=mod,
                    winner_preview=win_img,
                    loser=None,
                    loser_preview=diff_img,
                    internal_sub_dir=sub_dir,
                    internal_file_pairs=file_pairs,
                )
            )
        for k in sorted(keys):
            owner = first_owner.get(k)
            if owner is None:
                first_owner[k] = mod
            elif owner.path != mod.path:
                pair_keys.setdefault((owner.path, mod.path), []).append(k)

    for (win_p, lose_p), shared in pair_keys.items():
        win_mod = by_path[win_p]
        lose_mod = by_path[lose_p]
        groups.append(
            ConflictGroup(
                kind="peer",
                shared_keys=shared,
                winner=win_mod,
                winner_preview=_pick_preview_for_keys(win_mod._key_files, shared, 0),
                loser=lose_mod,
                loser_preview=_pick_preview_for_keys(lose_mod._key_files, shared, 0),
            )
        )
    return groups


def resolve_internal_diff_conflict(group: ConflictGroup, use_diff: bool = False) -> str:
    """Resolve an internal subfolder diff conflict (e.g. pc黍黍 vs pc黍黍/差分) without deleting any file.

    - use_diff=False: keep main folder version, disable the diff subfolder with DISABLE_.
    - use_diff=True: safely swap colliding files between main and diff, then disable the diff subfolder
      (so the diff art becomes active at main root while the original art is preserved in DISABLE_差分).
    """
    if group.kind != "internal" or group.internal_sub_dir is None:
        raise ValueError("该冲突项不是可自动处理的内部差分冲突。")
    sub_dir = group.internal_sub_dir
    if not sub_dir.is_dir():
        raise FileNotFoundError(f"未找到差分目录：{sub_dir}")

    if use_diff:
        for main_fp, diff_fp in group.internal_file_pairs:
            if not (main_fp.is_file() and diff_fp.is_file()):
                continue
            tmp_fp = main_fp.with_name(main_fp.name + ".ak_swap_tmp")
            main_fp.replace(tmp_fp)
            try:
                diff_fp.replace(main_fp)
                tmp_fp.replace(diff_fp)
            except Exception:
                # Roll back safely on failure
                if tmp_fp.exists() and not main_fp.exists():
                    tmp_fp.replace(main_fp)
                raise

    set_mod_enabled(sub_dir, False)
    if use_diff:
        return f"已将「{group.winner.name}」切换为差分版，原版文件已安全备份在 DISABLE_{sub_dir.name}"
    return f"已保留「{group.winner.name}」主版本，并停用差分目录 DISABLE_{sub_dir.name}"


def scan_mod_library(library_root: str | Path) -> Tuple[List[str], List[ManagedModItem]]:
    """Scan the Mod Library directory into (ordered_categories, list_of_mods).

    Structure supported:
      - `<library_root>/<Category>/<ModFolder>` (categorized mods)
      - `<library_root>/<ModFolder>` (root-level mods -> category '未分类')
    Reserved M4A directories ('logs', 'dump', 'bulletin', 'channel') are skipped.
    """
    root = Path(library_root)
    if not root.is_dir():
        return [], []

    declared = _load_declared_categories(root)
    categories: Set[str] = set()
    mods: List[ManagedModItem] = []

    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        base_name, parent_enabled = _strip_disable(child.name)
        if base_name.lower() in RESERVED_M4A_DIRS:
            continue

        is_declared_cat = base_name in declared
        if not is_declared_cat and _looks_like_mod_dir(child):
            tags, fcnt, sz, akeys, idups, kfiles = _inspect_mod_stats_and_keys(
                child, collect_keys=parent_enabled
            )
            mods.append(
                ManagedModItem(
                    name=base_name,
                    category=ROOT_CATEGORY_LABEL,
                    path=child,
                    enabled=parent_enabled,
                    tags=tags,
                    file_count=fcnt,
                    size_bytes=sz,
                    _asset_keys=akeys if parent_enabled else None,
                    _internal_dup_keys=idups if parent_enabled else None,
                    _key_files=kfiles if parent_enabled else None,
                )
            )
        else:
            # Treat as a Category directory containing mod subfolders
            categories.add(base_name)
            try:
                sub_dirs = sorted(
                    (p for p in child.iterdir() if p.is_dir() and not p.name.startswith(".")),
                    key=lambda p: p.name.lower(),
                )
            except OSError:
                sub_dirs = []
            for sub in sub_dirs:
                mod_name, sub_enabled = _strip_disable(sub.name)
                if mod_name.lower() in RESERVED_M4A_DIRS:
                    continue
                eff_enabled = parent_enabled and sub_enabled
                tags, fcnt, sz, akeys, idups, kfiles = _inspect_mod_stats_and_keys(
                    sub, collect_keys=eff_enabled
                )
                mods.append(
                    ManagedModItem(
                        name=mod_name,
                        category=base_name,
                        path=sub,
                        enabled=eff_enabled,
                        tags=tags,
                        file_count=fcnt,
                        size_bytes=sz,
                        _asset_keys=akeys if eff_enabled else None,
                        _internal_dup_keys=idups if eff_enabled else None,
                        _key_files=kfiles if eff_enabled else None,
                    )
                )

    for c in declared:
        if (root / c).is_dir() or (root / f"{DISABLE_PREFIX}{c}").is_dir():
            categories.add(c)

    ordered_cats = sorted(categories, key=lambda s: s.lower())
    if any(m.category == ROOT_CATEGORY_LABEL for m in mods):
        ordered_cats.append(ROOT_CATEGORY_LABEL)
    detect_mod_conflicts(mods, library_root=root)
    return ordered_cats, mods


# ---------------------------------------------------------------------------
# Category & Mod Operations (Create, Rename, Move, Toggle, Import, Delete)
# ---------------------------------------------------------------------------

def create_category(library_root: str | Path, category_name: str) -> Path:
    root = Path(library_root)
    safe = sanitize_filename(category_name, fallback="")
    if not safe or safe.lower() in RESERVED_M4A_DIRS or safe == ROOT_CATEGORY_LABEL:
        raise ValueError(f"分类名称不可用：{category_name}")
    cat_dir = root / safe
    cat_dir.mkdir(parents=True, exist_ok=True)
    declared = _load_declared_categories(root)
    declared.add(safe)
    _save_declared_categories(root, declared)
    return cat_dir


def rename_category(library_root: str | Path, old_name: str, new_name: str) -> Path:
    if old_name == ROOT_CATEGORY_LABEL:
        raise ValueError("「未分类」为根目录保留分组，无法重命名。")
    root = Path(library_root)
    safe_new = sanitize_filename(new_name, fallback="")
    if not safe_new or safe_new.lower() in RESERVED_M4A_DIRS or safe_new == ROOT_CATEGORY_LABEL:
        raise ValueError(f"新分类名不可用：{new_name}")

    src = root / old_name
    if not src.is_dir():
        src = root / f"{DISABLE_PREFIX}{old_name}"
    if not src.is_dir():
        raise FileNotFoundError(f"未找到分类目录：{old_name}")

    prefix = DISABLE_PREFIX if src.name.startswith(DISABLE_PREFIX) else ""
    dst = root / f"{prefix}{safe_new}"
    if dst.exists():
        raise FileExistsError(f"分类「{safe_new}」已存在。")
    src.rename(dst)

    declared = _load_declared_categories(root)
    declared.discard(old_name)
    declared.add(safe_new)
    _save_declared_categories(root, declared)
    return dst


def delete_category_if_empty(library_root: str | Path, category_name: str) -> None:
    if category_name == ROOT_CATEGORY_LABEL:
        raise ValueError("无法删除根目录「未分类」。")
    root = Path(library_root)
    target = root / category_name
    if not target.is_dir():
        target = root / f"{DISABLE_PREFIX}{category_name}"
    if target.is_dir():
        if any(target.iterdir()):
            raise RuntimeError(f"分类「{category_name}」不为空，请先移走或删除其中的模组。")
        target.rmdir()
    declared = _load_declared_categories(root)
    declared.discard(category_name)
    _save_declared_categories(root, declared)


def set_mod_enabled(mod_path: str | Path, enabled: bool) -> Path:
    """Enable or disable a Mod folder using M4A's native 'DISABLE_' prefix."""
    p = Path(mod_path)
    if not p.is_dir():
        raise FileNotFoundError(f"模组目录不存在：{p}")
    base_name, cur_enabled = _strip_disable(p.name)
    if cur_enabled == enabled:
        return p

    # If enabling a mod whose parent category has DISABLE_ prefix, also un-disable parent? No, leave category intact unless needed
    new_name = base_name if enabled else f"{DISABLE_PREFIX}{base_name}"
    dst = p.parent / new_name
    if dst.exists():
        raise FileExistsError(f"目标目录已存在：{dst.name}")
    try:
        p.rename(dst)
    except PermissionError as exc:
        raise PermissionError(
            f"无法切换「{base_name}」状态，可能有文件正在被游戏占用：\n{exc}"
        ) from exc
    return dst


def move_mod_to_category(library_root: str | Path, mod_path: str | Path, target_category: str) -> Path:
    """Move a Mod folder into another category (or root if target_category == ROOT_CATEGORY_LABEL)."""
    root = Path(library_root)
    src = Path(mod_path)
    if not src.is_dir():
        raise FileNotFoundError(f"模组目录不存在：{src}")

    if target_category == ROOT_CATEGORY_LABEL:
        dest_parent = root
    else:
        dest_parent = create_category(root, target_category)

    if src.parent.resolve() == dest_parent.resolve():
        return src

    dst = dest_parent / src.name
    if dst.exists():
        base, is_en = _strip_disable(src.name)
        idx = 2
        while dst.exists():
            cand = f"{base}_{idx}"
            dst = dest_parent / (cand if is_en else f"{DISABLE_PREFIX}{cand}")
            idx += 1

    shutil.move(str(src), str(dst))
    return dst


def delete_mod_folder(mod_path: str | Path) -> None:
    p = Path(mod_path)
    if p.is_dir():
        shutil.rmtree(p)


def import_mod_into_library(
    source_path: str | Path,
    library_root: str | Path,
    category: str = "默认分类",
    enabled: bool = True,
) -> Path:
    """Import an external Mod ZIP or Mod folder into the chosen category in the Mod Library."""
    src = Path(source_path)
    root = Path(library_root)
    if category and category != ROOT_CATEGORY_LABEL:
        dest_parent = create_category(root, category)
    else:
        root.mkdir(parents=True, exist_ok=True)
        dest_parent = root

    raw_name = sanitize_filename(src.stem if src.is_file() else src.name)
    raw_name, _ = _strip_disable(raw_name)
    folder_name = raw_name if enabled else f"{DISABLE_PREFIX}{raw_name}"
    dst = dest_parent / folder_name
    idx = 2
    while dst.exists():
        cand = f"{raw_name}_{idx}"
        dst = dest_parent / (cand if enabled else f"{DISABLE_PREFIX}{cand}")
        idx += 1

    if src.is_dir():
        shutil.copytree(src, dst)
        return dst

    if src.is_file() and src.suffix.lower() == ".zip":
        dst.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src, "r") as zf:
            members = [m for m in zf.infolist() if not m.filename.startswith("__MACOSX")]
            # Detect single top-level wrapper folder inside ZIP to avoid double nesting
            top_entries = {Path(m.filename).parts[0] for m in members if Path(m.filename).parts}
            strip_prefix: Optional[str] = None
            if len(top_entries) == 1:
                only = next(iter(top_entries))
                if all(len(Path(m.filename).parts) > 1 or m.is_dir() for m in members):
                    # Only unwrap if the inner folder itself looks like the mod root
                    strip_prefix = only
            for m in members:
                if m.is_dir():
                    continue
                parts = list(Path(m.filename).parts)
                if strip_prefix and parts and parts[0] == strip_prefix:
                    parts = parts[1:]
                if not parts:
                    continue
                # Guard against zip-slip path traversal
                rel = Path(*parts)
                target = (dst / rel).resolve()
                if not str(target).startswith(str(dst.resolve())):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(m.filename))
        return dst

    raise ValueError(f"不支持的模组导入格式：{src.name}（请选择 .zip 或模组文件夹）")


# ---------------------------------------------------------------------------
# Safe M4A config.ini Sync & Launcher
# ---------------------------------------------------------------------------

def read_m4a_config_value(m4a_dir: str | Path, key: str) -> str:
    cfg = Path(m4a_dir) / "config.ini"
    if not cfg.is_file():
        return ""
    pat = re.compile(rf"^\s*{re.escape(key)}\s*=\s*(.+?)\s*$", re.IGNORECASE)
    for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.lstrip().startswith(("#", ";")):
            continue
        m = pat.match(line)
        if m:
            return m.group(1).split("#", 1)[0].strip().strip('"')
    return ""


def sync_m4a_config_paths(
    m4a_dir: str | Path,
    mod_library_dir: str | Path,
    game_root: str | Path = "",
) -> Tuple[bool, str]:
    """Safely update ONLY mod_base_dir (and game_exe if empty) in M4A/config.ini, preserving all comments."""
    m4a_path = Path(m4a_dir)
    cfg = m4a_path / "config.ini"
    if not cfg.is_file():
        return False, f"未找到 M4A 配置文件：{cfg}"

    lib_path = Path(mod_library_dir).resolve()
    lib_path.mkdir(parents=True, exist_ok=True)

    # Create a one-time backup before ever modifying config.ini
    backup = m4a_path / "config.ini.akpacker.bak"
    orig_text = cfg.read_text(encoding="utf-8", errors="replace")
    if not backup.exists():
        backup.write_text(orig_text, encoding="utf-8")

    lines = orig_text.splitlines()
    mod_base_updated = False
    game_exe_val = ""
    if game_root:
        exe_cand = Path(game_root) / "Arknights.exe"
        if exe_cand.is_file():
            game_exe_val = str(exe_cand)

    new_lines: List[str] = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped.startswith(("#", ";")):
            if re.match(r"^mod_base_dir\s*=", stripped, re.IGNORECASE):
                new_lines.append(f"mod_base_dir = {lib_path}")
                mod_base_updated = True
                continue
            if game_exe_val and re.match(r"^game_exe\s*=\s*$", stripped, re.IGNORECASE):
                new_lines.append(f"game_exe = {game_exe_val}")
                continue
        new_lines.append(line)

    if not mod_base_updated:
        new_lines.insert(0, f"mod_base_dir = {lib_path}")

    cfg.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return True, f"已同步 M4A 模组根目录为：{lib_path}"


def launch_game_via_m4a(
    m4a_dir: str | Path,
    mod_library_dir: str | Path,
    game_root: str | Path = "",
) -> Tuple[bool, str]:
    """Sync mod_base_dir into M4A/config.ini and safely launch M4ALauncher.exe."""
    m4a_path = Path(m4a_dir)
    launcher = m4a_path / "M4ALauncher.exe"
    if not launcher.is_file():
        return False, f"未找到 M4ALauncher.exe：{launcher}\n请先在上方指定正确的 M4A 目录。"

    ok, msg = sync_m4a_config_paths(m4a_path, mod_library_dir, game_root=game_root)
    if not ok:
        return False, msg

    try:
        subprocess.Popen([str(launcher)], cwd=str(m4a_path))
    except Exception as exc:
        return False, f"启动 M4A 失败：{exc}"
    return True, f"已通过本地 M4A 启动游戏！\n模组库：{mod_library_dir}\n（进游戏后随时可按 F10 热刷新模组开关）"


# ---------------------------------------------------------------------------
# Panic Mode (Boss Key): Instant Disable All Enabled Mods & Exact Restore
# ---------------------------------------------------------------------------

def is_panic_mode_active(library_root: str | Path) -> bool:
    """Return True if a panic-hide snapshot is currently active for this Mod Library."""
    state_file = Path(library_root) / PANIC_STATE_FILE
    return state_file.is_file()


def panic_state_count(library_root: str | Path) -> int:
    state_file = Path(library_root) / PANIC_STATE_FILE
    if not state_file.is_file():
        return 0
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return len(data)
    except Exception:
        pass
    return 0


def panic_hide_all_mods(library_root: str | Path) -> Tuple[int, List[str]]:
    """Instantly disable all currently enabled mods by prefixing DISABLE_, saving snapshot for restore.

    Returns:
        (disabled_count, errors)
    """
    root = Path(library_root)
    if not root.is_dir():
        return 0, [f"模组库目录不存在：{root}"]

    _cats, mods = scan_mod_library(root)
    enabled_mods = [m for m in mods if m.enabled]

    snapshot_rel_paths: List[str] = []
    errors: List[str] = []
    for m in enabled_mods:
        try:
            new_path = set_mod_enabled(m.path, False)
            rel = str(new_path.relative_to(root))
            snapshot_rel_paths.append(rel)
        except Exception as exc:
            errors.append(f"{m.name}: {exc}")

    state_file = root / PANIC_STATE_FILE
    state_file.write_text(
        json.dumps(snapshot_rel_paths, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return len(snapshot_rel_paths), errors


def panic_restore_mods(library_root: str | Path) -> Tuple[int, List[str]]:
    """Restore ONLY the exact mods that were active before panic_hide_all_mods()."""
    root = Path(library_root)
    state_file = root / PANIC_STATE_FILE
    if not state_file.is_file():
        return 0, []

    try:
        rel_list = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(rel_list, list):
            rel_list = []
    except Exception:
        rel_list = []

    restored = 0
    errors: List[str] = []
    for rel in rel_list:
        p = root / str(rel)
        if not p.is_dir():
            continue
        try:
            set_mod_enabled(p, True)
            restored += 1
        except Exception as exc:
            errors.append(f"{p.name}: {exc}")

    try:
        state_file.unlink()
    except OSError:
        pass
    return restored, errors


def update_m4a_reload_hotkey(m4a_dir: str | Path, key_name: str = "F10") -> Tuple[bool, str]:
    """Safely update hotkey_reload in M4A/config.ini (used if user wants Boss Key to take over F10)."""
    m4a_path = Path(m4a_dir)
    cfg = m4a_path / "config.ini"
    if not cfg.is_file():
        return False, f"未找到 {cfg}"

    backup = m4a_path / "config.ini.akpacker.bak"
    orig_text = cfg.read_text(encoding="utf-8", errors="replace")
    if not backup.exists():
        backup.write_text(orig_text, encoding="utf-8")

    lines = orig_text.splitlines()
    updated = False
    new_lines: List[str] = []
    for line in lines:
        stripped = line.lstrip()
        if not stripped.startswith(("#", ";")) and re.match(r"^hotkey_reload\s*=", stripped, re.IGNORECASE):
            new_lines.append(f"hotkey_reload = {key_name}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"hotkey_reload = {key_name}")

    cfg.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return True, f"已将 M4A 内部热刷新键设为 {key_name}（下次重启游戏生效）"


# ---------------------------------------------------------------------------
# Batch ZIP Scanner & Smart Categorizer (for importing existing MODLAB ZIPs)
# ---------------------------------------------------------------------------

def discover_zip_mods_in_dir(folder: str | Path) -> List[Path]:
    """List all .zip mod archives inside a directory (e.g. M4A/mods or MODLAB/Mods)."""
    p = Path(folder)
    if not p.is_dir():
        return []
    return sorted(
        (f for f in p.iterdir() if f.is_file() and f.suffix.lower() == ".zip"),
        key=lambda f: f.name.lower(),
    )


def detect_zip_smart_category(zip_path: str | Path) -> str:
    """Inspect a Mod ZIP's file list to suggest a clean default category ('立绘'/'小人动态'/'语音档案'/'全套合集'/'AB整包')."""
    has_illust = False
    has_dyn_illust = False
    has_spine = False
    has_voice_arch = False
    has_ab = False
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for name in zf.namelist():
                low = name.lower()
                if low.endswith(".skel") or low.endswith(".atlas") or "/spine/" in low:
                    has_spine = True
                elif low.endswith(".wav") or "/archive/" in low or "/voice" in low or "语音" in name or "档案" in name:
                    has_voice_arch = True
                elif low.endswith(".ab"):
                    has_ab = True
                elif low.endswith(".png") and ("illust_" in low or "charportraits_" in low or "charavatars_" in low):
                    has_illust = True
    except Exception:
        return "默认分类"

    kinds = sum([has_illust, has_spine, has_voice_arch, has_ab])
    if kinds >= 2:
        return "全套合集"
    if has_voice_arch:
        return "语音档案"
    if has_spine:
        return "小人动态"
    if has_ab:
        return "AB整包"
    if has_illust:
        return "静态立绘"
    return "默认分类"
