"""M4A Voice Audio, Voice Subtitle Text, and Operator Archive data models, parsers & builders."""

from __future__ import annotations

import configparser
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# Standard 38 Arknights operator voice lines (voice_id, display_title, aliases)
STANDARD_VOICE_SLOTS: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("CN_001", "任命助理", ("任命助理", "助理")),
    ("CN_002", "交谈1", ("交谈1", "交谈一")),
    ("CN_003", "交谈2", ("交谈2", "交谈二")),
    ("CN_004", "交谈3", ("交谈3", "交谈三")),
    ("CN_005", "晋升后交谈1", ("晋升后交谈1", "精英化后交谈1", "晋升交谈1")),
    ("CN_006", "晋升后交谈2", ("晋升后交谈2", "精英化后交谈2", "晋升交谈2")),
    ("CN_007", "信赖提升后交谈1", ("信赖提升后交谈1", "信赖交谈1")),
    ("CN_008", "信赖提升后交谈2", ("信赖提升后交谈2", "信赖交谈2")),
    ("CN_009", "信赖提升后交谈3", ("信赖提升后交谈3", "信赖交谈3")),
    ("CN_010", "闲置", ("闲置", "待机")),
    ("CN_011", "干员报到", ("干员报到", "报到")),
    ("CN_012", "观看作战记录", ("观看作战记录", "作战记录")),
    ("CN_013", "精英化晋升1", ("精英化晋升1", "精英化1", "精一晋升")),
    ("CN_014", "精英化晋升2", ("精英化晋升2", "精英化2", "精二晋升")),
    ("CN_017", "编入队伍", ("编入队伍", "入队")),
    ("CN_018", "任命队长", ("任命队长", "队长")),
    ("CN_019", "行动出发", ("行动出发", "出发")),
    ("CN_020", "行动开始", ("行动开始", "开始")),
    ("CN_021", "选中干员1", ("选中干员1", "选中1")),
    ("CN_022", "选中干员2", ("选中干员2", "选中2")),
    ("CN_023", "部署1", ("部署1",)),
    ("CN_024", "部署2", ("部署2",)),
    ("CN_025", "作战中1", ("作战中1", "技能1")),
    ("CN_026", "作战中2", ("作战中2", "技能2")),
    ("CN_027", "作战中3", ("作战中3", "技能3")),
    ("CN_028", "作战中4", ("作战中4", "技能4")),
    ("CN_029", "完成高难行动", ("完成高难行动", "高难行动", "4星结束行动")),
    ("CN_030", "3星结束行动", ("3星结束行动", "三星结束行动", "3星")),
    ("CN_031", "非3星结束行动", ("非3星结束行动", "非三星结束行动", "非3星")),
    ("CN_032", "行动失败", ("行动失败", "失败")),
    ("CN_033", "进驻设施", ("进驻设施", "基建进驻")),
    ("CN_034", "戳一下", ("戳一下", "戳")),
    ("CN_036", "信赖触摸", ("信赖触摸", "触摸")),
    ("CN_037", "标题", ("标题", "明日方舟")),
    ("CN_038", "新年祝福", ("新年祝福", "新年")),
    ("CN_042", "问候", ("问候", "打招呼")),
    ("CN_043", "生日", ("生日", "生日祝福")),
    ("CN_044", "周年庆典", ("周年庆典", "周年")),
]

VOICE_TITLE_BY_ID: Dict[str, str] = {vid: title for vid, title, _ in STANDARD_VOICE_SLOTS}
VOICE_ORDER_INDEX: Dict[str, int] = {vid: idx for idx, (vid, _, _) in enumerate(STANDARD_VOICE_SLOTS)}

VOICE_GROUPS: List[Tuple[str, str, str]] = [
    ("Voice_CN", "中文语音 (Voice_CN)", "voice_cn"),
    ("Voice", "日文语音 (Voice)", "voice"),
    ("Voice_EN", "英文语音 (Voice_EN)", "voice_en"),
    ("Voice_KR", "韩文语音 (Voice_KR)", "voice_kr"),
    ("Voice_Custom", "方言/特殊 (Voice_Custom)", "voice_custom"),
]

DEFAULT_ARCHIVE_TITLES: List[str] = [
    "基础档案",
    "综合体检测试",
    "客观履历",
    "临床诊断分析",
    "档案资料一",
    "档案资料二",
    "档案资料三",
    "档案资料四",
    "晋升记录",
]

