"""Extract official Arknights voice WAVs from local .ab bundles and archive/voice text from game tables or dumps."""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.ab_extractor import check_ab_dependencies, decompress_lz4ak
from app.config import DATA_DIR, KNOWN_MODLAB_ROOTS, resolve_data_file
from app.voice_archive_ops import (
    VOICE_GROUPS,
    VOICE_ORDER_INDEX,
    ArchiveEntry,
    VoiceAudioClip,
    VoiceLineEntry,
    match_voice_id_from_filename,
    parse_m4a_text_dump,
    serialize_archive_dump,
    serialize_voice_text_dump,
    voice_title_for_id,
)


HANDBOOK_TABLE_CACHE = DATA_DIR / "handbook_info_table.json"
CHARWORD_TABLE_CACHE = DATA_DIR / "charword_table.json"

HANDBOOK_TABLE_URLS = [
    "https://cdn.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/handbook_info_table.json",
    "https://fastly.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/handbook_info_table.json",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/handbook_info_table.json",
]

CHARWORD_TABLE_URLS = [
    "https://cdn.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/charword_table.json",
    "https://fastly.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/charword_table.json",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/charword_table.json",
]

_GROUP_TO_DIR: Dict[str, str] = {g: d for g, _label, d in VOICE_GROUPS}


@dataclass
class ExtractedVoiceResult:
    source_ab: Path
    voice_group: str
    clips: Dict[str, VoiceAudioClip] = field(default_factory=dict)
    saved_dir: Optional[Path] = None
    saved_files: List[Path] = field(default_factory=list)


@dataclass
class ExtractedTextResult:
    char_id: str
    archive_entries: List[ArchiveEntry] = field(default_factory=list)
    voice_lines: List[VoiceLineEntry] = field(default_factory=list)
    source_note: str = ""
    saved_dir: Optional[Path] = None
    saved_files: List[Path] = field(default_factory=list)


def locate_voice_ab(
    game_root: str | Path,
    char_id: str,
    voice_group: str = "Voice_CN",
    skin_key: str = "",
) -> Optional[Path]:
    """Locate an operator's voice .ab bundle inside Arknights_Data PersistentData or StreamingAssets."""
    root = Path(game_root)
    data_root = root / "Arknights_Data"
    if not data_root.is_dir():
        return None

    group_dir = _GROUP_TO_DIR.get(voice_group, "voice_cn")
    search_dirs = [
        data_root / "PersistentData" / "Bundles" / "audio" / "sound_beta_2" / group_dir,
        data_root / "Persistent" / "AssetBundles" / "Windows" / "audio" / "sound_beta_2" / group_dir,
        data_root / "StreamingAssets" / "AB" / "Windows" / "audio" / "sound_beta_2" / group_dir,
    ]

    stems_to_try: List[str] = []
    if skin_key:
        stems_to_try.append(skin_key.strip())
    if char_id:
        stems_to_try.append(char_id.strip())

    for stem in stems_to_try:
        hex_pat = re.compile(rf"^{re.escape(stem)}(?:\.[0-9a-fA-F]{{6}})?\.ab$", re.IGNORECASE)
        for d in search_dirs:
            if not d.is_dir():
                continue
            direct = d / f"{stem}.ab"
            if direct.is_file():
                return direct
            for cand in d.iterdir():
                if cand.is_file() and hex_pat.match(cand.name):
                    return cand
    return None


def extract_voice_from_ab(
    ab_path: str | Path,
    save_dir: Optional[str | Path] = None,
    voice_group: str = "Voice_CN",
    use_chinese_filenames: bool = True,
) -> ExtractedVoiceResult:
    """Unpack all AudioClip WAVs from a local Arknights voice .ab file."""
    ok, msg = check_ab_dependencies()
    if not ok:
        raise RuntimeError(msg)

    import UnityPy
    from UnityPy.enums import CompressionFlags
    from UnityPy.helpers import CompressionHelper

    CompressionHelper.DECOMPRESSION_MAP[CompressionFlags.LZHAM] = decompress_lz4ak

    src = Path(ab_path)
    if not src.is_file():
        raise FileNotFoundError(f"未找到语音 AB 文件：{src}")

    env = UnityPy.load(str(src))
    clips: Dict[str, VoiceAudioClip] = {}

    for obj in env.objects:
        if obj.type.name != "AudioClip":
            continue
        clip_obj = obj.read()
        raw_name = getattr(clip_obj, "m_Name", "") or ""
        try:
            samples = clip_obj.samples
        except Exception:
            continue
        if not isinstance(samples, dict) or not samples:
            continue
        sample_name, wav_bytes = next(iter(samples.items()))
        if not wav_bytes:
            continue

        vid = match_voice_id_from_filename(raw_name) or match_voice_id_from_filename(sample_name)
        if not vid:
            vid = Path(raw_name or sample_name).stem
        title = voice_title_for_id(vid)
        if use_chinese_filenames and title != vid:
            fname = f"{title}.wav"
        else:
            fname = f"{vid}.wav"

        clips[vid] = VoiceAudioClip(
            voice_id=vid,
            filename=fname,
            source_path="",
            wav_bytes=bytes(wav_bytes),
            enabled=True,
        )

    if not clips:
        raise RuntimeError(f"未能从 {src.name} 中解包出任何 WAV 语音（可能不是语音包或编码不支持）。")

    saved_dir_path: Optional[Path] = None
    saved_files: List[Path] = []
    if save_dir is not None:
        saved_dir_path = Path(save_dir)
        saved_dir_path.mkdir(parents=True, exist_ok=True)
        for vid in sorted(clips.keys(), key=lambda v: (VOICE_ORDER_INDEX.get(v, 999), v)):
            c = clips[vid]
            out_file = saved_dir_path / c.filename
            out_file.write_bytes(c.read_bytes())
            c.source_path = str(out_file)
            saved_files.append(out_file)

    return ExtractedVoiceResult(
        source_ab=src,
        voice_group=voice_group,
        clips=clips,
        saved_dir=saved_dir_path,
        saved_files=saved_files,
    )


