"""Extract original Arknights Spine (chibi / dynamic illust) assets from local .ab bundles."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from PIL import Image

from app.naming import ModTargetSpec
from app.spine_ops import (
    SpineBundleSlot,
    SpineKind,
    classify_spine_kind_from_name,
    is_alpha_texture_stem,
    merge_rgb_and_alpha,
    parse_atlas_pages,
    spine_base_key,
    strip_alpha_suffix,
)


def _read_extra_length(data: bytearray, cur_pos: int, max_pos: int) -> Tuple[int, int]:
    total = 0
    while cur_pos < max_pos:
        b = data[cur_pos]
        total += b
        cur_pos += 1
        if b != 0xFF:
            break
    return total, cur_pos


def decompress_lz4ak(compressed_data: bytes, uncompressed_size: int) -> bytes:
    """Decompress Arknights custom LZ4AK block (mapped to Unity CompressionFlags.LZHAM)."""
    import lz4.block

    ip = 0
    op = 0
    buf = bytearray(compressed_data)
    n = len(buf)

    while ip < n:
        lit_len = buf[ip] & 0xF
        match_len = (buf[ip] >> 4) & 0xF
        buf[ip] = (lit_len << 4) | match_len
        ip += 1

        if lit_len == 0xF:
            extra, ip = _read_extra_length(buf, ip, n)
            lit_len += extra
        ip += lit_len
        op += lit_len
        if op >= uncompressed_size:
            break

        offset = (buf[ip] << 8) | buf[ip + 1]
        buf[ip] = offset & 0xFF
        buf[ip + 1] = (offset >> 8) & 0xFF
        ip += 2
        if match_len == 0xF:
            extra, ip = _read_extra_length(buf, ip, n)
            match_len += extra
        op += match_len + 4

    return lz4.block.decompress(buf, uncompressed_size)


def check_ab_dependencies() -> Tuple[bool, str]:
    """Check whether UnityPy and lz4 are available in the current Python runtime."""
    missing = []
    for mod in ("UnityPy", "lz4"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    if missing:
        return (
            False,
            f"缺少 AB 解包依赖：{', '.join(missing)}。请运行：pip install UnityPy lz4",
        )
    return True, "OK"


def _find_ab_in_dirs(dirs: List[Path], stem: str) -> Optional[Path]:
    """Find `<stem>.ab` or hot-updated `<stem>.<6hex>.ab` across search directories."""
    hex_pat = re.compile(rf"^{re.escape(stem)}(?:\.[0-9a-fA-F]{{6}})?\.ab$", re.IGNORECASE)
    for d in dirs:
        if not d.is_dir():
            continue
        exact = d / f"{stem}.ab"
        if exact.is_file():
            return exact
        for child in d.iterdir():
            if child.is_file() and hex_pat.match(child.name):
                return child
    return None


def locate_game_ab_files(game_root: str | Path, spec: ModTargetSpec) -> Dict[str, Path]:
    """Locate relevant local game .ab files for an operator's current variant (base / skin)."""
    data_root = Path(game_root) / "Arknights_Data"
    if not data_root.is_dir():
        return {}

    bases = [
        data_root / "PersistentData" / "Bundles",
        data_root / "StreamingAssets" / "AB" / "Windows",
    ]
    found: Dict[str, Path] = {}
    cid = spec.char_id.strip()

    if spec.variant in ("base_e1", "base_e2"):
        ab = _find_ab_in_dirs([b / "chararts" for b in bases], cid)
        if ab:
            found["chararts"] = ab
        dyn = _find_ab_in_dirs([b / "arts" / "dynchars" for b in bases], f"{cid}_2")
        if dyn:
            found["dynchars"] = dyn
    else:
        ab = _find_ab_in_dirs([b / "skinpack" for b in bases], cid)
        if ab:
            found["skinpack"] = ab
        skey = spec.resolved_skin_key
        if skey:
            dyn = _find_ab_in_dirs([b / "arts" / "dynchars" for b in bases], skey)
            if dyn:
                found["dynchars"] = dyn

    return found


@dataclass
class ExtractedSpineResult:
    source_abs: List[Path] = field(default_factory=list)
    slots: Dict[SpineKind, SpineBundleSlot] = field(default_factory=dict)
    saved_dir: Optional[Path] = None
    saved_files: List[Path] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _clean_unity_asset_name(name: str) -> str:
    low = name.lower()
    if low.endswith(".skel.bytes"):
        return name[:-6]
    if low.endswith(".atlas.txt"):
        return name[:-4]
    return name