AUDIO_EXTENSIONS = {".wav"}


def voice_title_for_id(voice_id: str) -> str:
    return VOICE_TITLE_BY_ID.get(voice_id.upper(), voice_id)


def match_voice_id_from_filename(filename_or_path: str) -> Optional[str]:
    """Match a WAV filename like 'CN_001.wav', '任命助理.wav', '01_3星结束行动.wav' to a standard voice_id."""
    stem = Path(filename_or_path).stem.strip()
    if not stem:
        return None

    # 1. Explicit CN_xxx token anywhere in stem
    m = re.search(r"(CN_\d{3})", stem, re.IGNORECASE)
    if m:
        return m.group(1).upper()

    # 2. Match Chinese voice titles (longest alias first so '非3星结束行动' wins over '3星结束行动')
    candidates: List[Tuple[str, str]] = []
    for vid, _title, aliases in STANDARD_VOICE_SLOTS:
        for alias in aliases:
            candidates.append((alias, vid))
    candidates.sort(key=lambda pair: len(pair[0]), reverse=True)

    low_stem = stem.lower()
    for alias, vid in candidates:
        if alias.lower() in low_stem:
            return vid

    return None


@dataclass
class ArchiveEntry:
    """One paired section of an operator's archive (title + detail, matching M4A dump structure)."""

    bar: int
    entry: int
    entry_title: str
    title_src: str
    title_text: str
    detail_src: str
    detail_text: str

    @property
    def is_modified(self) -> bool:
        return (self.title_text != self.title_src) or (self.detail_text != self.detail_src)


@dataclass
class VoiceLineEntry:
    """One operator voice subtitle line (matching M4A voice text dump structure)."""

    voice_id: str
    voice_title: str
    src: str
    text: str
    char_word_id: str = ""
    word_key: str = ""
    char_id: str = ""

    @property
    def is_modified(self) -> bool:
        return self.text != self.src


@dataclass
class VoiceAudioClip:
    """One bound WAV voice clip mapped to an M4A voice_id (e.g. CN_001)."""

    voice_id: str
    filename: str  # target filename inside wav/, e.g. 任命助理.wav or CN_001.wav
    source_path: str = ""  # disk path if imported from disk
    wav_bytes: Optional[bytes] = None  # in-memory bytes if extracted from AB or ZIP
    enabled: bool = True

    def read_bytes(self) -> bytes:
        if self.wav_bytes is not None:
            return self.wav_bytes
        if self.source_path:
            return Path(self.source_path).read_bytes()
        raise ValueError(f"语音槽位 {self.voice_id} 缺少音频数据")

    def size_bytes(self) -> int:
        if self.wav_bytes is not None:
            return len(self.wav_bytes)
        if self.source_path and Path(self.source_path).is_file():
            return Path(self.source_path).stat().st_size
        return 0


