"""Zero-Footprint Categorized Asset Unpack Hub backend.

Scans local Arknights `.ab` directories lazily (0 MB written to disk!),
explains what each game resource category is and where it appears in-game,
inspects individual `.ab` contents on demand in memory (merging split `[alpha]` textures
and decoding AudioClip to in-memory WAV for instant playback), and only writes PNG/WAV
to disk when the user explicitly clicks Export.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Tuple

from PIL import Image

from app.ab_extractor import check_ab_dependencies, decompress_lz4ak
from app.exporter import sanitize_filename
from app.spine_ops import is_alpha_texture_stem, merge_rgb_and_alpha, strip_alpha_suffix

AssetMediaKind = Literal["image", "audio", "text"]

_HEX_AB_RE = re.compile(r"\.[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class AssetCategoryDef:
    """Metadata describing one extractable Arknights resource category."""

    key: str
    title: str
    badge: str  # e.g. "图像" / "音频" / "图像/文本"
    description: str  # What this resource is
    where_in_game: str  # Where players see/hear it in Arknights
    studio_hint: str  # Replacement tip or pointer to dedicated studio
    search_subdirs: Tuple[str, ...]  # Relative to Bundles/ or AB/Windows/
    filename_prefixes: Tuple[str, ...] = ()  # Optional lowercase filename prefix filter
    recursive: bool = True


# All extractable non-dedicated-studio categories (dedicated studios cover:
#   - 静态立绘/头像 -> 立绘工坊
#   - 战斗/基建小人/动态立绘 -> 小人/动态工坊
#   - 干员语音/档案 -> 语音/档案工坊
#   - 主界面背景/主题按钮/名片 -> 主界面工坊
#   - 干员技能图标/信物/技能/模组文本 -> 角色工坊
# )
ASSET_CATEGORIES: Tuple[AssetCategoryDef, ...] = (
    AssetCategoryDef(
        key="avg_bg",
        title="剧情场景背景 (AVG 背景)",
        badge="图像",
        description="主线与活动剧情演出时的全屏场景背景插画（如罗德岛舰桥、街道、废墟、室内等）。",
        where_in_game="剧情对话界面背景、关卡前后剧情演出。",
        studio_hint="M4A 替换提示：导出 PNG 后改图，命名为 avg_<原文件名>.png 放入任意启用模组目录即可生效。",
        search_subdirs=("avg/backgrounds",),
        recursive=True,
    ),
    AssetCategoryDef(
        key="avg_char",
        title="剧情人物差分立绘 (AVG 人物)",
        badge="图像",
        description="剧情演出中登场的 NPC 与干员多表情差分半身立绘（含大量未实装角色和剧情限定造型）。",
        where_in_game="剧情对话立绘栏、通讯头像与剧情插画。",
        studio_hint="M4A 替换提示：支持纯 PNG 覆盖，命名为 avg_<原文件名>.png；若需替换干员常驻立绘请前往「立绘工坊」。",
        search_subdirs=("avg/characters",),
        recursive=True,
    ),
    AssetCategoryDef(
        key="cg_gallery",
        title="剧情 CG 与过场插画",
        badge="图像",
        description="剧情高潮桥段的全屏精美 CG、活动宣传图以及档案图鉴收录的纪念插画。",
        where_in_game="剧情过场全屏 CG、情报处理室光影图鉴。",
        studio_hint="适合直接提取高清壁纸与二次创作参考；部分 AVG 插图也可用 avg_<key>.png 覆盖。",
        search_subdirs=("avg/imgs", "arts/ui/cggallery"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="bgm_music",
        title="游戏背景音乐 (BGM)",
        badge="音频",
        description="主界面旋律、活动大厅、关卡战斗、Boss 战与剧情演出的原声配乐（支持直接在线试听）。",
        where_in_game="主界面、作战关卡、活动主页、剧情演出与肉鸽界面。",
        studio_hint="点击右侧音频条目可直接试听（0 硬盘占用），也可导出无损 WAV 用于自制 BGM 替换包或收藏。",
        search_subdirs=("audio/sound_beta_2/music",),
        recursive=True,
    ),
    AssetCategoryDef(
        key="sfx_combat",
        title="技能与战斗音效 (SFX)",
        badge="音频",
        description="干员技能释放、武器攻击、命中反馈、敌人特殊技能以及剧情环境音效。",
        where_in_game="作战关卡战斗过程、技能开启瞬间与剧情演出。",
        studio_hint="可按干员代号或关键字搜索（如 skchr / atk / hit），支持即时试听与导出 WAV。",
        search_subdirs=(
            "audio/sound_beta_2/player",
            "audio/sound_beta_2/enemy",
            "audio/sound_beta_2/battleavg",
            "audio/sound_beta_2/environment",
        ),
        recursive=True,
    ),
    AssetCategoryDef(
        key="module_art",
        title="干员模组高清大图",
        badge="图像",
        description="干员专属模组（如 X/Y/Δ 模组）的专属艺术立绘与图标。",
        where_in_game="干员详情页 → 模组装配与模组故事页。",
        studio_hint="若要修改模组名称、故事与任务显示文案，请前往顶部工坊菜单中的「角色工坊」。",
        search_subdirs=("arts/ui/uniequipimg", "arts/ui/uniequiptype"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="items_icons",
        title="道具、材料与信物图标",
        badge="图像",
        description="龙门币、至纯源石、合成玉、精英化芯片/材料、干员信物与活动代币的高清图标。",
        where_in_game="仓库背包、关卡掉落结算、采购中心与干员潜能界面。",
        studio_hint="若要修改干员信物的名称或描述文字，请前往「角色工坊 → 干员信物」。",
        search_subdirs=("arts/items", "spritepack"),
        filename_prefixes=("item", "ui_item_", "ui_char_token"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="furniture",
        title="基建宿舍家具与主题封面",
        badge="图像",
        description="罗德岛宿舍各类单件家具图标、家具商店套装主题海报与装扮贴图。",
        where_in_game="基建宿舍装扮模式、家具商店与活动奖励预览。",
        studio_hint="适合提取高清家具素材或二次创作；不会在本地预缓存任何文件。",
        search_subdirs=("arts/ui/furnitureicons", "arts/ui/furnithemes", "arts/building/furniture"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="medals",
        title="光荣之路蚀刻章",
        badge="图像",
        description="活动蚀刻章、镀层蚀刻章、套组底板与纪念徽章高清素材。",
        where_in_game="个人名片展示墙、档案 → 光荣之路蚀刻章图鉴。",
        studio_hint="若要替换个人名片背景图，请前往顶部工坊菜单中的「主界面工坊 → 个人名片」。",
        search_subdirs=("arts/ui/medalicon", "arts/ui/medal"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="roguelike",
        title="集成战略 (肉鸽) 藏品与界面素材",
        badge="图像",
        description="傀影/水月/萨米/萨卡兹/界园等集成战略的收藏品图标、剧目节点图与结局插图。",
        where_in_game="集成战略(肉鸽)图鉴、节点事件与商店界面。",
        studio_hint="M4A 2.5+ 原生支持肉鸽 UI 替换（type=ui, ui_kind=rglktopic / spritepack）。",
        search_subdirs=("arts/ui/rogueliketopic", "spritepack"),
        filename_prefixes=("rogue", "ui_roguelike", "rl"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="player_avatar",
        title="博士个人头像",
        badge="图像",
        description="玩家可在个人名片与好友列表中自由切换的博士头像贴图。",
        where_in_game="主界面左上角个人资料、好友列表、助战选择界面。",
        studio_hint="可提取原版高清博士头像作参考或二创。",
        search_subdirs=("arts/ui/playeravatar",),
        recursive=True,
    ),
    AssetCategoryDef(
        key="enemies",
        title="敌方单位头像与贴图",
        badge="图像",
        description="普通敌人、精英怪与 Boss 的图鉴头像及部分贴图素材。",
        where_in_game="情报档案 → 敌方图鉴、关卡开始前的敌方情报栏。",
        studio_hint="可按敌人编号（如 enemy_1502）搜索并提取高清原图。",
        search_subdirs=("arts/enemies", "spritepack"),
        filename_prefixes=("enemy", "ui_enemy"),
        recursive=True,
    ),
    AssetCategoryDef(
        key="subprofession",
        title="职业与子职业分支图标",
        badge="图像",
        description="八大职业以及领主、解放者、行医、链术师等所有细分职业分支图标。",
        where_in_game="干员列表、干员详情页与编队界面。",
        studio_hint="纯净矢量风 PNG 图标，适合做攻略图、视频剪辑或 UI 二创。",
        search_subdirs=("arts/ui/subprofessionicon", "arts/ui/charprofession"),
        recursive=True,
    ),
)

ASSET_CATEGORY_BY_KEY: Dict[str, AssetCategoryDef] = {c.key: c for c in ASSET_CATEGORIES}


@dataclass
class AssetBundleEntry:
    """Lightweight index record for one `.ab` file on disk (no content read yet!)."""

    category_key: str
    logical_name: str  # stem without .6hex hash
    rel_path: str  # relative path inside AB root
    ab_path: Path
    size_bytes: int
    is_hot_update: bool = False

    @property
    def size_text(self) -> str:
        if self.size_bytes >= 1024 * 1024:
            return f"{self.size_bytes / (1024 * 1024):.2f} MB"
        return f"{max(1, self.size_bytes // 1024)} KB"


@dataclass
class InspectedAssetItem:
    """One asset discovered inside an opened `.ab` (Texture2D / Sprite / AudioClip)."""

    path_id: int
    name: str
    unity_type: str  # "Texture2D" / "Sprite" / "AudioClip"
    media_kind: AssetMediaKind
    detail: str  # e.g. "1920×1080" or "AudioClip"
    alpha_path_id: Optional[int] = None


def _logical_stem(filename: str) -> str:
    stem = _HEX_AB_RE.sub("", Path(filename).stem)
    if stem.lower().startswith("[uc]"):
        stem = stem[4:]
    return stem


def scan_category_bundles(
    game_root: str | Path,
    category_key: str,
) -> List[AssetBundleEntry]:
    """Scan local game directories for `.ab` files in one category (0 bytes written to disk)."""
    cat = ASSET_CATEGORY_BY_KEY.get(category_key)
    if cat is None or not game_root:
        return []
    data_root = Path(game_root) / "Arknights_Data"
    if not data_root.is_dir():
        return []

    roots: List[Tuple[Path, bool]] = [
        (data_root / "PersistentData" / "Bundles", True),
        (data_root / "StreamingAssets" / "AB" / "Windows", False),
    ]

    dedup: Dict[str, AssetBundleEntry] = {}
    prefixes = tuple(p.lower() for p in cat.filename_prefixes)

    for base, is_hot in roots:
        if not base.is_dir():
            continue
        for rel_sub in cat.search_subdirs:
            target = base / Path(rel_sub)
            if not target.is_dir():
                continue
            iterator = target.rglob("*.ab") if cat.recursive else target.iterdir()
            try:
                for fp in iterator:
                    if not fp.is_file() or fp.suffix.lower() != ".ab":
                        continue
                    fname_low = fp.name.lower()
                    # If this subdir is the shared `spritepack` folder, apply prefix filter strictly
                    if rel_sub.lower() == "spritepack" and prefixes:
                        if not any(fname_low.startswith(p) for p in prefixes):
                            continue
                    elif prefixes and not any(fname_low.startswith(p) for p in prefixes) and len(cat.search_subdirs) == 1:
                        continue

                    try:
                        rel_str = fp.relative_to(base).as_posix()
                    except ValueError:
                        rel_str = fp.name
                    logical = _logical_stem(fp.name)
                    dedup_key = f"{fp.parent.relative_to(base).as_posix().lower()}/{logical.lower()}"
                    if dedup_key in dedup:
                        continue
                    try:
                        sz = fp.stat().st_size
                    except OSError:
                        sz = 0
                    dedup[dedup_key] = AssetBundleEntry(
                        category_key=category_key,
                        logical_name=logical,
                        rel_path=rel_str,
                        ab_path=fp,
                        size_bytes=sz,
                        is_hot_update=is_hot,
                    )
            except OSError:
                continue

    return sorted(dedup.values(), key=lambda e: e.logical_name.lower())


def _ensure_lz4ak() -> None:
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak


def inspect_ab_entries(ab_path: str | Path) -> List[InspectedAssetItem]:
    """List inspectable images and audio clips inside one `.ab` without writing anything to disk."""
    _ensure_lz4ak()
    import UnityPy

    env = UnityPy.load(str(ab_path))

    # Pass 1: collect Texture2D and pair split [alpha] textures cleanly
    tex_items: List[Tuple[int, str, str]] = []
    alpha_by_base: Dict[str, int] = {}
    sprite_items: List[Tuple[int, str]] = []
    audio_items: List[Tuple[int, str]] = []

    for obj in env.objects:
        tname = obj.type.name
        if tname == "Texture2D":
            try:
                data = obj.read()
                name = str(getattr(data, "m_Name", "") or f"tex_{obj.path_id}").strip()
                w = int(getattr(data, "m_Width", 0) or 0)
                h = int(getattr(data, "m_Height", 0) or 0)
            except Exception:
                continue
            if is_alpha_texture_stem(name):
                alpha_by_base[strip_alpha_suffix(name).lower()] = obj.path_id
            else:
                tex_items.append((obj.path_id, name, f"{w}×{h}"))
        elif tname == "Sprite":
            try:
                name = str(obj.peek_name() or "").strip()
            except Exception:
                try:
                    name = str(getattr(obj.read(), "m_Name", "") or "").strip()
                except Exception:
                    name = ""
            if name:
                sprite_items.append((obj.path_id, name))
        elif tname == "AudioClip":
            try:
                name = str(obj.peek_name() or "").strip()
            except Exception:
                try:
                    name = str(getattr(obj.read(), "m_Name", "") or "").strip()
                except Exception:
                    name = ""
            audio_items.append((obj.path_id, name or f"audio_{obj.path_id}"))

    results: List[InspectedAssetItem] = []

    # If the bundle is a spritepack with many Sprites sharing a few atlas Texture2Ds, list Sprites first
    use_sprites_primary = len(sprite_items) > len(tex_items) and len(sprite_items) > 0
    if use_sprites_primary:
        seen_sp: set[str] = set()
        for pid, name in sorted(sprite_items, key=lambda x: x[1].lower()):
            if name.lower() in seen_sp:
                continue
            seen_sp.add(name.lower())
            results.append(
                InspectedAssetItem(
                    path_id=pid,
                    name=name,
                    unity_type="Sprite",
                    media_kind="image",
                    detail="Sprite 图标/切片",
                )
            )

    for pid, name, dim in sorted(tex_items, key=lambda x: x[1].lower()):
        a_pid = alpha_by_base.get(name.lower())
        detail = f"{dim} (含透明通道)" if a_pid is not None else dim
        results.append(
            InspectedAssetItem(
                path_id=pid,
                name=name,
                unity_type="Texture2D",
                media_kind="image",
                detail=detail,
                alpha_path_id=a_pid,
            )
        )

    for pid, name in sorted(audio_items, key=lambda x: x[1].lower()):
        results.append(
            InspectedAssetItem(
                path_id=pid,
                name=name,
                unity_type="AudioClip",
                media_kind="audio",
                detail="AudioClip (可试听/导出 WAV)",
            )
        )

    return results


def decode_ab_image(
    ab_path: str | Path,
    item: InspectedAssetItem,
) -> Image.Image:
    """Decode one inspected Sprite or Texture2D (auto-merging split alpha) in memory."""
    _ensure_lz4ak()
    import UnityPy

    env = UnityPy.load(str(ab_path))
    by_pid = {obj.path_id: obj for obj in env.objects}
    obj = by_pid.get(item.path_id)
    if obj is None:
        raise KeyError(f"AB 中未找到资源 path_id={item.path_id}")

    data = obj.read()
    img = data.image
    if img is None:
        raise RuntimeError(f"资源 {item.name} 无法解码为图片")
    rgba = img.convert("RGBA")

    if item.alpha_path_id is not None and item.alpha_path_id in by_pid:
        try:
            a_img = by_pid[item.alpha_path_id].read().image
            if a_img is not None:
                rgba = merge_rgb_and_alpha(rgba, a_img)
        except Exception:
            pass
    return rgba


def decode_ab_audio_wav(
    ab_path: str | Path,
    item: InspectedAssetItem,
) -> Tuple[str, bytes]:
    """Decode one AudioClip inside an `.ab` directly to in-memory WAV bytes (0 disk write)."""
    _ensure_lz4ak()
    import UnityPy

    env = UnityPy.load(str(ab_path))
    by_pid = {obj.path_id: obj for obj in env.objects}
    obj = by_pid.get(item.path_id)
    if obj is None:
        raise KeyError(f"AB 中未找到音频 path_id={item.path_id}")

    clip = obj.read()
    samples = getattr(clip, "samples", None) or {}
    if not samples:
        raise RuntimeError(f"音频 {item.name} 解码为空（请检查 fmod_toolkit 是否正常）")
    sample_name, wav_bytes = next(iter(samples.items()))
    out_name = sample_name if sample_name.lower().endswith(".wav") else f"{item.name}.wav"
    return out_name, bytes(wav_bytes)


def export_ab_items_to_dir(
    ab_path: str | Path,
    items: Sequence[InspectedAssetItem],
    out_dir: str | Path,
) -> List[Path]:
    """Export selected inspected assets from one `.ab` to PNG / WAV files on disk."""
    if not items:
        raise ValueError("请先勾选或选中至少一个资源再导出。")

    _ensure_lz4ak()
    import UnityPy

    env = UnityPy.load(str(ab_path))
    by_pid = {obj.path_id: obj for obj in env.objects}

    dest_dir = Path(out_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved: List[Path] = []
    used_names: set[str] = set()

    def _unique_path(base_stem: str, ext: str) -> Path:
        safe = sanitize_filename(base_stem, fallback="asset")
        cand = f"{safe}{ext}"
        n = 1
        while cand.lower() in used_names:
            cand = f"{safe}_{n}{ext}"
            n += 1
        used_names.add(cand.lower())
        return dest_dir / cand

    for item in items:
        obj = by_pid.get(item.path_id)
        if obj is None:
            continue
        try:
            if item.media_kind == "image":
                img = obj.read().image
                if img is None:
                    continue
                rgba = img.convert("RGBA")
                if item.alpha_path_id is not None and item.alpha_path_id in by_pid:
                    try:
                        a_img = by_pid[item.alpha_path_id].read().image
                        if a_img is not None:
                            rgba = merge_rgb_and_alpha(rgba, a_img)
                    except Exception:
                        pass
                fp = _unique_path(item.name, ".png")
                rgba.save(fp, format="PNG")
                saved.append(fp)
            elif item.media_kind == "audio":
                clip = obj.read()
                samples = getattr(clip, "samples", None) or {}
                for sample_name, wav_bytes in samples.items():
                    stem = Path(sample_name).stem or item.name
                    fp = _unique_path(stem, ".wav")
                    fp.write_bytes(bytes(wav_bytes))
                    saved.append(fp)
        except Exception:
            continue

    if not saved:
        raise RuntimeError("所选资源均未能成功解码导出。")
    return saved