def _asset_matches_skin_filter(name: str, container: str, skin_filter: str) -> bool:
    """Filter assets belonging to a specific skin inside multi-skin skinpack/<char_id>.ab."""
    if not skin_filter:
        return True
    key_low = skin_filter.lower()
    key_alt = key_low.replace("#", "_").replace("@", "_")
    hay = f"{name} {container}".lower().replace("@", "_")
    # Ensure exact token boundary (e.g. epoque#1 shouldn't match epoque#1b or epoque#10)
    pat = re.compile(rf"(^|[^a-z0-9]){re.escape(key_low)}([^a-z0-9]|$)")
    pat_alt = re.compile(rf"(^|[^a-z0-9]){re.escape(key_alt)}([^a-z0-9]|$)")
    return bool(pat.search(hay) or pat_alt.search(hay))


def _infer_kind_from_unity_context(go_name: str, asset_name: str, container: str) -> SpineKind:
    """Accurately classify SpineKind using GameObject name + Unity container + asset name.

    NOTE: Arknights containers always start with `dyn/...` (dynamic assets root), so we
    MUST NOT treat leading `dyn/` as dynamic illustration — only `arts/dynchars/` or
    `dyn_illust_` / `dyn_portrait_` indicate dynamic illustrations!
    """
    go_low = go_name.strip().lower()
    asset_low = asset_name.strip().lower()
    cont_low = container.strip().lower().replace("\\", "/")

    # 1. Explicit GameObject names inside battle prefab
    if go_low in ("back", "face_back") or "back" == go_low:
        return "battle_back"
    if go_low in ("front", "face_front") or "front" == go_low:
        return "battle_front"

    # 2. Building chibi
    if "/building/" in cont_low or asset_low.startswith("build_") or go_low.startswith("build_"):
        return "build"

    # 3. Dynamic illustration & entrance animation
    if (
        "dyn_illust_start" in cont_low
        or "dyn_start" in cont_low
        or asset_low.startswith(("entry_dyn_illust_", "start_dyn_illust_", "entrance_"))
        or "start" in go_low and ("dyn" in cont_low or "dynchars" in cont_low)
        or "entry" in go_low
    ):
        return "dyn_entry"
    if (
        "/dynchars/" in cont_low
        or asset_low.startswith(("dyn_illust_", "dyn_portrait_"))
        or go_low.startswith(("dyn_illust_", "dyn_portrait_"))
    ):
        return "dyn_illust"

    # 4. Battle container
    if "/battle/" in cont_low:
        if "back" in go_low or "back" in asset_low:
            return "battle_back"
        return "battle_front"

    # 5. General filename fallback
    inferred = classify_spine_kind_from_name(asset_name)
    if inferred:
        return inferred
    return "battle_front"


def _read_text_asset_bytes(obj) -> Tuple[str, bytes]:
    data = obj.read()
    name = _clean_unity_asset_name(str(getattr(data, "m_Name", "") or ""))
    script = getattr(data, "m_Script", None)
    if script is None:
        return name, b""
    raw = (
        script.encode("utf-8", "surrogateescape")
        if isinstance(script, str)
        else bytes(script)
    )
    return name, raw


def _read_material_textures(
    mat_obj,
    by_pid: Dict[int, object],
    merge_split_alpha: bool,
) -> Optional[Tuple[str, Image.Image, Optional[Image.Image]]]:
    """Extract (_MainTex, optional _AlphaTex) from a Unity Material via exact PathIDs."""
    try:
        m_tree = mat_obj.read_typetree()
    except Exception:
        return None
    tex_envs = m_tree.get("m_SavedProperties", {}).get("m_TexEnvs", [])
    items = tex_envs.items() if isinstance(tex_envs, dict) else tex_envs

    main_obj = None
    alpha_obj = None
    for k, v in items:
        if not isinstance(v, dict):
            continue
        tpid = v.get("m_Texture", {}).get("m_PathID")
        if not tpid or tpid not in by_pid:
            continue
        if k == "_MainTex":
            main_obj = by_pid[tpid]
        elif k in ("_AlphaTex", "_Alpha"):
            alpha_obj = by_pid[tpid]

    if main_obj is None:
        return None
    try:
        main_data = main_obj.read()
        main_name = f"{Path(str(getattr(main_data, 'm_Name', 'tex'))).stem}.png"
        main_img = main_data.image.convert("RGBA")
    except Exception:
        return None

    alpha_img = None
    if alpha_obj is not None:
        try:
            alpha_img = alpha_obj.read().image.convert("RGBA")
        except Exception:
            alpha_img = None

    if alpha_img is not None and merge_split_alpha:
        return main_name, merge_rgb_and_alpha(main_img, alpha_img), None
    return main_name, main_img, alpha_img