@dataclass
class VoiceArchiveBundle:
    """Complete Voice & Archive workspace state for one operator export."""

    archive_enabled: bool = True
    archive_entries: List[ArchiveEntry] = field(default_factory=list)

    voice_text_enabled: bool = True
    voice_lines: List[VoiceLineEntry] = field(default_factory=list)

    voice_audio_enabled: bool = True
    voice_group: str = "Voice_CN"
    use_skin_voice_key: bool = False  # Only for 24-OP skins that have their own voice bundle
    voice_clips: Dict[str, VoiceAudioClip] = field(default_factory=dict)  # voice_id -> clip

    def has_archive(self) -> bool:
        return self.archive_enabled and bool(self.archive_entries)

    def has_voice_text(self) -> bool:
        return self.voice_text_enabled and bool(self.voice_lines)

    def has_voice_audio(self) -> bool:
        return self.voice_audio_enabled and any(c.enabled for c in self.voice_clips.values())

    def has_any_content(self) -> bool:
        return self.has_archive() or self.has_voice_text() or self.has_voice_audio()

    def _effective_voice_key(self, char_id: str, skin_key: str = "") -> str:
        if self.use_skin_voice_key and skin_key.strip():
            return skin_key.strip()
        return char_id.strip()

    def planned_files(self, char_id: str, skin_key: str = "") -> List[str]:
        cid = char_id.strip()
        if not cid:
            return []
        vkey = self._effective_voice_key(cid, skin_key)
        files: List[str] = []
        if self.has_archive():
            files.append("archive/mod.ini")
            files.append(f"archive/text/archive/{cid}.txt")
        if self.has_voice_text():
            files.append("voice_text/mod.ini")
            files.append(f"voice_text/text/voice/{vkey}.txt")
        if self.has_voice_audio():
            files.append("voice_audio/mod.ini")
            for vid in sorted(self.voice_clips.keys(), key=lambda v: (VOICE_ORDER_INDEX.get(v, 999), v)):
                clip = self.voice_clips[vid]
                if clip.enabled:
                    files.append(f"voice_audio/wav/{vid}.wav")
        return files

    def build_outputs(self, char_id: str, skin_key: str = "") -> Dict[str, bytes]:
        """Build all M4A-compliant mod.ini, grouped text .txt, and wav files as {rel_path: bytes}."""
        cid = char_id.strip()
        if not cid:
            raise ValueError("未选择干员 ID，无法生成语音/档案 Mod 文件")
        vkey = self._effective_voice_key(cid, skin_key)

        out: Dict[str, bytes] = {}
        if self.has_archive():
            out["archive/mod.ini"] = build_text_mod_ini("archive").encode("utf-8")
            out[f"archive/text/archive/{cid}.txt"] = serialize_archive_dump(
                cid, self.archive_entries
            ).encode("utf-8")

        if self.has_voice_text():
            out["voice_text/mod.ini"] = build_text_mod_ini("voice").encode("utf-8")
            out[f"voice_text/text/voice/{vkey}.txt"] = serialize_voice_text_dump(
                vkey, self.voice_lines
            ).encode("utf-8")

        if self.has_voice_audio():
            enabled_clips = {
                vid: clip for vid, clip in self.voice_clips.items() if clip.enabled
            }
            if enabled_clips:
                # Always export using standard key filenames (e.g. CN_001.wav) + auto_map_by_stem = true
                # so M4A 2.5.1+ never hits the [map] bare-key global voice hijack bug!
                final_map: Dict[str, str] = {}
                for vid in sorted(enabled_clips.keys(), key=lambda v: (VOICE_ORDER_INDEX.get(v, 999), v)):
                    clip = enabled_clips[vid]
                    fname = f"{vid}.wav"
                    final_map[vid] = fname
                    out[f"voice_audio/wav/{fname}"] = clip.read_bytes()
                out["voice_audio/mod.ini"] = build_audio_mod_ini(
                    char_id=vkey,
                    voice_group=self.voice_group,
                    voice_map=final_map,
                ).encode("utf-8")

        return out


# ---------------------------------------------------------------------------
# M4A mod.ini & Grouped Text Dump Serializers / Parsers
# ---------------------------------------------------------------------------

def build_text_mod_ini(text_type: str, priority: int = 0) -> str:
    """Build official M4A text replacement mod.ini ('archive' or 'voice')."""
    return (
        "[mod]\n"
        "type = text\n"
        f"text_type = {text_type}\n"
        "text_root = text\n"
        "auto_map_by_stem = true\n"
        f"priority = {priority}\n"
    )


def build_audio_mod_ini(
    char_id: str,
    voice_group: str,
    voice_map: Dict[str, str],
) -> str:
    """Build M4A audio replacement mod.ini compatible with both M4A 4.8.x and 2.5.1+.

    Standard `<vid>.wav` files rely on `auto_map_by_stem = true` with an empty `[map]`
    so M4A 2.5.1 does not register bare short keys (e.g. `cn_001`) globally across all operators.
    If any entry uses a non-standard filename, emit its fully-qualified asset key in `[map]`.
    """
    lines = [
        "[mod]",
        "type = audio",
        "asset_root = Audio/Sound_Beta_2",
        f"voice_group = {voice_group}",
        f"character = {char_id}",
        "audio_root = wav",
        "auto_map_by_stem = true",
        "",
        "[map]",
    ]
    for vid in sorted(voice_map.keys(), key=lambda v: (VOICE_ORDER_INDEX.get(v, 999), v)):
        fname = voice_map[vid]
        if Path(fname).stem.lower() == vid.lower() and Path(fname).parent == Path("."):
            continue
        lines.append(f"Audio/Sound_Beta_2/{voice_group}/{char_id}/{vid} = {fname}")
    return "\n".join(lines) + "\n"