def extract_operator_voice_from_game(
    game_root: str | Path,
    char_id: str,
    save_root: str | Path,
    voice_group: str = "Voice_CN",
    skin_key: str = "",
    custom_ab_path: Optional[str | Path] = None,
) -> ExtractedVoiceResult:
    """Find and unpack an operator's official voice bundle from local game files (or a custom .ab)."""
    if custom_ab_path:
        ab_path = Path(custom_ab_path)
    else:
        ab_path = locate_voice_ab(game_root, char_id, voice_group=voice_group, skin_key=skin_key)
        if ab_path is None:
            group_dir = _GROUP_TO_DIR.get(voice_group, "voice_cn")
            raise FileNotFoundError(
                f"未在本机游戏目录中找到 {char_id} 的 {voice_group} 语音包。\n"
                f"预期路径：Arknights_Data/PersistentData/Bundles/audio/sound_beta_2/{group_dir}/{char_id}.ab\n"
                f"请确认已在游戏内下载对应语种语音包，或点击「从 .ab 提取」手动指定语音 .ab 文件。"
            )

    out_dir = Path(save_root) / f"{char_id}_{_GROUP_TO_DIR.get(voice_group, 'voice_cn')}"
    return extract_voice_from_ab(ab_path, save_dir=out_dir, voice_group=voice_group)


# ---------------------------------------------------------------------------
# Operator Archive & Voice Subtitle Text Extraction (Local Dump + GameData Table)
# ---------------------------------------------------------------------------

def _download_json_with_fallback(urls: List[str], timeout: int = 25) -> Optional[dict]:
    headers = {"User-Agent": "ArknightsModPacker/1.0"}
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
    return None


def _find_local_m4a_dump_txt(kind: str, char_id: str) -> Optional[Path]:
    """Check if M4A has already dumped text/archive/<char_id>.txt or text/voice/<char_id>.txt."""
    for root in KNOWN_MODLAB_ROOTS:
        for rel in (
            Path("game/arknights/morden_dependency/M4A/mods/dump/text") / kind / f"{char_id}.txt",
            Path("game/arknights/mods/dump/text") / kind / f"{char_id}.txt",
        ):
            cand = root / rel
            if cand.is_file():
                return cand
    return None


def _parse_archive_from_handbook_dict(char_id: str, handbook_data: dict) -> List[ArchiveEntry]:
    hdict = handbook_data.get("handbookDict", handbook_data)
    char_entry = hdict.get(char_id)
    if not isinstance(char_entry, dict):
        return []
    story_audio = char_entry.get("storyTextAudio")
    if not isinstance(story_audio, list):
        return []

    results: List[ArchiveEntry] = []
    for idx, section in enumerate(story_audio):
        if not isinstance(section, dict):
            continue
        title = str(section.get("storyTitle") or f"档案条目{idx}").strip()
        stories = section.get("stories") or []
        parts: List[str] = []
        for st in stories:
            if isinstance(st, dict) and st.get("storyText"):
                parts.append(str(st["storyText"]).strip())
        detail = "\n\n".join(parts)
        results.append(
            ArchiveEntry(
                bar=0,
                entry=idx,
                entry_title=title,
                title_src=title,
                title_text=title,
                detail_src=detail,
                detail_text=detail,
            )
        )
    return results


def _parse_voice_from_charword_dict(char_id: str, charword_data: dict) -> List[VoiceLineEntry]:
    words = charword_data.get("charWords", charword_data)
    if not isinstance(words, dict):
        return []

    matched: List[Tuple[int, VoiceLineEntry]] = []
    for key, val in words.items():
        if not isinstance(val, dict):
            continue
        wkey = str(val.get("wordKey") or "")
        cid = str(val.get("charId") or "")
        if wkey != char_id and cid != char_id:
            continue
        vid = str(val.get("voiceId") or "").strip()
        if not vid:
            continue
        vtitle = str(val.get("voiceTitle") or voice_title_for_id(vid)).strip()
        vtext = str(val.get("voiceText") or "").strip()
        cwid = str(val.get("charWordId") or key or f"{char_id}_{vid}").strip()
        vindex = int(val.get("voiceIndex") or VOICE_ORDER_INDEX.get(vid, 999))
        matched.append(
            (
                vindex,
                VoiceLineEntry(
                    voice_id=vid,
                    voice_title=vtitle,
                    src=vtext,
                    text=vtext,
                    char_word_id=cwid,
                    word_key=wkey or char_id,
                    char_id=cid or char_id,
                ),
            )
        )

    matched.sort(key=lambda pair: (pair[0], VOICE_ORDER_INDEX.get(pair[1].voice_id, 999), pair[1].voice_id))
    return [entry for _, entry in matched]


