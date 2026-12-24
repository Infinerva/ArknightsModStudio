"""Configuration management and local MODLAB / Arknights path auto-detection."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List


IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT: Path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
APP_ROOT: Path = (
    Path(sys.executable).resolve().parent
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)
DATA_DIR: Path = APP_ROOT / "data"
BUNDLED_DATA_DIR: Path = BUNDLE_ROOT / "data"
BUNDLED_ASSETS_DIR: Path = BUNDLE_ROOT / "assets"
CONFIG_PATH: Path = DATA_DIR / "settings.json"
DEFAULT_OUTPUT_DIR: Path = APP_ROOT / "output"
DEFAULT_EXTRACT_DIR: Path = APP_ROOT / "extracted_spine"
DEFAULT_ILLUST_EXTRACT_DIR: Path = APP_ROOT / "extracted_illust"
DEFAULT_VOICE_EXTRACT_DIR: Path = APP_ROOT / "extracted_voice"
DEFAULT_ASSET_EXTRACT_DIR: Path = APP_ROOT / "extracted_assets"


def resolve_data_file(filename: str) -> Path:
    """Return user-writable DATA_DIR copy if present, else bundled read-only copy, else DATA_DIR target."""
    user_copy = DATA_DIR / filename
    if user_copy.is_file():
        return user_copy
    bundled_copy = BUNDLED_DATA_DIR / filename
    if bundled_copy.is_file():
        return bundled_copy
    return user_copy


# Optional extra MODLAB roots (left empty for portable open-source builds; users configure paths in-app)
KNOWN_MODLAB_ROOTS: List[Path] = []


def detect_default_characters_json() -> str:
    """Locate an existing characters.json from local cache, bundled data, or MODLAB install."""
    resolved = resolve_data_file("characters.json")
    if resolved.is_file():
        return str(resolved)

    for root in KNOWN_MODLAB_ROOTS:
        candidate = root / "game" / "arknights" / "characters" / "characters.json"
        if candidate.is_file():
            return str(candidate)

    return ""


def detect_default_game_root() -> str:
    """Locate Arknights PC game directory from MODLAB configs or common Hypergryph Launcher paths."""
    for root in KNOWN_MODLAB_ROOTS:
        for rel in (
            Path("game/arknights/gameconfig.ini"),
            Path("game/arknights/morden_dependency/M4A/config.ini"),
        ):
            ini_path = root / rel
            if not ini_path.is_file():
                continue
            try:
                text = ini_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for line in text.splitlines():
                m = re.match(r"^\s*(?:exe|game_exe)\s*=\s*(.+?)\s*$", line, re.IGNORECASE)
                if not m:
                    continue
                exe_path = Path(m.group(1).strip().strip('"'))
                game_dir = exe_path.parent if exe_path.suffix.lower() == ".exe" else exe_path
                if (game_dir / "Arknights_Data").is_dir():
                    return str(game_dir)
    # Scan common Hypergryph Launcher install paths across typical Windows drives
    for drive in ("C:", "D:", "E:", "F:", "G:"):
        for rel in (
            r"Hypergryph Launcher\games\Arknights",
            r"Program Files\Hypergryph Launcher\games\Arknights",
            r"Games\Hypergryph Launcher\games\Arknights",
            r"Arknights",
        ):
            cand = Path(f"{drive}\\{rel}")
            if (cand / "Arknights_Data").is_dir():
                return str(cand)
    return ""


def detect_default_m4a_dir() -> str:
    """Locate local M4A launcher directory (containing M4ALauncher.exe / config.ini)."""
    for root in KNOWN_MODLAB_ROOTS:
        cand = root / "game" / "arknights" / "morden_dependency" / "M4A"
        if (cand / "M4ALauncher.exe").is_file() or (cand / "config.ini").is_file():
            return str(cand)
    return ""


def detect_default_mod_library_dir() -> str:
    """Read mod_base_dir from M4A config.ini if present, else fallback to local mod_library."""
    m4a = detect_default_m4a_dir()
    if m4a:
        cfg = Path(m4a) / "config.ini"
        if cfg.is_file():
            try:
                for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                    m = re.match(r"^\s*mod_base_dir\s*=\s*(.+?)\s*$", line, re.IGNORECASE)
                    if m:
                        raw = m.group(1).split("#", 1)[0].strip().strip('"')
                        if raw:
                            p = Path(raw)
                            if not p.is_absolute():
                                p = Path(m4a) / p
                            if p.is_dir():
                                return str(p)
            except Exception:
                pass
        mods_sub = Path(m4a) / "mods"
        if mods_sub.is_dir():
            return str(mods_sub)
    return str(APP_ROOT / "mod_library")


@dataclass
class AppSettings:
    output_dir: str = str(DEFAULT_OUTPUT_DIR)
    extract_dir: str = str(DEFAULT_EXTRACT_DIR)
    illust_extract_dir: str = str(DEFAULT_ILLUST_EXTRACT_DIR)
    voice_extract_dir: str = str(DEFAULT_VOICE_EXTRACT_DIR)
    asset_extract_dir: str = str(DEFAULT_ASSET_EXTRACT_DIR)
    characters_json_path: str = field(default_factory=detect_default_characters_json)
    game_root: str = field(default_factory=detect_default_game_root)
    export_zip: bool = True
    export_folder: bool = False
    illust_square_fit: bool = True
    illust_size: int = 2048
    portrait_width: int = 180
    portrait_height: int = 360
    avatar_size: int = 180

    # Appearance, Typography & Optical Foil Settings
    font_key: str = "霞鹜臻楷"
    custom_font_path: str = ""
    font_size: int = 14
    foil_preset: str = "rainbow"
    foil_custom_color: str = "#7be8ff"
    foil_intensity: int = 100
    ui_theme: str = "obsidian"
    ambient_orbit: bool = True
    animation_fps: int = 60
    show_crop_marks: bool = True

    # Illustration Library (Right-Panel Quick Picker)
    illust_library_dir: str = ""
    illust_library_recursive: bool = False
    illust_library_auto_search: bool = True

    # Mod Library, Safe M4A Launcher & Privacy Shield (Mute + Custom Image Cover)
    m4a_dir: str = field(default_factory=detect_default_m4a_dir)
    mod_library_dir: str = field(default_factory=detect_default_mod_library_dir)
    install_to_library: bool = False
    install_category: str = "默认分类"
    panic_hotkey_enabled: bool = True
    panic_hotkey: str = "F11"
    privacy_cover_image: str = ""
    privacy_cover_fit: str = "cover"  # "cover" (fill) or "contain" (full centered)
    privacy_mute_game: bool = True
    privacy_cover_game: bool = True

    @classmethod
    def load(cls) -> "AppSettings":
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if CONFIG_PATH.is_file():
            try:
                raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                defaults = asdict(cls())
                defaults.update({k: v for k, v in raw.items() if k in defaults})
                settings = cls(**defaults)
                if not settings.characters_json_path or not Path(settings.characters_json_path).is_file():
                    detected = detect_default_characters_json()
                    if detected:
                        settings.characters_json_path = detected
                if not settings.game_root or not (Path(settings.game_root) / "Arknights_Data").is_dir():
                    detected_game = detect_default_game_root()
                    if detected_game:
                        settings.game_root = detected_game
                if not settings.m4a_dir or not Path(settings.m4a_dir).is_dir():
                    detected_m4a = detect_default_m4a_dir()
                    if detected_m4a:
                        settings.m4a_dir = detected_m4a
                if not settings.mod_library_dir:
                    settings.mod_library_dir = detect_default_mod_library_dir()
                return settings
            except Exception:
                pass
        return cls()

    def save(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