def serialize_archive_dump(char_id: str, entries: List[ArchiveEntry]) -> str:
    """Serialize operator archive entries to exact M4A grouped text dump format."""
    lines = [
        "# Arknight Mod grouped text dump",
        "# bucket = archive",
        f"# group = {char_id}",
        "",
    ]
    for idx, item in enumerate(entries):
        bar = item.bar
        entry_idx = item.entry if item.entry >= 0 else idx
        etitle = item.entry_title or item.title_src or f"档案条目{idx}"
        # Role: title
        lines.extend([
            "[entry]",
            f"bar = {bar}",
            f"entry = {entry_idx}",
            "role = title",
            f"entry_title = {etitle}",
            "src <<<",
            item.title_src,
            ">>>",
            "text <<<",
            item.title_text,
            ">>>",
            "",
        ])
        # Role: detail
        lines.extend([
            "[entry]",
            f"bar = {bar}",
            f"entry = {entry_idx}",
            "role = detail",
            f"entry_title = {etitle}",
            "src <<<",
            item.detail_src,
            ">>>",
            "text <<<",
            item.detail_text,
            ">>>",
            "",
        ])
    return "\n".join(lines)


def serialize_voice_text_dump(char_id: str, voice_lines: List[VoiceLineEntry]) -> str:
    """Serialize operator voice subtitle lines to exact M4A grouped text dump format."""
    lines = [
        "# Arknight Mod grouped text dump",
        "# bucket = voice",
        f"# group = {char_id}",
        "",
    ]
    for vl in sorted(voice_lines, key=lambda v: (VOICE_ORDER_INDEX.get(v.voice_id, 999), v.voice_id)):
        vid = vl.voice_id.strip()
        cwid = f"{char_id}_{vid}"
        lines.extend([
            "[entry]",
            f"char_word_id = {cwid}",
            f"voice_id = {vid}",
            f"word_key = {char_id}",
            f"char_id = {char_id}",
            "src <<<",
            vl.src,
            ">>>",
            "text <<<",
            vl.text,
            ">>>",
            "",
        ])
    return "\n".join(lines)


def _parse_grouped_text_blocks(raw_text: str) -> Tuple[str, str, List[Dict[str, str]]]:
    """Parse an M4A grouped text dump (.txt) into (bucket, group, list_of_entry_dicts)."""
    bucket = ""
    group = ""
    entries: List[Dict[str, str]] = []

    text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    i = 0
    n = len(lines)

    # Read header before first [entry]
    while i < n:
        stripped = lines[i].strip()
        if stripped == "[entry]":
            break
        clean = stripped.lstrip("#").strip()
        if "=" in clean:
            k, v = clean.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if k == "bucket":
                bucket = v.lower()
            elif k == "group":
                group = v
        i += 1

    while i < n:
        if lines[i].strip() != "[entry]":
            i += 1
            continue
        i += 1
        meta: Dict[str, str] = {}
        while i < n:
            line = lines[i]
            s = line.strip()
            if s == "[entry]":
                break
            if s == "src <<<":
                i += 1
                buf: List[str] = []
                while i < n and lines[i].strip() != ">>>":
                    buf.append(lines[i])
                    i += 1
                meta["src"] = "\n".join(buf)
                if i < n and lines[i].strip() == ">>>":
                    i += 1
                continue
            if s == "text <<<":
                i += 1
                buf = []
                while i < n and lines[i].strip() != ">>>":
                    buf.append(lines[i])
                    i += 1
                meta["text"] = "\n".join(buf)
                if i < n and lines[i].strip() == ">>>":
                    i += 1
                continue
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                meta[k.strip()] = v.strip()
            i += 1
        if meta:
            entries.append(meta)

    return bucket, group, entries


