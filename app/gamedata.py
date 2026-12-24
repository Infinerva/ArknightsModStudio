"""Operator & skin metadata loading, search, and optional online sync."""

from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.config import DATA_DIR, resolve_data_file


SKIN_TABLE_CACHE = DATA_DIR / "skin_table.json"
CHAR_TABLE_LOCAL = DATA_DIR / "characters.json"

SKIN_TABLE_URLS = [
    "https://cdn.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/skin_table.json",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/skin_table.json",
]

CHAR_TABLE_URLS = [
    "https://cdn.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/character_table.json",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/character_table.json",
]

CHAR_PATCH_TABLE_URLS = [
    "https://cdn.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@master/zh_CN/gamedata/excel/char_patch_table.json",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/char_patch_table.json",
]

PROFESSION_LABELS: Dict[str, str] = {
    "pioneer": "先锋",
    "warrior": "近卫",
    "guard": "近卫",
    "tank": "重装",
    "defender": "重装",
    "sniper": "狙击",
    "caster": "术师",
    "medic": "医疗",
    "support": "辅助",
    "supporter": "辅助",
    "special": "特种",
    "specialist": "特种",
}


@dataclass
class SkinInfo:
    skin_key: str  # M4A filename stem without illust_, e.g. char_4207_branch_yun#10
    skin_name: str
    brand: str = ""
    raw_skin_id: str = ""

    @property
    def display_text(self) -> str:
        brand_part = f"[{self.brand}] " if self.brand else ""
        return f"{brand_part}{self.skin_name}  ({self.skin_key})"


@dataclass
class CharacterInfo:
    char_id: str
    name: str
    name_en: str = ""
    rarity: int = 0
    profession: str = ""
    skins: List[SkinInfo] = field(default_factory=list)

    @property
    def profession_cn(self) -> str:
        return PROFESSION_LABELS.get(self.profession.lower(), self.profession)

    @property
    def rarity_stars(self) -> str:
        return f"{self.rarity}★" if self.rarity > 0 else ""

    def matches(self, query: str) -> bool:
        if not query:
            return True
        q = query.strip().lower()
        hay = " ".join(
            [
                self.name.lower(),
                self.name_en.lower(),
                self.char_id.lower(),
                self.profession_cn.lower(),
                f"{self.rarity}星",
                f"{self.rarity}★",
            ]
        )
        return all(part in hay for part in q.split())


