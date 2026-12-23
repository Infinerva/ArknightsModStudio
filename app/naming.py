"""M4A modern image mod naming rules and validation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Literal


VariantKind = Literal["base_e1", "base_e2", "skin"]

# Safe filename stem regex (allow letters, digits, underscore, hyphen, #, @)
_VALID_KEY_RE = re.compile(r"^[A-Za-z0-9_#@.-]+$")


def normalize_skin_key(char_id: str, raw_input: str) -> str:
    """Normalize a user-entered skin suffix or full skin ID into M4A skin key.

    Examples:
        ("char_4207_branch", "yun#10") -> "char_4207_branch_yun#10"
        ("char_4207_branch", "char_4207_branch@yun#10") -> "char_4207_branch_yun#10"
        ("char_4207_branch", "illust_char_4207_branch_yun#10.png") -> "char_4207_branch_yun#10"
        ("char_002_amiya", "winter#1") -> "char_002_amiya_winter#1"
    """
    text = raw_input.strip()
    if not text:
        return ""

    # Strip file extension and known prefixes if user pasted a full filename
    if text.lower().endswith(".png"):
        text = text[:-4]
    for prefix in ("illust_", "charportraits_skins_", "charavatars_skins_"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break

    # Arknights skinId uses '@' between char_id and skin group; M4A filenames use '_'
    text = text.replace("@", "_").strip("_")

    char_id = char_id.strip()
    if char_id and not text.startswith(char_id):
        # User entered only suffix like "yun#10" or "epoque#59"
        text = f"{char_id}_{text}"

    return text


def validate_key(key: str) -> bool:
    return bool(key) and bool(_VALID_KEY_RE.match(key))


@dataclass(frozen=True)
class ModTargetSpec:
    """Target slot specification for a single operator form (E1 / E2 / Skin)."""

    char_id: str
    char_name: str
    variant: VariantKind
    skin_key: str = ""
    skin_name: str = ""

    @property
    def resolved_skin_key(self) -> str:
        if self.variant != "skin":
            return ""
        return normalize_skin_key(self.char_id, self.skin_key)

    @property
    def display_label(self) -> str:
        if self.variant == "base_e1":
            return f"{self.char_name} · 原皮精一"
        if self.variant == "base_e2":
            return f"{self.char_name} · 原皮精二"
        skin_part = self.skin_name or self.resolved_skin_key or "未填皮肤ID"
        return f"{self.char_name} · 皮肤({skin_part})"

    def default_mod_name(self) -> str:
        if self.variant == "base_e1":
            return f"{self.char_name}_精一"
        if self.variant == "base_e2":
            return f"{self.char_name}_精二"
        if self.skin_name:
            return f"{self.char_name}_{self.skin_name}"
        suffix = self.resolved_skin_key
        if suffix.startswith(self.char_id + "_"):
            suffix = suffix[len(self.char_id) + 1 :]
        return f"{self.char_name}_{suffix or '皮肤'}"

    def relative_paths(self) -> Dict[str, str]:
        """Return M4A relative paths inside the Mod folder for illust / portrait / avatar."""
        cid = self.char_id.strip()
        if not cid:
            raise ValueError("未选择干员 ID")

        if self.variant == "base_e1":
            return {
                "illust": f"illustration/illust_{cid}_1.png",
                "portrait": f"portrait/charportraits_{cid}_1.png",
                "avatar": f"avatar/charavatars_{cid}.png",
            }

        if self.variant == "base_e2":
            return {
                "illust": f"illustration/illust_{cid}_2.png",
                "portrait": f"portrait/charportraits_{cid}_2.png",
                "avatar": f"avatar/charavatars_elite_{cid}_2.png",
            }

        skey = self.resolved_skin_key
        if not skey or not validate_key(skey):
            raise ValueError("皮肤 ID 无效，请从列表选择皮肤或输入如 yun#10 的皮肤后缀")

        return {
            "illust": f"illustration/illust_{skey}.png",
            "portrait": f"portrait/charportraits_skins_{skey}.png",
            "avatar": f"avatar/charavatars_skins_{skey}.png",
        }