def parse_m4a_text_dump(raw_text: str) -> Tuple[str, str, List[ArchiveEntry], List[VoiceLineEntry]]:
    """Parse an M4A grouped text dump (.txt) into archive entries or voice subtitle entries.

    Returns:
        (bucket, group, archive_entries, voice_lines)
    """
    bucket, group, blocks = _parse_grouped_text_blocks(raw_text)

    if not bucket and blocks:
        if "char_word_id" in blocks[0] or "voice_id" in blocks[0]:
            bucket = "voice"
        elif "role" in blocks[0] or "entry_title" in blocks[0]:
            bucket = "archive"

    archive_out: List[ArchiveEntry] = []
    voice_out: List[VoiceLineEntry] = []

    if bucket == "archive":
        # Group paired title + detail entries by (bar, entry)
        order: List[Tuple[int, int]] = []
        grouped: Dict[Tuple[int, int], Dict[str, Dict[str, str]]] = {}
        for idx, b in enumerate(blocks):
            try:
                bar = int(b.get("bar", "0"))
            except ValueError:
                bar = 0
            try:
                ent = int(b.get("entry", str(idx)))
            except ValueError:
                ent = idx
            role = b.get("role", "detail").strip().lower()
            key = (bar, ent)
            if key not in grouped:
                grouped[key] = {}
                order.append(key)
            grouped[key][role] = b

        for bar, ent in order:
            pair = grouped[(bar, ent)]
            tb = pair.get("title", {})
            db = pair.get("detail", {})
            etitle = (
                tb.get("entry_title")
                or db.get("entry_title")
                or tb.get("src")
                or f"档案条目{ent}"
            )
            archive_out.append(
                ArchiveEntry(
                    bar=bar,
                    entry=ent,
                    entry_title=etitle,
                    title_src=tb.get("src", etitle),
                    title_text=tb.get("text", tb.get("src", etitle)),
                    detail_src=db.get("src", ""),
                    detail_text=db.get("text", db.get("src", "")),
                )
            )

    elif bucket == "voice":
        for b in blocks:
            vid = b.get("voice_id", "").strip()
            cwid = b.get("char_word_id", "").strip()
            if not vid and cwid:
                m = re.search(r"(CN_\d{3})", cwid, re.IGNORECASE)
                vid = m.group(1).upper() if m else cwid
            if not vid:
                continue
            src = b.get("src", "")
            txt = b.get("text", src)
            voice_out.append(
                VoiceLineEntry(
                    voice_id=vid,
                    voice_title=voice_title_for_id(vid),
                    src=src,
                    text=txt,
                    char_word_id=cwid,
                    word_key=b.get("word_key", group),
                    char_id=b.get("char_id", group),
                )
            )

    return bucket, group, archive_out, voice_out


def create_default_archive_template(char_name: str = "干员") -> List[ArchiveEntry]:
    """Create a blank 9-section standard Arknights archive template ready for editing."""
    entries: List[ArchiveEntry] = []
    for idx, title in enumerate(DEFAULT_ARCHIVE_TITLES):
        if idx == 0:
            body = (
                f"【代号】{char_name}\n"
                "【性别】\n"
                "【战斗经验】\n"
                "【出身地】\n"
                "【生日】\n"
                "【种族】\n"
                "【身高】\n"
                "【矿石病感染情况】\n"
                "参照医学检测报告，确认为非感染者。"
            )
        else:
            body = ""
        entries.append(
            ArchiveEntry(
                bar=0,
                entry=idx,
                entry_title=title,
                title_src=title,
                title_text=title,
                detail_src=body,
                detail_text=body,
            )
        )
    return entries


def create_default_voice_lines_template(char_id: str = "") -> List[VoiceLineEntry]:
    """Create standard 38 voice subtitle slots ready for editing."""
    return [
        VoiceLineEntry(
            voice_id=vid,
            voice_title=title,
            src="",
            text="",
            char_word_id=f"{char_id}_{vid}" if char_id else "",
            word_key=char_id,
            char_id=char_id,
        )
        for vid, title, _ in STANDARD_VOICE_SLOTS
    ]