def _extract_slot_from_sda(
    sda_pid: int,
    kind: SpineKind,
    by_pid: Dict[int, object],
    merge_split_alpha: bool,
) -> Optional[SpineBundleSlot]:
    """Build a complete SpineBundleSlot directly from a SkeletonDataAsset MonoBehaviour."""
    sda_obj = by_pid.get(sda_pid)
    if sda_obj is None:
        return None
    try:
        sda_tree = sda_obj.read_typetree()
    except Exception:
        return None

    skel_pid = (sda_tree.get("skeletonJSON") or {}).get("m_PathID")
    atlas_refs = sda_tree.get("atlasAssets") or []
    if not skel_pid or skel_pid not in by_pid:
        return None

    skel_name, skel_bytes = _read_text_asset_bytes(by_pid[skel_pid])
    if not skel_bytes:
        return None
    skel_ext = ".json" if skel_name.lower().endswith(".json") else ".skel"

    slot = SpineBundleSlot(
        kind=kind,
        enabled=True,
        skel_bytes=skel_bytes,
        skel_ext=skel_ext,
        skel_source_name=skel_name,
    )

    for ar in atlas_refs:
        a_pid = ar.get("m_PathID") if isinstance(ar, dict) else None
        a_obj = by_pid.get(a_pid) if a_pid else None
        if a_obj is None:
            continue
        try:
            a_tree = a_obj.read_typetree()
        except Exception:
            continue
        af_pid = (a_tree.get("atlasFile") or {}).get("m_PathID")
        if af_pid and af_pid in by_pid and slot.atlas_text is None:
            af_name, af_bytes = _read_text_asset_bytes(by_pid[af_pid])
            slot.atlas_text = af_bytes.decode("utf-8", errors="replace")
            slot.atlas_source_name = af_name

        for mr in a_tree.get("materials") or []:
            m_pid = mr.get("m_PathID") if isinstance(mr, dict) else None
            m_obj = by_pid.get(m_pid) if m_pid else None
            if m_obj is None:
                continue
            tex_res = _read_material_textures(m_obj, by_pid, merge_split_alpha)
            if tex_res is not None:
                tname, timg, split_a = tex_res
                idx = len(slot.textures)
                slot.textures.append((tname, timg))
                if split_a is not None:
                    slot.alpha_textures[idx] = split_a

    return slot if slot.has_content() else None