def extract_operator_text_data(
    char_id: str,
    save_root: Optional[str | Path] = None,
    sync_online_if_missing: bool = True,
    force_online: bool = False,
) -> ExtractedTextResult:
    """Extract an operator's official archive and voice subtitle text.

    Priority:
      1. Local cached handbook_info_table.json / charword_table.json (or online sync from ArknightsGameData)
      2. Local M4A dump/text/{archive,voice}/<char_id>.txt fallback
    """
    cid = char_id.strip()
    if not cid:
        raise ValueError("请先选择干员。")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    archive_entries: List[ArchiveEntry] = []
    voice_lines: List[VoiceLineEntry] = []
    notes: List[str] = []

    # 1. Handbook (Archive) table
    handbook_data = None
    hb_path = resolve_data_file("handbook_info_table.json")
    if not force_online and hb_path.is_file():
        try:
            handbook_data = json.loads(hb_path.read_text(encoding="utf-8"))
        except Exception:
            handbook_data = None
    if handbook_data is None and (sync_online_if_missing or force_online):
        handbook_data = _download_json_with_fallback(HANDBOOK_TABLE_URLS)
        if handbook_data is not None:
            HANDBOOK_TABLE_CACHE.write_text(
                json.dumps(handbook_data, ensure_ascii=False), encoding="utf-8"
            )
            notes.append("已在线缓存官方档案表")
    if handbook_data is not None:
        archive_entries = _parse_archive_from_handbook_dict(cid, handbook_data)
        if archive_entries:
            notes.append(f"官方档案 {len(archive_entries)} 节")

    # Fallback to local M4A archive dump if missing
    if not archive_entries:
        dump_a = _find_local_m4a_dump_txt("archive", cid)
        if dump_a is not None:
            _b, _g, arch, _v = parse_m4a_text_dump(dump_a.read_text(encoding="utf-8", errors="replace"))
            if arch:
                archive_entries = arch
                notes.append(f"M4A 本地 dump 档案 {len(arch)} 节")

    # 2. Charword (Voice subtitle) table
    charword_data = None
    cw_path = resolve_data_file("charword_table.json")
    if not force_online and cw_path.is_file():
        try:
            charword_data = json.loads(cw_path.read_text(encoding="utf-8"))
        except Exception:
            charword_data = None
    if charword_data is None and (sync_online_if_missing or force_online):
        charword_data = _download_json_with_fallback(CHARWORD_TABLE_URLS)
        if charword_data is not None:
            CHARWORD_TABLE_CACHE.write_text(
                json.dumps(charword_data, ensure_ascii=False), encoding="utf-8"
            )
            notes.append("已在线缓存官方语音文案表")
    if charword_data is not None:
        voice_lines = _parse_voice_from_charword_dict(cid, charword_data)
        if voice_lines:
            notes.append(f"官方语音文案 {len(voice_lines)} 条")

    # Fallback to local M4A voice dump if missing
    if not voice_lines:
        dump_v = _find_local_m4a_dump_txt("voice", cid)
        if dump_v is not None:
            _b, _g, _a, vls = parse_m4a_text_dump(dump_v.read_text(encoding="utf-8", errors="replace"))
            if vls:
                voice_lines = vls
                notes.append(f"M4A 本地 dump 语音文案 {len(vls)} 条")

    saved_dir_path: Optional[Path] = None
    saved_files: List[Path] = []
    if save_root is not None and (archive_entries or voice_lines):
        saved_dir_path = Path(save_root) / f"{cid}_text"
        saved_dir_path.mkdir(parents=True, exist_ok=True)
        if archive_entries:
            af = saved_dir_path / f"archive_{cid}.txt"
            af.write_text(serialize_archive_dump(cid, archive_entries), encoding="utf-8")
            saved_files.append(af)
        if voice_lines:
            vf = saved_dir_path / f"voice_{cid}.txt"
            vf.write_text(serialize_voice_text_dump(cid, voice_lines), encoding="utf-8")
            saved_files.append(vf)

    return ExtractedTextResult(
        char_id=cid,
        archive_entries=archive_entries,
        voice_lines=voice_lines,
        source_note=" · ".join(notes) if notes else "未找到该干员的档案或语音数据（可在线同步或导入 M4A dump .txt）",
        saved_dir=saved_dir_path,
        saved_files=saved_files,
    )