class GameDataStore:
    """Holds operators and their skins loaded from local JSON / online sync."""

    def __init__(self) -> None:
        self.characters: List[CharacterInfo] = []
        self._by_id: Dict[str, CharacterInfo] = {}
        self.skins_by_char: Dict[str, List[SkinInfo]] = {}
        self.skin_count: int = 0

    @staticmethod
    def _parse_characters_raw(raw: object) -> List[CharacterInfo]:
        chars: List[CharacterInfo] = []
        if isinstance(raw, dict) and isinstance(raw.get("characters"), list):
            for item in raw["characters"]:
                cid = str(item.get("id") or "").strip()
                if not cid:
                    continue
                chars.append(
                    CharacterInfo(
                        char_id=cid,
                        name=str(item.get("name") or cid),
                        name_en=str(item.get("nameEn") or ""),
                        rarity=int(item.get("rarity") or 0),
                        profession=str(item.get("profession") or ""),
                    )
                )
        elif isinstance(raw, dict):
            # Support raw ArknightsGameData character_table.json directly
            for cid, item in raw.items():
                if not cid.startswith("char_") or not isinstance(item, dict):
                    continue
                if item.get("isNotObtainable"):
                    continue
                rarity_raw = item.get("rarity", 0)
                if isinstance(rarity_raw, str) and rarity_raw.startswith("TIER_"):
                    try:
                        rarity = int(rarity_raw.split("_", 1)[1])
                    except ValueError:
                        rarity = 0
                else:
                    rarity = int(rarity_raw or 0) + 1
                chars.append(
                    CharacterInfo(
                        char_id=cid,
                        name=str(item.get("name") or cid),
                        name_en=str(item.get("appellation") or ""),
                        rarity=rarity,
                        profession=str(item.get("profession") or "").lower(),
                    )
                )
        return chars

    def load_characters(self, path: Optional[str]) -> Tuple[int, str]:
        """Load characters from configured characters.json or local/bundled cache (preferring the richer table)."""
        candidates: List[Path] = []
        resolved_local = resolve_data_file("characters.json")
        if resolved_local.is_file():
            candidates.append(resolved_local)
        if CHAR_TABLE_LOCAL.is_file() and CHAR_TABLE_LOCAL not in candidates:
            candidates.append(CHAR_TABLE_LOCAL)
        if path:
            p_arg = Path(path)
            if p_arg.is_file() and p_arg not in candidates:
                candidates.append(p_arg)

        best_chars: List[CharacterInfo] = []
        loaded_path: Optional[Path] = None
        for p in candidates:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                parsed = self._parse_characters_raw(raw)
                if len(parsed) > len(best_chars):
                    best_chars = parsed
                    loaded_path = p
            except Exception:
                continue

        if not best_chars:
            return 0, "未找到 characters.json，可在设置中指定或点击在线同步"

        # Sort by rarity descending, then name
        best_chars.sort(key=lambda c: (-c.rarity, c.name))
        self.characters = best_chars
        self._by_id = {c.char_id: c for c in best_chars}
        self._attach_skins()
        return len(best_chars), f"已加载 {len(best_chars)} 位干员（来源：{loaded_path.name if loaded_path else ''}）"

    def load_skins_cache(self) -> int:
        """Load cached skin_table.json (user cache or bundled offline copy) if present."""
        skin_path = resolve_data_file("skin_table.json")
        if not skin_path.is_file():
            self.skins_by_char = {}
            self.skin_count = 0
            return 0
        try:
            raw = json.loads(skin_path.read_text(encoding="utf-8"))
        except Exception:
            return 0

        return self._parse_skin_table(raw)

    def _parse_skin_table(self, raw: dict) -> int:
        char_skins = raw.get("charSkins") if isinstance(raw, dict) else None
        if not isinstance(char_skins, dict):
            return 0

        grouped: Dict[str, List[SkinInfo]] = {}
        total = 0
        for raw_skin_id, entry in char_skins.items():
            if not isinstance(entry, dict):
                continue
            char_id = str(entry.get("charId") or "").strip()
            if not char_id:
                continue
            # Skip base E0/E1/E2 entries (skinId contains '#' without '@' like char_002_amiya#1)
            if "@" not in str(raw_skin_id):
                continue

            illust_id = str(entry.get("illustId") or "").strip()
            portrait_id = str(entry.get("portraitId") or "").strip()
            if illust_id.startswith("illust_"):
                skin_key = illust_id[len("illust_") :]
            elif portrait_id:
                skin_key = portrait_id
            else:
                skin_key = str(raw_skin_id).replace("@", "_")

            display = entry.get("displaySkin") or {}
            skin_name = str(display.get("skinName") or skin_key).strip()
            brand = str(display.get("skinGroupName") or "").strip()

            grouped.setdefault(char_id, []).append(
                SkinInfo(
                    skin_key=skin_key,
                    skin_name=skin_name,
                    brand=brand,
                    raw_skin_id=str(raw_skin_id),
                )
            )
            total += 1

        self.skins_by_char = grouped
        self.skin_count = total
        self._attach_skins()
        return total

    def _attach_skins(self) -> None:
        for ch in self.characters:
            ch.skins = list(self.skins_by_char.get(ch.char_id, []))

    def get_by_id(self, char_id: str) -> Optional[CharacterInfo]:
        return self._by_id.get(char_id)

    def infer_operator_query_from_filename(
        self, filename_or_path: str
    ) -> Tuple[str, Optional[CharacterInfo]]:
        """Infer the operator search query (and best matched CharacterInfo if any) from an image filename.

        Examples:
            "阿米娅.png"               -> ("阿米娅", CharacterInfo("阿米娅"))
            "阿米娅_精二.png"          -> ("阿米娅", CharacterInfo("阿米娅"))
            "W_新皮.jpg"               -> ("W", CharacterInfo("W"))
            "illust_char_002_amiya_2.png" -> ("阿米娅", CharacterInfo("阿米娅"))
            "未知干员_精二.png"        -> ("未知干员", None)
        """
        stem = Path(filename_or_path).stem.strip()
        if not stem:
            return "", None

        stem_low = stem.lower()
        tokens = [
            t.strip()
            for t in re.split(r"[\s_\-—.,()（）\[\]【】+]+", stem)
            if t.strip()
        ]
        tokens_low = {t.lower() for t in tokens}

        if self.characters:
            # 1. Exact char_id embedded in filename (e.g. illust_char_002_amiya_2.png)
            for ch in sorted(self.characters, key=lambda c: len(c.char_id), reverse=True):
                if ch.char_id and ch.char_id.lower() in stem_low:
                    return ch.name, ch

            # 2. Exact full-stem match on Chinese or English name
            for ch in self.characters:
                if ch.name.lower() == stem_low or (ch.name_en and ch.name_en.lower() == stem_low):
                    return ch.name, ch

            # 3. Longest multi-char Chinese name match (e.g. "凯尔希·思衡托" before "凯尔希")
            for ch in sorted(self.characters, key=lambda c: len(c.name), reverse=True):
                if len(ch.name) >= 2 and ch.name.lower() in stem_low:
                    return ch.name, ch

            # 4. Exact token match for 1-char names ("W", "令", "余") or English names ("Mon3tr")
            for ch in sorted(self.characters, key=lambda c: len(c.name), reverse=True):
                if ch.name.lower() in tokens_low:
                    return ch.name, ch
            for ch in sorted(self.characters, key=lambda c: len(c.name_en), reverse=True):
                if len(ch.name_en) >= 3 and ch.name_en.lower() in tokens_low:
                    return ch.name, ch

        # 5. Fallback: strip common trailing suffixes like _精一/_精二/_立绘/_1/_2
        cleaned = re.sub(
            r"[\s_\-]*(精一|精二|原皮|立绘|头像|半身像|e1|e2|\d+)$",
            "",
            stem,
            flags=re.IGNORECASE,
        ).strip(" _-—·()（）[]【】")
        return (cleaned or stem), None

    def sync_online(self, include_characters: bool = True) -> Tuple[bool, str]:
        """Download latest skin_table.json and character_table.json (+ patchChars) from ArknightsGameData."""
        from datetime import datetime

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        headers = {
            "User-Agent": "ArknightsModStudio/1.0",
            "Accept-Encoding": "gzip",
        }

        def _read_json_resp(resp) -> dict:
            wire = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                wire = gzip.decompress(wire)
            return json.loads(wire.decode("utf-8"))

        # Resolve latest commit SHA so jsDelivr CDN never serves stale @master cache right after a patch
        ref = "master"
        try:
            req_sha = urllib.request.Request(
                "https://api.github.com/repos/Kengxxiao/ArknightsGameData/commits/master",
                headers=headers,
            )
            with urllib.request.urlopen(req_sha, timeout=10) as resp_sha:
                sha = str(_read_json_resp(resp_sha).get("sha") or "").strip()
                if sha:
                    ref = sha
        except Exception:
            pass

        def _urls_for(fname: str) -> List[str]:
            return [
                f"https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/{ref}/zh_CN/gamedata/excel/{fname}",
                f"https://cdn.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@{ref}/zh_CN/gamedata/excel/{fname}",
                f"https://fastly.jsdelivr.net/gh/Kengxxiao/ArknightsGameData@{ref}/zh_CN/gamedata/excel/{fname}",
            ]

        def _fetch_json(urls: List[str]) -> Optional[dict]:
            for url in urls:
                try:
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        return _read_json_resp(resp)
                except Exception:
                    continue
            return None

        skin_data = _fetch_json(_urls_for("skin_table.json"))
        if not skin_data:
            return False, "同步失败：无法访问 GitHub/CDN，请检查网络或手动输入皮肤 ID。"

        SKIN_TABLE_CACHE.write_text(
            json.dumps(skin_data, ensure_ascii=False),
            encoding="utf-8",
        )
        skin_count = self._parse_skin_table(skin_data)

        char_msg = ""
        if include_characters or not self.characters:
            char_data = _fetch_json(_urls_for("character_table.json"))
            if char_data:
                parsed_chars = self._parse_characters_raw(char_data)
                seen_ids = {c.char_id for c in parsed_chars}
                patch_data = _fetch_json(_urls_for("char_patch_table.json")) or {}
                patch_chars = patch_data.get("patchChars") if isinstance(patch_data, dict) else None
                if isinstance(patch_chars, dict):
                    prof_tag = {"warrior": "近卫", "medic": "医疗", "caster": "术师"}
                    for cid, item in patch_chars.items():
                        if not cid.startswith("char_") or not isinstance(item, dict) or cid in seen_ids:
                            continue
                        prof = str(item.get("profession") or "").lower()
                        base_name = str(item.get("name") or cid)
                        suffix = f"（{prof_tag[prof]}）" if prof in prof_tag else ""
                        rarity_raw = item.get("rarity", 0)
                        if isinstance(rarity_raw, str) and rarity_raw.startswith("TIER_"):
                            try:
                                rarity = int(rarity_raw.split("_", 1)[1])
                            except ValueError:
                                rarity = 0
                        else:
                            rarity = int(rarity_raw or 0) + 1
                        parsed_chars.append(
                            CharacterInfo(
                                char_id=cid,
                                name=f"{base_name}{suffix}",
                                name_en=str(item.get("appellation") or ""),
                                rarity=rarity,
                                profession=prof,
                            )
                        )
                        seen_ids.add(cid)
                parsed_chars.sort(key=lambda c: (-c.rarity, c.name))
                payload = {
                    "version": "2.0",
                    "lastUpdate": datetime.now().strftime("%Y-%m-%d"),
                    "totalCharacters": len(parsed_chars),
                    "characters": [
                        {
                            "id": c.char_id,
                            "name": c.name,
                            "nameEn": c.name_en,
                            "rarity": c.rarity,
                            "profession": c.profession,
                        }
                        for c in parsed_chars
                    ],
                }
                CHAR_TABLE_LOCAL.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                c_count, _ = self.load_characters(str(CHAR_TABLE_LOCAL))
                char_msg = f"，干员 {c_count} 位"

        return True, f"同步成功：已缓存 {skin_count} 套官方皮肤{char_msg}。"