def extract_spine_from_ab(
    ab_path: str | Path | bytes | bytearray,
    *,
    skin_filter: str = "",
    merge_split_alpha: bool = True,
) -> Dict[SpineKind, SpineBundleSlot]:
    """Extract all Spine skeleton + atlas + texture sets from one Arknights .ab file.

    Uses Unity PPtr graph (GameObject -> SkeletonAnimation/Graphic -> SkeletonDataAsset ->
    skeletonJSON + SpineAtlasAsset -> atlasFile + Material -> _MainTex/_AlphaTex) so
    Front, Back, Build, and Dynamic Illustration assets are never mixed up even when
    they share identical m_Name values.
    """
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)

    import UnityPy
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak

    env = UnityPy.load(bytes(ab_path) if isinstance(ab_path, (bytes, bytearray)) else str(ab_path))
    by_pid: Dict[int, object] = {obj.path_id: obj for obj in env.objects}

    # Map MonoBehaviour component path_id -> owning GameObject name
    comp_to_go_name: Dict[int, str] = {}
    for obj in env.objects:
        if obj.type.name != "GameObject":
            continue
        try:
            gd = obj.read()
        except Exception:
            continue
        gname = str(getattr(gd, "m_Name", "") or "")
        for comp_ref in getattr(gd, "m_Components", []) or []:
            cpid = getattr(comp_ref, "path_id", None)
            if cpid:
                comp_to_go_name[cpid] = gname

    slots: Dict[SpineKind, SpineBundleSlot] = {}
    processed_sdas: Set[int] = set()

    # Pass 1: Follow SkeletonAnimation / SkeletonGraphic MonoBehaviours (have GameObject context!)
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour":
            continue
        try:
            tree = obj.read_typetree()
        except Exception:
            continue
        sda_ref = tree.get("skeletonDataAsset")
        if not isinstance(sda_ref, dict):
            continue
        sda_pid = sda_ref.get("m_PathID")
        if not sda_pid or sda_pid in processed_sdas or sda_pid not in by_pid:
            continue

        sda_obj = by_pid[sda_pid]
        container = str(getattr(obj, "container", "") or getattr(sda_obj, "container", "") or "")
        go_name = comp_to_go_name.get(obj.path_id, "")
        sda_name = str(tree.get("m_Name") or "")
        try:
            sda_tree = sda_obj.read_typetree()
            sda_name = str(sda_tree.get("m_Name") or sda_name)
            skel_pid = (sda_tree.get("skeletonJSON") or {}).get("m_PathID")
            skel_name = (
                str(getattr(by_pid[skel_pid].read(), "m_Name", ""))
                if skel_pid and skel_pid in by_pid
                else sda_name
            )
        except Exception:
            skel_name = sda_name

        if not _asset_matches_skin_filter(skel_name, container, skin_filter):
            continue

        kind = _infer_kind_from_unity_context(go_name, skel_name, container)
        slot = _extract_slot_from_sda(sda_pid, kind, by_pid, merge_split_alpha)
        if slot is not None:
            processed_sdas.add(sda_pid)
            slots[kind] = slot

    # Pass 2: Catch standalone SkeletonDataAsset MonoBehaviours (e.g. build_* or dyn_illust_*)
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour" or obj.path_id in processed_sdas:
            continue
        try:
            tree = obj.read_typetree()
        except Exception:
            continue
        if "skeletonJSON" not in tree or "atlasAssets" not in tree:
            continue
        skel_pid = (tree.get("skeletonJSON") or {}).get("m_PathID")
        if not skel_pid or skel_pid not in by_pid:
            continue
        skel_name = str(getattr(by_pid[skel_pid].read(), "m_Name", "") or "")
        container = str(getattr(obj, "container", "") or "")
        if not _asset_matches_skin_filter(skel_name, container, skin_filter):
            continue

        kind = _infer_kind_from_unity_context("", skel_name, container)
        if kind == "battle_front" and "battle_front" in slots and "battle_back" not in slots:
            kind = "battle_back"
        slot = _extract_slot_from_sda(obj.path_id, kind, by_pid, merge_split_alpha)
        if slot is not None:
            processed_sdas.add(obj.path_id)
            if kind not in slots:
                slots[kind] = slot

    return slots


def _find_all_abs_in_dirs(dirs: List[Path], stem: str) -> List[Path]:
    """Find all matching `<stem>.ab` or `<stem>.<6hex>.ab` across search directories in priority order."""
    hex_pat = re.compile(rf"^{re.escape(stem)}(?:\.[0-9a-fA-F]{{6}})?\.ab$", re.IGNORECASE)
    found: List[Path] = []
    seen: Set[Path] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        exact = d / f"{stem}.ab"
        if exact.is_file() and exact.resolve() not in seen:
            found.append(exact)
            seen.add(exact.resolve())
        for child in sorted(d.iterdir()):
            if child.is_file() and hex_pat.match(child.name):
                rp = child.resolve()
                if rp not in seen:
                    found.append(child)
                    seen.add(rp)
    return found


def locate_illust_ab_candidates(
    game_root: str | Path,
    spec: ModTargetSpec,
    *,
    all_forms: bool = False,
) -> List[Tuple[str, Path]]:
    """Locate candidate .ab bundles containing static HD illustrations for an operator.

    Returns ordered `(bundle_kind, ab_path)` pairs checking PersistentData (hot updates) first,
    then StreamingAssets/AB/Windows.
    """
    data_root = Path(game_root) / "Arknights_Data"
    if not data_root.is_dir():
        return []

    bases = [
        data_root / "PersistentData" / "Bundles",
        data_root / "StreamingAssets" / "AB" / "Windows",
    ]
    cid = spec.char_id.strip()
    if not cid:
        return []

    results: List[Tuple[str, Path]] = []
    if all_forms:
        for p in _find_all_abs_in_dirs([b / "chararts" for b in bases], cid):
            results.append(("chararts", p))
        for p in _find_all_abs_in_dirs([b / "skinpack" for b in bases], cid):
            results.append(("skinpack", p))
        return results

    if spec.variant in ("base_e1", "base_e2"):
        for p in _find_all_abs_in_dirs([b / "chararts" for b in bases], cid):
            results.append(("chararts", p))
    else:
        for p in _find_all_abs_in_dirs([b / "skinpack" for b in bases], cid):
            results.append(("skinpack", p))
        for p in _find_all_abs_in_dirs([b / "chararts" for b in bases], cid):
            results.append(("chararts", p))
    return results