def _parse_audio_mod_ini_map(ini_text: str) -> Tuple[str, Dict[str, str]]:
    """Parse voice_group and [map] entries from an M4A audio mod.ini."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # preserve case of CN_001
    try:
        parser.read_string(ini_text)
    except Exception:
        return "Voice_CN", {}
    vgroup = parser.get("mod", "voice_group", fallback="Voice_CN").strip() or "Voice_CN"
    mapping: Dict[str, str] = {}
    if parser.has_section("map"):
        for k, v in parser.items("map"):
            mapping[k.strip().upper()] = v.strip()
    return vgroup, mapping


def import_voice_and_archive_from_paths(paths: List[str]) -> Tuple[VoiceArchiveBundle, List[str]]:
    """Import WAV clips, M4A .txt dumps, folders, or Mod ZIP archives into a VoiceArchiveBundle.

    Returns:
        (bundle, summary_notes)
    """
    bundle = VoiceArchiveBundle()
    notes: List[str] = []

    def _add_wav_file(fpath: Path, forced_vid: Optional[str] = None) -> None:
        vid = forced_vid or match_voice_id_from_filename(fpath.name)
        if not vid:
            vid = fpath.stem
        bundle.voice_clips[vid] = VoiceAudioClip(
            voice_id=vid,
            filename=fpath.name,
            source_path=str(fpath),
            wav_bytes=None,
            enabled=True,
        )

    def _add_txt_content(raw_text: str, label: str) -> None:
        bucket, _grp, arch, vlines = parse_m4a_text_dump(raw_text)
        if bucket == "archive" and arch:
            bundle.archive_entries = arch
            notes.append(f"导入档案文本：{label}（{len(arch)} 个章节）")
        elif bucket == "voice" and vlines:
            bundle.voice_lines = vlines
            notes.append(f"导入语音文案：{label}（{len(vlines)} 条）")

    def _import_zip(zpath: Path) -> None:
        with zipfile.ZipFile(zpath, "r") as zf:
            names = zf.namelist()
            # Map audio mod.ini [map] if present
            wav_by_rel_or_name: Dict[str, str] = {}
            for n in names:
                if n.lower().endswith(".wav") and not n.endswith("/"):
                    wav_by_rel_or_name[Path(n).name.lower()] = n
                    wav_by_rel_or_name[n.replace("\\", "/").lower()] = n

            mapped_wav_members = set()
            for n in names:
                low = n.lower()
                if low.endswith("mod.ini"):
                    ini_text = zf.read(n).decode("utf-8", errors="replace")
                    if "type = audio" in ini_text.lower() or "type=audio" in ini_text.lower():
                        vgroup, vmap = _parse_audio_mod_ini_map(ini_text)
                        bundle.voice_group = vgroup
                        for vid, target in vmap.items():
                            member = wav_by_rel_or_name.get(Path(target).name.lower())
                            if member:
                                mapped_wav_members.add(member)
                                bundle.voice_clips[vid] = VoiceAudioClip(
                                    voice_id=vid,
                                    filename=Path(member).name,
                                    wav_bytes=zf.read(member),
                                    enabled=True,
                                )
                elif low.endswith(".txt") and not n.endswith("/"):
                    txt = zf.read(n).decode("utf-8", errors="replace")
                    if "[entry]" in txt:
                        _add_txt_content(txt, Path(n).name)

            # Also pick up any unmapped .wav files in the ZIP via smart filename match
            for n in names:
                if n.lower().endswith(".wav") and not n.endswith("/") and n not in mapped_wav_members:
                    fname = Path(n).name
                    vid = match_voice_id_from_filename(fname) or Path(n).stem
                    bundle.voice_clips[vid] = VoiceAudioClip(
                        voice_id=vid,
                        filename=fname,
                        wav_bytes=zf.read(n),
                        enabled=True,
                    )
            if bundle.voice_clips:
                notes.append(f"从压缩包导入语音：{len(bundle.voice_clips)} 条 (.wav)")

    for raw in paths:
        p = Path(raw)
        if p.is_file():
            suf = p.suffix.lower()
            if suf == ".wav":
                _add_wav_file(p)
            elif suf == ".txt":
                _add_txt_content(p.read_text(encoding="utf-8", errors="replace"), p.name)
            elif suf == ".zip":
                _import_zip(p)
        elif p.is_dir():
            # Scan mod.ini maps first if present
            mapped_files = set()
            for ini_p in p.rglob("mod.ini"):
                ini_text = ini_p.read_text(encoding="utf-8", errors="replace")
                if "type = audio" in ini_text.lower() or "type=audio" in ini_text.lower():
                    vgroup, vmap = _parse_audio_mod_ini_map(ini_text)
                    bundle.voice_group = vgroup
                    wav_root = ini_p.parent / "wav"
                    for vid, target in vmap.items():
                        for cand in (wav_root / target, ini_p.parent / target):
                            if cand.is_file():
                                _add_wav_file(cand, forced_vid=vid)
                                mapped_files.add(cand.resolve())
                                break
            for f in sorted(p.rglob("*")):
                if not f.is_file():
                    continue
                suf = f.suffix.lower()
                if suf == ".wav" and f.resolve() not in mapped_files:
                    _add_wav_file(f)
                elif suf == ".txt":
                    txt = f.read_text(encoding="utf-8", errors="replace")
                    if "[entry]" in txt:
                        _add_txt_content(txt, f.name)

    if bundle.voice_clips and not any("语音" in n for n in notes):
        notes.append(f"导入语音文件：{len(bundle.voice_clips)} 条 (.wav)")

    return bundle, notes