@dataclass
class ExtractedIllustAsset:
    """Single extracted native HD static illustration."""

    key: str  # e.g. char_002_amiya_2 or char_002_amiya_winter#1
    label: str  # Human-readable tag, e.g. 精二 / 皮肤(报童)
    image: Image.Image
    source_ab: Path
    merged_alpha: bool = False


@dataclass
class ExtractedIllustResult:
    source_abs: List[Path] = field(default_factory=list)
    primary_asset: Optional[ExtractedIllustAsset] = None
    assets: List[ExtractedIllustAsset] = field(default_factory=list)
    saved_dir: Optional[Path] = None
    saved_files: List[Path] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


_LOWRES_B_KEY_RE = re.compile(r"(?:_\d+|#\d+)b$", re.IGNORECASE)
_SAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|]+')


def _sanitize_filename_part(text: str) -> str:
    return _SAFE_FILENAME_RE.sub("_", (text or "").strip()).strip(" .")


def _norm_illust_key(name: str) -> str:
    s = (name or "").strip()
    if s.lower().endswith(".png"):
        s = s[:-4]
    if s.lower().startswith("illust_"):
        s = s[7:]
    return s.replace("@", "_").lower()


def _is_lowres_b_illust_key(key: str) -> bool:
    """Arknights ships 1024x1024 `<key>b` fallbacks alongside 2048+/HD `<key>` sprites."""
    return bool(_LOWRES_B_KEY_RE.search(key.strip()))


def _merge_illust_rgb_and_alpha(rgb_img: Image.Image, alpha_img: Image.Image) -> Image.Image:
    """Merge Arknights static illust RGB + separate _AlphaTex (supports grayscale RGB and Alpha8)."""
    rgb = rgb_img.convert("RGB")
    a_rgba = alpha_img.convert("RGBA")
    r_ch, _g, _b, a_ch = a_rgba.split()
    # Alpha8 textures store opacity in A while RGB stays 0; grayscale textures store opacity in RGB
    if a_ch.getextrema() != (255, 255) and r_ch.getextrema() == (0, 0):
        alpha = a_ch
    else:
        alpha = a_rgba.convert("L")
    if alpha.size != rgb.size:
        alpha = alpha.resize(rgb.size, Image.Resampling.BILINEAR)
    rr, gg, bb = rgb.split()
    return Image.merge("RGBA", (rr, gg, bb, alpha))


def _label_for_illust_key(key: str, char_id: str, skin_name_map: Optional[Dict[str, str]] = None) -> str:
    low = key.lower()
    cid_low = char_id.lower()
    if low == f"{cid_low}_1":
        return "精一"
    if low == f"{cid_low}_1+":
        return "精一(1+)"
    if low == f"{cid_low}_2":
        return "精二"
    if skin_name_map:
        sn = skin_name_map.get(low) or skin_name_map.get(_norm_illust_key(key))
        if sn:
            return sn
    if low.startswith(cid_low + "_"):
        return key[len(char_id) + 1 :]
    return key


def extract_illust_from_ab(
    ab_path: str | Path,
    *,
    target_key: str = "",
    char_id: str = "",
    skin_name_map: Optional[Dict[str, str]] = None,
    include_lowres_b: bool = False,
) -> List[ExtractedIllustAsset]:
    """Extract native HD static illustration(s) from one Arknights chararts/skinpack .ab file.

    Accurately handles both modern BC7 RGBA textures and legacy split `_MainTex` + `_AlphaTex`
    materials, while skipping 1024x1024 `*b` low-res fallbacks and chibi battle/building textures.
    """
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)

    import UnityPy
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak

    src_ab = Path(ab_path)
    env = UnityPy.load(str(src_ab))
    by_pid: Dict[int, object] = {obj.path_id: obj for obj in env.objects}

    # Index Materials: mat_pid -> (main_pid, alpha_pid), and main_pid -> alpha_pid
    mat_tex_by_pid: Dict[int, Tuple[Optional[int], Optional[int]]] = {}
    alpha_pid_by_main_pid: Dict[int, int] = {}
    for obj in env.objects:
        if obj.type.name != "Material":
            continue
        try:
            tree = obj.read_typetree()
        except Exception:
            continue
        tex_envs = tree.get("m_SavedProperties", {}).get("m_TexEnvs", [])
        items = tex_envs.items() if isinstance(tex_envs, dict) else tex_envs
        main_pid = None
        alpha_pid = None
        for k, v in items:
            if not isinstance(v, dict):
                continue
            tpid = (v.get("m_Texture") or {}).get("m_PathID")
            if not tpid or tpid not in by_pid:
                continue
            if k == "_MainTex":
                main_pid = tpid
            elif k in ("_AlphaTex", "_HGDynamicAlphaTex", "_Alpha"):
                alpha_pid = tpid
        if main_pid or alpha_pid:
            mat_tex_by_pid[obj.path_id] = (main_pid, alpha_pid)
            if main_pid and alpha_pid:
                alpha_pid_by_main_pid[main_pid] = alpha_pid

    # Index UIImage MonoBehaviours: sprite_pid -> mat_pid
    mat_pid_by_sprite_pid: Dict[int, int] = {}
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour":
            continue
        try:
            tree = obj.read_typetree()
        except Exception:
            continue
        if "m_Sprite" in tree and "m_Material" in tree:
            spid = (tree.get("m_Sprite") or {}).get("m_PathID")
            mpid = (tree.get("m_Material") or {}).get("m_PathID")
            if spid and mpid and mpid in mat_tex_by_pid:
                mat_pid_by_sprite_pid[spid] = mpid

    # Index standalone [alpha] Texture2Ds by stripped normalized stem (final fallback)
    alpha_obj_by_stem: Dict[str, object] = {}
    for obj in env.objects:
        if obj.type.name != "Texture2D":
            continue
        cont = str(getattr(obj, "container", "") or "").lower().replace("\\", "/")
        if "/battle/" in cont or "/building/" in cont:
            continue
        try:
            tname = str(getattr(obj.read(), "m_Name", "") or "")
        except Exception:
            continue
        if is_alpha_texture_stem(tname):
            base = _norm_illust_key(strip_alpha_suffix(tname))
            if base:
                alpha_obj_by_stem[base] = obj

    target_norm = _norm_illust_key(target_key) if target_key else ""
    target_alt = target_norm.replace("#", "_") if target_norm else ""

    def _matches_target(name: str) -> bool:
        if not target_norm:
            return True
        nk = _norm_illust_key(name)
        return nk == target_norm or nk.replace("#", "_") == target_alt

    assets: List[ExtractedIllustAsset] = []
    seen_keys: Set[str] = set()

    # Pass 1: Official static illustration Sprites inside dyn/arts/characters/...
    for obj in env.objects:
        if obj.type.name != "Sprite":
            continue
        cont = str(getattr(obj, "container", "") or "").lower().replace("\\", "/")
        if "/battle/" in cont or "/building/" in cont:
            continue
        try:
            sp = obj.read()
            sp_name = str(getattr(sp, "m_Name", "") or "").strip()
        except Exception:
            continue
        if not sp_name:
            continue
        if "/arts/characters/" not in cont and "illust_" not in cont and not target_norm:
            if not sp_name.lower().startswith("char_"):
                continue
        if not include_lowres_b and not target_norm and _is_lowres_b_illust_key(sp_name):
            continue
        if not _matches_target(sp_name):
            continue

        norm_key = _norm_illust_key(sp_name)
        if norm_key in seen_keys:
            continue

        # Locate Texture2D + optional Alpha Texture2D via Sprite -> UIImage Material -> Material -> name
        main_pid = None
        alpha_pid = None
        if hasattr(sp, "m_RD") and sp.m_RD is not None:
            if getattr(sp.m_RD, "texture", None):
                main_pid = getattr(sp.m_RD.texture, "path_id", None)
            if getattr(sp.m_RD, "alphaTexture", None):
                apid = getattr(sp.m_RD.alphaTexture, "path_id", None)
                if apid and apid in by_pid:
                    alpha_pid = apid

        mpid = mat_pid_by_sprite_pid.get(obj.path_id)
        if mpid and mpid in mat_tex_by_pid:
            m_main, m_alpha = mat_tex_by_pid[mpid]
            if not main_pid and m_main:
                main_pid = m_main
            if not alpha_pid and m_alpha:
                alpha_pid = m_alpha

        if not alpha_pid and main_pid and main_pid in alpha_pid_by_main_pid:
            alpha_pid = alpha_pid_by_main_pid[main_pid]

        if not main_pid or main_pid not in by_pid:
            continue
        try:
            main_img = by_pid[main_pid].read().image.convert("RGBA")
        except Exception:
            continue

        alpha_obj = by_pid.get(alpha_pid) if alpha_pid else alpha_obj_by_stem.get(norm_key)
        merged = False
        if alpha_obj is not None:
            try:
                alpha_img = alpha_obj.read().image
                main_img = _merge_illust_rgb_and_alpha(main_img, alpha_img)
                merged = True
            except Exception:
                pass

        seen_keys.add(norm_key)
        assets.append(
            ExtractedIllustAsset(
                key=sp_name,
                label=_label_for_illust_key(sp_name, char_id, skin_name_map),
                image=main_img,
                source_ab=src_ab,
                merged_alpha=merged,
            )
        )

    # Pass 2: Fallback to Texture2D directly (for stripped or custom .ab files without Sprite objects)
    if not assets:
        for obj in env.objects:
            if obj.type.name != "Texture2D":
                continue
            cont = str(getattr(obj, "container", "") or "").lower().replace("\\", "/")
            if "/battle/" in cont or "/building/" in cont:
                continue
            try:
                td = obj.read()
                tname = str(getattr(td, "m_Name", "") or "").strip()
            except Exception:
                continue
            if not tname or is_alpha_texture_stem(tname):
                continue
            if tname.lower().startswith("build_"):
                continue
            if not include_lowres_b and not target_norm and _is_lowres_b_illust_key(tname):
                continue
            if not _matches_target(tname):
                continue
            norm_key = _norm_illust_key(tname)
            if norm_key in seen_keys:
                continue
            try:
                main_img = td.image.convert("RGBA")
            except Exception:
                continue
            alpha_pid = alpha_pid_by_main_pid.get(obj.path_id)
            alpha_obj = by_pid.get(alpha_pid) if alpha_pid else alpha_obj_by_stem.get(norm_key)
            merged = False
            if alpha_obj is not None:
                try:
                    main_img = _merge_illust_rgb_and_alpha(main_img, alpha_obj.read().image)
                    merged = True
                except Exception:
                    pass
            seen_keys.add(norm_key)
            assets.append(
                ExtractedIllustAsset(
                    key=tname,
                    label=_label_for_illust_key(tname, char_id, skin_name_map),
                    image=main_img,
                    source_ab=src_ab,
                    merged_alpha=merged,
                )
            )

    return assets


def _target_illust_key_for_spec(spec: ModTargetSpec) -> str:
    cid = spec.char_id.strip()
    if spec.variant == "base_e1":
        return f"{cid}_1"
    if spec.variant == "base_e2":
        return f"{cid}_2"
    skey = spec.resolved_skin_key
    if not skey:
        raise ValueError("请先选择皮肤或输入皮肤后缀（如 winter#1）")
    return skey


def extract_and_save_operator_illust(
    game_root: str | Path,
    spec: ModTargetSpec,
    save_root: str | Path,
    *,
    all_forms: bool = False,
    custom_ab_path: Optional[str | Path] = None,
    skin_name_map: Optional[Dict[str, str]] = None,
) -> ExtractedIllustResult:
    """Extract native HD static illustration PNG(s) from local game .ab and save ready-to-edit PNGs.

    - Single form (`all_forms=False`, default): extracts the exact E1 / E2 / Skin HD PNG
      and saves directly into `save_root` as `<干员名>_<形态>_illust_<key>.png`.
    - All forms (`all_forms=True`): extracts E1, E2, and all skins of the operator into
      `save_root/<干员名>/`.
    - Custom `.ab` (`custom_ab_path` set): extracts all HD static illustrations from that `.ab`.
    """
    res = ExtractedIllustResult()

    if custom_ab_path:
        ab_candidates: List[Tuple[str, Path]] = [("custom", Path(custom_ab_path))]
        target_key = ""
    else:
        ab_candidates = locate_illust_ab_candidates(game_root, spec, all_forms=all_forms)
        target_key = "" if all_forms else _target_illust_key_for_spec(spec)

    if not ab_candidates:
        raise FileNotFoundError(
            f"未在本机游戏目录找到「{spec.display_label}」对应的立绘 .ab 文件。\n"
            f"请确认游戏目录设置正确（需包含 Arknights_Data 文件夹），或使用「从 .ab 提取」。"
        )

    seen_keys: Set[str] = set()
    for _kind, ab_path in ab_candidates:
        res.source_abs.append(ab_path)
        try:
            extracted = extract_illust_from_ab(
                ab_path,
                target_key=target_key,
                char_id=spec.char_id,
                skin_name_map=skin_name_map,
            )
            for asset in extracted:
                nk = _norm_illust_key(asset.key)
                if nk in seen_keys:
                    continue
                seen_keys.add(nk)
                res.assets.append(asset)
        except Exception as exc:
            res.warnings.append(f"读取 {ab_path.name} 失败：{exc}")
        # For single-form extraction, stop as soon as we found the target HD illustration
        if target_key and res.assets:
            break

    if not res.assets:
        hint = ""
        if spec.variant == "base_e2":
            hint = "\n提示：3★ 及以下干员没有精二立绘，请切换到「精一」后重试。"
        elif spec.variant == "skin":
            hint = "\n提示：请确认皮肤 ID 正确，且本机游戏已下载对应皮肤资源。"
        detail = "\n".join(res.warnings) if res.warnings else f"AB 内未找到匹配立绘（{target_key or '全部'}）。"
        raise RuntimeError(f"未提取到原版立绘：\n{detail}{hint}")

    res.primary_asset = res.assets[0]

    char_part = _sanitize_filename_part(spec.char_name or spec.char_id or "operator")
    if all_forms or custom_ab_path:
        sub_name = (
            _sanitize_filename_part(Path(custom_ab_path).stem)
            if custom_ab_path
            else char_part
        )
        out_dir = Path(save_root) / sub_name
    else:
        out_dir = Path(save_root)
    out_dir.mkdir(parents=True, exist_ok=True)
    res.saved_dir = out_dir

    for asset in res.assets:
        label_part = _sanitize_filename_part(asset.label)
        if not all_forms and not custom_ab_path and spec.variant == "skin" and spec.skin_name:
            label_part = _sanitize_filename_part(spec.skin_name)
        key_part = _sanitize_filename_part(asset.key)
        if custom_ab_path:
            fname = f"illust_{key_part}.png"
        elif label_part and label_part.lower() != key_part.lower():
            fname = f"{char_part}_{label_part}_illust_{key_part}.png"
        else:
            fname = f"{char_part}_illust_{key_part}.png"
        fp = out_dir / fname
        asset.image.save(fp, format="PNG")
        res.saved_files.append(fp)

    return res


def extract_and_save_operator_spine(
    game_root: str | Path,
    spec: ModTargetSpec,
    save_root: str | Path,
    *,
    custom_ab_path: Optional[str | Path] = None,
    merge_split_alpha: bool = True,
) -> ExtractedSpineResult:
    """Extract Spine assets from local game (or chosen .ab), save ready-to-edit files, and return slots."""
    res = ExtractedSpineResult()

    ab_targets: List[Tuple[str, Path]] = []
    if custom_ab_path:
        ab_targets.append(("custom", Path(custom_ab_path)))
    else:
        located = locate_game_ab_files(game_root, spec)
        for label, p in located.items():
            ab_targets.append((label, p))

    if not ab_targets:
        raise FileNotFoundError(
            f"未在本机游戏目录找到「{spec.display_label}」对应的 .ab 文件。\n"
            f"请确认游戏目录设置正确（需包含 Arknights_Data 文件夹），或手动选择 .ab 文件提取。"
        )

    skin_filter = spec.resolved_skin_key if (spec.variant == "skin" and not custom_ab_path) else ""

    for label, ab_path in ab_targets:
        res.source_abs.append(ab_path)
        flt = skin_filter if label == "skinpack" else ""
        try:
            extracted = extract_spine_from_ab(
                ab_path, skin_filter=flt, merge_split_alpha=merge_split_alpha
            )
            for k, slot in extracted.items():
                if k not in res.slots:
                    res.slots[k] = slot
        except Exception as exc:
            res.warnings.append(f"读取 {ab_path.name} 失败：{exc}")

    if not res.slots:
        detail = "\n".join(res.warnings) if res.warnings else "AB 内未找到匹配的 Spine 资源。"
        raise RuntimeError(f"提取未找到可用小人/动态立绘：\n{detail}")

    base_key = spine_base_key(spec)
    out_dir = Path(save_root) / base_key
    out_dir.mkdir(parents=True, exist_ok=True)
    res.saved_dir = out_dir

    for kind, slot in res.slots.items():
        raw_files, img_files = slot.build_outputs(spec, subdir="")
        for rel, data in raw_files.items():
            fp = out_dir / rel
            fp.write_bytes(data)
            res.saved_files.append(fp)
        for rel, pil_img in img_files.items():
            fp = out_dir / rel
            pil_img.save(fp, format="PNG")
            res.saved_files.append(fp)

    return res
