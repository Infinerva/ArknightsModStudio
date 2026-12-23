"""Diffraction Foil optical physics engine, multi-font manager, color presets, and 60fps foil widgets."""

from __future__ import annotations

import colorsys
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from weakref import WeakSet

from PyQt5.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt5.QtWidgets import QApplication, QFrame, QPushButton, QSizePolicy, QWidget


# ---------------------------------------------------------------------------
# UI Color Palettes (Dark Obsidian -> Midnight -> Twilight -> Graphite -> Ivory Light)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class UIThemePalette:
    key: str
    name: str
    subtitle: str
    is_light: bool
    bg_sheet: str
    bg_card: str
    bg_subcard: str
    bg_input: str
    bg_footer: str
    bg_button: str
    bg_button_hover: str
    text_primary: str
    text_muted: str
    text_eyebrow: str
    border_subtle: str
    border_hover: str
    checker_a: str
    checker_b: str
    accent_positive: str
    accent_focus: str
    swatch_hex: str


UI_THEMES: Dict[str, UIThemePalette] = {
    "obsidian": UIThemePalette(
        key="obsidian",
        name="黑曜石印版",
        subtitle="经典深黑卡纸（默认）",
        is_light=False,
        bg_sheet="#0c0b10",
        bg_card="#141319",
        bg_subcard="#100f15",
        bg_input="#0e0d13",
        bg_footer="#0f0e14",
        bg_button="#181720",
        bg_button_hover="#23222f",
        text_primary="#ececf2",
        text_muted="#a9a8b6",
        text_eyebrow="#8a8996",
        border_subtle="rgba(255, 255, 255, 0.10)",
        border_hover="rgba(255, 255, 255, 0.34)",
        checker_a="#121118",
        checker_b="#191821",
        accent_positive="#7be0a4",
        accent_focus="#9bdcf8",
        swatch_hex="#141319",
    ),
    "midnight": UIThemePalette(
        key="midnight",
        name="午夜深蓝",
        subtitle="深海靛蓝与冰晶反光",
        is_light=False,
        bg_sheet="#080c15",
        bg_card="#101726",
        bg_subcard="#0c121e",
        bg_input="#0a101b",
        bg_footer="#0b111c",
        bg_button="#151f33",
        bg_button_hover="#1e2b45",
        text_primary="#eaf1fc",
        text_muted="#99abc4",
        text_eyebrow="#798da8",
        border_subtle="rgba(180, 215, 255, 0.13)",
        border_hover="rgba(180, 225, 255, 0.38)",
        checker_a="#0e1420",
        checker_b="#151d2e",
        accent_positive="#72e6b8",
        accent_focus="#7cd8ff",
        swatch_hex="#101726",
    ),
    "twilight": UIThemePalette(
        key="twilight",
        name="暮霭紫罗",
        subtitle="星云紫黑与梦幻虹彩",
        is_light=False,
        bg_sheet="#100b17",
        bg_card="#191224",
        bg_subcard="#140e1d",
        bg_input="#120c1a",
        bg_footer="#140e1e",
        bg_button="#221930",
        bg_button_hover="#2e2240",
        text_primary="#f2ecfa",
        text_muted="#b3a5c7",
        text_eyebrow="#9182a8",
        border_subtle="rgba(225, 195, 255, 0.12)",
        border_hover="rgba(230, 200, 255, 0.36)",
        checker_a="#161020",
        checker_b="#1f172c",
        accent_positive="#89e6b4",
        accent_focus="#d7a6ff",
        swatch_hex="#191224",
    ),
    "graphite": UIThemePalette(
        key="graphite",
        name="石墨暖灰",
        subtitle="低饱和柔和碳灰",
        is_light=False,
        bg_sheet="#141416",
        bg_card="#1d1d21",
        bg_subcard="#18181b",
        bg_input="#151518",
        bg_footer="#17171a",
        bg_button="#26262b",
        bg_button_hover="#323239",
        text_primary="#f0f0f2",
        text_muted="#adaeb6",
        text_eyebrow="#8d8e96",
        border_subtle="rgba(255, 255, 255, 0.11)",
        border_hover="rgba(255, 255, 255, 0.32)",
        checker_a="#1a1a1e",
        checker_b="#232328",
        accent_positive="#84dfa8",
        accent_focus="#c9c8d4",
        swatch_hex="#1d1d21",
    ),
    "ivory": UIThemePalette(
        key="ivory",
        name="素宣浅白",
        subtitle="明净纸感与冷银全息箔",
        is_light=True,
        bg_sheet="#efeff4",
        bg_card="#ffffff",
        bg_subcard="#f5f5fa",
        bg_input="#f8f8fc",
        bg_footer="#f7f7fb",
        bg_button="#ececf3",
        bg_button_hover="#e0e0ec",
        text_primary="#171620",
        text_muted="#5c5b6b",
        text_eyebrow="#727184",
        border_subtle="rgba(22, 21, 32, 0.12)",
        border_hover="rgba(22, 21, 32, 0.32)",
        checker_a="#e4e4ec",
        checker_b="#f1f1f7",
        accent_positive="#198754",
        accent_focus="#5b7cff",
        swatch_hex="#f3f3f8",
    ),
}

_ACTIVE_UI_THEME: UIThemePalette = UI_THEMES["obsidian"]


def get_ui_palette(theme_key: Optional[str] = None) -> UIThemePalette:
    if theme_key is None:
        return _ACTIVE_UI_THEME
    return UI_THEMES.get(theme_key, UI_THEMES["obsidian"])


def set_active_ui_palette(theme_key: str) -> UIThemePalette:
    global _ACTIVE_UI_THEME
    _ACTIVE_UI_THEME = UI_THEMES.get(theme_key, UI_THEMES["obsidian"])
    return _ACTIVE_UI_THEME


# ---------------------------------------------------------------------------
# Multi-Font Registry & Loader (6 Bundled Fonts + System + Custom Import)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FontOption:
    key: str
    display_name: str
    style_note: str
    filename: str  # empty for system font


BUNDLED_FONTS: List[FontOption] = [
    FontOption("霞鹜臻楷", "霞鹜臻楷", "清雅手写楷体，清晰耐读（默认）", "霞鹜臻楷.ttf"),
    FontOption("余繁真素体", "余繁真素体", "纤细几何美术体", "余繁真素体.otf"),
    FontOption("猫啃什锦黑", "猫啃什锦黑", "俏皮圆润粗黑体", "猫啃什锦黑.ttf"),
    FontOption("明达明达无锋体", "明达明达无锋体", "纤巧柔美无锋笔触", "明达明达无锋体.ttf"),
    FontOption("阿里妈妈刀隶体", "阿里妈妈刀隶体", "俊朗古风隶书刀锋", "阿里妈妈刀隶体.ttf"),
    FontOption("也字工厂小石头", "也字工厂小石头", "活泼手绘卡通体", "也字工厂小石头.ttf"),
    FontOption("system", "微软雅黑（系统默认）", "经典清晰无衬线", ""),
]

_FONT_FAMILY_CACHE: Dict[str, str] = {}  # str(path) -> resolved Qt family
_LOADED_FONT_FAMILY: str = "Microsoft YaHei UI"
_ACTIVE_FONT_SIZE_PX: int = 14


def fonts_assets_dir() -> Path:
    """Read-only bundled fonts directory (inside _MEIPASS when packaged as EXE)."""
    from app.config import BUNDLED_ASSETS_DIR

    return BUNDLED_ASSETS_DIR / "fonts"


def user_fonts_dir() -> Path:
    """Writable user fonts directory next to the app/EXE for extra imported fonts."""
    from app.config import APP_ROOT

    return APP_ROOT / "assets" / "fonts"


def _find_font_file(filename: str) -> Optional[Path]:
    for base in (user_fonts_dir(), fonts_assets_dir()):
        cand = base / filename
        if cand.is_file():
            return cand
    return None


def list_available_fonts() -> List[FontOption]:
    """Return curated bundled fonts (plus any extra .ttf/.otf in bundled or user assets/fonts)."""
    known_files = {opt.filename for opt in BUNDLED_FONTS if opt.filename}
    result: List[FontOption] = []
    for opt in BUNDLED_FONTS:
        if not opt.filename or _find_font_file(opt.filename) is not None:
            result.append(opt)
    seen_extra: set[str] = set()
    for d in (fonts_assets_dir(), user_fonts_dir()):
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.suffix.lower() in (".otf", ".ttf") and p.name not in known_files and p.name not in seen_extra:
                seen_extra.add(p.name)
                result.append(FontOption(p.stem, p.stem, "额外导入字体", p.name))
    return result


def register_font_file(path: Path) -> str:
    """Register a font file with QFontDatabase once and return its Qt family name."""
    key = str(path.resolve())
    if key in _FONT_FAMILY_CACHE:
        return _FONT_FAMILY_CACHE[key]
    if not path.is_file():
        return ""
    fid = QFontDatabase.addApplicationFont(str(path))
    if fid < 0:
        return ""
    families = QFontDatabase.applicationFontFamilies(fid)
    if not families:
        return ""
    fam = families[0]
    QFont.insertSubstitutions(fam, ["Microsoft YaHei UI", "Segoe UI"])
    _FONT_FAMILY_CACHE[key] = fam
    return fam


def activate_font(
    font_key: str = "霞鹜臻楷",
    custom_font_path: str = "",
    font_size_px: int = 14,
    app: Optional[QApplication] = None,
) -> str:
    """Activate one of the bundled fonts, system default, or a custom font file."""
    global _LOADED_FONT_FAMILY, _ACTIVE_FONT_SIZE_PX
    _ACTIVE_FONT_SIZE_PX = max(11, min(22, int(font_size_px)))

    fam = ""
    if font_key == "system":
        fam = "Microsoft YaHei UI"
    elif font_key == "custom" and custom_font_path:
        fam = register_font_file(Path(custom_font_path))
    else:
        matched_file: Optional[Path] = None
        for opt in list_available_fonts():
            if opt.key == font_key and opt.filename:
                matched_file = _find_font_file(opt.filename)
                break
        if matched_file is None and font_key:
            for ext in (".otf", ".ttf"):
                cand = _find_font_file(f"{font_key}{ext}")
                if cand is not None:
                    matched_file = cand
                    break
        if matched_file is None:
            matched_file = _find_font_file("霞鹜臻楷.ttf")
        if matched_file is not None:
            fam = register_font_file(matched_file)

    _LOADED_FONT_FAMILY = fam or "Microsoft YaHei UI"
    if app is not None:
        app.setFont(make_app_font())
    return _LOADED_FONT_FAMILY


def load_app_font(app: Optional[QApplication] = None, font_key: str = "霞鹜臻楷", font_size_px: int = 14) -> str:
    """Backward-compatible wrapper that activates the configured font."""
    return activate_font(font_key=font_key, font_size_px=font_size_px, app=app)


def app_font_family() -> str:
    return _LOADED_FONT_FAMILY or "Microsoft YaHei UI"


def app_font_size_px() -> int:
    return _ACTIVE_FONT_SIZE_PX


def make_app_font(point_size: Optional[int] = None, bold: bool = False, scale: float = 1.0) -> QFont:
    """Create a QFont using the active custom font with clean fallback for digits & symbols."""
    f = QFont(app_font_family())
    if point_size is not None:
        f.setPointSize(max(7, int(round(point_size * scale))))
    else:
        f.setPixelSize(max(10, int(round(_ACTIVE_FONT_SIZE_PX * scale))))
    if bold:
        f.setBold(True)
    f.setStyleStrategy(QFont.PreferAntialias)
    return f


# ---------------------------------------------------------------------------
# Diffraction Foil Optical Spectrum Presets & Dynamic LUT Builder
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FoilPresetMeta:
    key: str
    name: str
    subtitle: str
    preview_colors: Tuple[str, str, str]


FOIL_PRESETS: Dict[str, FoilPresetMeta] = {
    "rainbow": FoilPresetMeta("rainbow", "全息衍射（经典彩虹）", "1500nm 物理光栅 1~3 级全光谱", ("#7ce8ff", "#d8a4ff", "#7be0a4")),
    "aurora": FoilPresetMeta("aurora", "冰蓝极光", "极地冰青 · 钴蓝 · 电光紫", ("#5beeff", "#7d98ff", "#c58eff")),
    "gold": FoilPresetMeta("gold", "流金暖焰", "香槟金 · 琥珀橙 · 玫瑰金", ("#ffe08a", "#ffb36b", "#ff8eb3")),
    "sakura": FoilPresetMeta("sakura", "樱粉幻梦", "樱桃粉 · 柔桃珠光 · 薰衣草紫", ("#ff9ec7", "#ffd0b8", "#c8a2ff")),
    "emerald": FoilPresetMeta("emerald", "翠玉星芒", "翡翠青 · 碧玉翠 · 晨雾蓝", ("#6af0b6", "#5be2f5", "#b9ff9e")),
    "silver": FoilPresetMeta("silver", "纯银素箔", "高对比拉丝液态银白", ("#b8b9c6", "#f4f4fa", "#a8adbe")),
    "custom": FoilPresetMeta("custom", "自定义主光色", "基于你选定的主色生成虹彩衍射", ("#7be8ff", "#ffffff", "#a898ff")),
}


def _wavelength_to_rgb(wl: float) -> Tuple[float, float, float]:
    """Approximate visible spectrum (380..780 nm) -> smooth sRGB tuple in [0, 1]."""
    if wl < 380.0 or wl > 780.0:
        return (0.0, 0.0, 0.0)

    if wl < 440.0:
        r, g, b = -(wl - 440.0) / (440.0 - 380.0), 0.0, 1.0
    elif wl < 490.0:
        r, g, b = 0.0, (wl - 440.0) / (490.0 - 440.0), 1.0
    elif wl < 510.0:
        r, g, b = 0.0, 1.0, -(wl - 510.0) / (510.0 - 490.0)
    elif wl < 580.0:
        r, g, b = (wl - 510.0) / (580.0 - 510.0), 1.0, 0.0
    elif wl < 645.0:
        r, g, b = 1.0, -(wl - 645.0) / (645.0 - 580.0), 0.0
    else:
        r, g, b = 1.0, 0.0, 0.0

    if wl < 420.0:
        factor = 0.3 + 0.7 * (wl - 380.0) / 40.0
    elif wl > 700.0:
        factor = 0.3 + 0.7 * (780.0 - wl) / 80.0
    else:
        factor = 1.0

    gamma = 0.82
    return (
        pow(max(0.0, r * factor), gamma),
        pow(max(0.0, g * factor), gamma),
        pow(max(0.0, b * factor), gamma),
    )


def _lerp_rgb_stops(u: float, stops: List[Tuple[float, Tuple[float, float, float]]]) -> Tuple[float, float, float]:
    if u <= stops[0][0]:
        return stops[0][1]
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if p0 <= u <= p1:
            t = (u - p0) / max(1e-6, p1 - p0)
            # Smoothstep for silky optical transitions
            t = t * t * (3.0 - 2.0 * t)
            return (
                c0[0] + (c1[0] - c0[0]) * t,
                c0[1] + (c1[1] - c0[1]) * t,
                c0[2] + (c1[2] - c0[2]) * t,
            )
    return stops[-1][1]


def _hex_to_rgb01(hex_color: str) -> Tuple[float, float, float]:
    c = QColor(hex_color)
    if not c.isValid():
        c = QColor("#7be8ff")
    return (c.redF(), c.greenF(), c.blueF())


def _build_harmonic_stops_for_custom(hex_color: str) -> List[Tuple[float, Tuple[float, float, float]]]:
    r, g, b = _hex_to_rgb01(hex_color)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    s_hi = min(1.0, max(0.45, s))
    v_hi = min(1.0, max(0.85, v))
    c_left = colorsys.hsv_to_rgb((h - 0.13) % 1.0, s_hi, v_hi)
    c_mid = colorsys.hsv_to_rgb(h, s_hi, v_hi)
    c_right = colorsys.hsv_to_rgb((h + 0.13) % 1.0, s_hi, v_hi)
    c_pearl = (0.94, 0.95, 0.99)
    return [
        (0.00, c_pearl),
        (0.28, c_mid),
        (0.62, c_left),
        (0.86, c_right),
        (1.00, c_mid),
    ]


_PRESET_STOPS: Dict[str, List[Tuple[float, Tuple[float, float, float]]]] = {
    "aurora": [
        (0.00, (0.90, 0.95, 1.00)),
        (0.25, (0.36, 0.93, 1.00)),
        (0.55, (0.49, 0.60, 1.00)),
        (0.80, (0.78, 0.56, 1.00)),
        (1.00, (0.45, 0.96, 0.85)),
    ],
    "gold": [
        (0.00, (1.00, 0.97, 0.88)),
        (0.26, (1.00, 0.86, 0.48)),
        (0.56, (1.00, 0.64, 0.42)),
        (0.82, (0.98, 0.54, 0.68)),
        (1.00, (0.96, 0.88, 0.66)),
    ],
    "sakura": [
        (0.00, (1.00, 0.95, 0.98)),
        (0.26, (1.00, 0.62, 0.79)),
        (0.55, (1.00, 0.82, 0.72)),
        (0.80, (0.78, 0.63, 1.00)),
        (1.00, (0.64, 0.86, 1.00)),
    ],
    "emerald": [
        (0.00, (0.92, 1.00, 0.97)),
        (0.28, (0.42, 0.95, 0.72)),
        (0.58, (0.35, 0.88, 0.96)),
        (0.82, (0.72, 1.00, 0.62)),
        (1.00, (0.48, 0.94, 0.82)),
    ],
    "silver": [
        (0.00, (0.97, 0.97, 1.00)),
        (0.30, (0.76, 0.77, 0.84)),
        (0.60, (0.90, 0.91, 0.96)),
        (0.85, (0.66, 0.68, 0.76)),
        (1.00, (0.92, 0.93, 0.98)),
    ],
}


def build_diffraction_spectrum(
    steps: int = 256,
    period_nm: float = 1500.0,
    light_mode: bool = False,
    preset: str = "rainbow",
    custom_hex: str = "#7be8ff",
    intensity: float = 1.0,
) -> List[Tuple[int, int, int]]:
    """Compute a symmetrical 1D diffraction foil spectrum LUT across u in [-1, 1]."""
    lut: List[Tuple[int, int, int]] = []
    orders = ((1, 1.0), (2, 0.52), (3, 0.30))
    custom_stops = _build_harmonic_stops_for_custom(custom_hex) if preset == "custom" else None
    preset_stops = custom_stops if preset == "custom" else _PRESET_STOPS.get(preset)
    sat_scale = max(0.0, min(1.5, float(intensity)))

    for i in range(steps):
        u = (i / max(1, steps - 1)) * 2.0 - 1.0  # [-1, 1]
        abs_u = abs(u)
        zero_order = math.exp(-((abs_u / 0.14) ** 2))

        if preset == "rainbow" or preset_stops is None:
            sr = sg = sb = 0.0
            for m, w in orders:
                wl = period_nm * abs_u / m
                r, g, b = _wavelength_to_rgb(wl)
                sr += r * w
                sg += g * w
                sb += b * w
        else:
            pr, pg, pb = _lerp_rgb_stops(abs_u, preset_stops)
            sr, sg, sb = pr * 0.95, pg * 0.95, pb * 0.95

        # Neutral brushed silver reference for intensity scaling
        neutral = 0.76 if light_mode else (0.36 + 0.52 * zero_order)
        sr = neutral * (1.0 - min(1.0, sat_scale)) + sr * sat_scale
        sg = neutral * (1.0 - min(1.0, sat_scale)) + sg * sat_scale
        sb = neutral * (1.0 - min(1.0, sat_scale)) + sb * sat_scale

        if light_mode:
            br, bg, bb = 0.79, 0.785, 0.835
            r_out = br + 0.22 * zero_order + 0.32 * (sr - 0.15)
            g_out = bg + 0.22 * zero_order + 0.30 * (sg - 0.15)
            b_out = bb + 0.23 * zero_order + 0.34 * (sb - 0.15)
        else:
            br = 0.13 + 0.65 * zero_order
            bg = 0.125 + 0.65 * zero_order
            bb = 0.175 + 0.70 * zero_order
            r_out = br + 0.86 * sr
            g_out = bg + 0.84 * sg
            b_out = bb + 0.90 * sb

        def _clamp_byte(v: float) -> int:
            v = max(0.0, min(1.0, v / (1.0 + 0.22 * max(0.0, v - 0.85))))
            return int(round(v * 255.0))

        lut.append((_clamp_byte(r_out), _clamp_byte(g_out), _clamp_byte(b_out)))
    return lut


_ACTIVE_FOIL_PRESET: str = "rainbow"
_ACTIVE_FOIL_CUSTOM_HEX: str = "#7be8ff"
_ACTIVE_FOIL_INTENSITY: float = 1.0
_SHOW_CROP_MARKS: bool = True

_DARK_SPECTRUM_LUT = build_diffraction_spectrum(256, 1500.0, light_mode=False)
_LIGHT_SPECTRUM_LUT = build_diffraction_spectrum(256, 1500.0, light_mode=True)


def set_foil_style(
    preset: str = "rainbow",
    custom_hex: str = "#7be8ff",
    intensity_pct: int = 100,
    show_crop_marks: bool = True,
) -> None:
    """Recompute the diffraction LUTs immediately for live preview and runtime customization."""
    global _ACTIVE_FOIL_PRESET, _ACTIVE_FOIL_CUSTOM_HEX, _ACTIVE_FOIL_INTENSITY
    global _SHOW_CROP_MARKS, _DARK_SPECTRUM_LUT, _LIGHT_SPECTRUM_LUT

    _ACTIVE_FOIL_PRESET = preset if preset in FOIL_PRESETS else "rainbow"
    _ACTIVE_FOIL_CUSTOM_HEX = custom_hex or "#7be8ff"
    _ACTIVE_FOIL_INTENSITY = max(0.0, min(1.5, intensity_pct / 100.0))
    _SHOW_CROP_MARKS = bool(show_crop_marks)

    _DARK_SPECTRUM_LUT = build_diffraction_spectrum(
        256,
        1500.0,
        light_mode=False,
        preset=_ACTIVE_FOIL_PRESET,
        custom_hex=_ACTIVE_FOIL_CUSTOM_HEX,
        intensity=_ACTIVE_FOIL_INTENSITY,
    )
    _LIGHT_SPECTRUM_LUT = build_diffraction_spectrum(
        256,
        1500.0,
        light_mode=True,
        preset=_ACTIVE_FOIL_PRESET,
        custom_hex=_ACTIVE_FOIL_CUSTOM_HEX,
        intensity=_ACTIVE_FOIL_INTENSITY,
    )


def foil_accent_stops() -> Tuple[str, str, str]:
    """Return 3 hex stops representing the active foil color scheme (for QSS sliders/selections)."""
    c1 = sample_diffraction_color(0.22, light_mode=False)
    c2 = sample_diffraction_color(0.50, light_mode=False)
    c3 = sample_diffraction_color(0.78, light_mode=False)
    return (c1.name(), c2.name(), c3.name())


def sample_diffraction_color(t: float, light_mode: bool = False, alpha: int = 255) -> QColor:
    """Sample cyclic diffraction LUT at phase t (wraps smoothly every 1.0)."""
    lut = _LIGHT_SPECTRUM_LUT if light_mode else _DARK_SPECTRUM_LUT
    n = len(lut)
    ft = t % 1.0
    idx = int(ft * (n - 1)) % n
    r, g, b = lut[idx]
    return QColor(r, g, b, alpha)


def make_foil_linear_gradient(
    p0: QPointF,
    p1: QPointF,
    shift: float,
    light_mode: bool = False,
    alpha: int = 255,
    stops: int = 12,
) -> QLinearGradient:
    """Build a smooth QLinearGradient sampled from the active diffraction spectrum."""
    grad = QLinearGradient(p0, p1)
    for i in range(stops + 1):
        pos = i / stops
        grad.setColorAt(pos, sample_diffraction_color(pos * 0.92 + shift, light_mode=light_mode, alpha=alpha))
    return grad


# ---------------------------------------------------------------------------
# Pointer-is-the-Lamp 60fps Controller
# ---------------------------------------------------------------------------

class FoilLampController(QObject):
    """Tracks cursor across the window as a virtual light source; orbits via Lissajous when idle."""

    lampChanged = pyqtSignal(float, float, float)  # (norm_x, norm_y, phase_seconds)

    def __init__(self, host_window: QWidget, fps: int = 60, ambient_orbit: bool = True) -> None:
        super().__init__(host_window)
        self._host = host_window
        self._widgets: WeakSet[QWidget] = WeakSet()

        self.norm_x: float = 0.62
        self.norm_y: float = 0.24
        self._target_x: float = 0.62
        self._target_y: float = 0.24
        self.phase: float = 0.0

        now = time.monotonic()
        self._start_t = now
        self._last_tick = now
        self._last_pointer_t = now - 5.0
        self._manual_override = False
        self._ambient_orbit = ambient_orbit
        self._fps = fps

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.set_animation_options(fps=fps, ambient_orbit=ambient_orbit)

    def set_animation_options(self, fps: int = 60, ambient_orbit: bool = True) -> None:
        self._fps = int(fps)
        self._ambient_orbit = bool(ambient_orbit)
        if self._fps <= 0:
            self._timer.stop()
        else:
            self._timer.setInterval(max(14, int(1000 / max(10, self._fps))))
            if not self._timer.isActive():
                self._last_tick = time.monotonic()
                self._timer.start()
        self.refresh_all()

    def register(self, widget: QWidget) -> None:
        self._widgets.add(widget)

    def refresh_all(self) -> None:
        """Force immediate repaint of all subscribed foil widgets (e.g. after settings change)."""
        self._notify_widgets()

    def set_lamp_normalized(self, nx: float, ny: float, lock: bool = False) -> None:
        self.norm_x = max(0.0, min(1.0, nx))
        self.norm_y = max(0.0, min(1.0, ny))
        self._target_x = self.norm_x
        self._target_y = self.norm_y
        self._manual_override = lock
        self._notify_widgets()

    def lamp_in_widget(self, widget: QWidget) -> QPointF:
        if not self._host or self._host.width() <= 0 or self._host.height() <= 0:
            return QPointF(widget.width() * self.norm_x, widget.height() * self.norm_y)
        host_pt = QPointF(self._host.width() * self.norm_x, self._host.height() * self.norm_y)
        global_pt = self._host.mapToGlobal(host_pt.toPoint())
        local_pt = widget.mapFromGlobal(global_pt)
        return QPointF(local_pt.x(), local_pt.y())

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if self._fps <= 0:
            return False
        etype = event.type()
        if etype in (QEvent.MouseMove, QEvent.HoverMove):
            if self._host and self._host.isVisible() and self._host.width() > 0 and self._host.height() > 0:
                gpos = event.globalPos() if hasattr(event, "globalPos") else None
                if gpos is not None:
                    local = self._host.mapFromGlobal(gpos)
                    nx = local.x() / max(1, self._host.width())
                    ny = local.y() / max(1, self._host.height())
                    if -0.15 <= nx <= 1.15 and -0.15 <= ny <= 1.15:
                        self._target_x = max(0.0, min(1.0, nx))
                        self._target_y = max(0.0, min(1.0, ny))
                        self._last_pointer_t = time.monotonic()
                        self._manual_override = False
        return False

    def _tick(self) -> None:
        if self._manual_override:
            return
        if not self._host or not self._host.isVisible():
            return

        now = time.monotonic()
        dt = min(0.05, max(0.001, now - self._last_tick))
        self._last_tick = now
        t = now - self._start_t
        self.phase = t

        idle_sec = now - self._last_pointer_t
        if idle_sec > 3.2:
            if not self._ambient_orbit:
                # Gently finish damping to target, then stay calm
                if abs(self._target_x - self.norm_x) < 0.002 and abs(self._target_y - self.norm_y) < 0.002:
                    return
                ease = 1.0 - math.exp(-dt * 12.0)
            else:
                self._target_x = 0.5 + 0.42 * math.sin(0.55 * t)
                self._target_y = 0.40 + 0.32 * math.sin(0.85 * t + 1.2)
                ease = 1.0 - math.exp(-dt * 2.5)
        else:
            ease = 1.0 - math.exp(-dt * 16.0)

        self.norm_x += (self._target_x - self.norm_x) * ease
        self.norm_y += (self._target_y - self.norm_y) * ease
        self._notify_widgets()

    def _notify_widgets(self) -> None:
        for w in list(self._widgets):
            try:
                if w.isVisible():
                    w.update()
            except RuntimeError:
                pass
        self.lampChanged.emit(self.norm_x, self.norm_y, self.phase)


# ---------------------------------------------------------------------------
# Diffraction Foil Custom Widgets
# ---------------------------------------------------------------------------

class FoilStarBadge(QWidget):
    """Die-cut 4-point holographic star emblem (rotated 14 deg, crisp border, live foil)."""

    def __init__(self, lamp: Optional[FoilLampController] = None, size: int = 38, parent=None) -> None:
        super().__init__(parent)
        self._lamp = lamp
        self.setFixedSize(size, size)
        if lamp is not None:
            lamp.register(self)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        r_outer = min(w, h) * 0.43
        r_inner = r_outer * 0.28

        painter.save()
        painter.translate(cx, cy)
        painter.rotate(14.0)

        path = QPainterPath()
        pts = [
            QPointF(0, -r_outer),
            QPointF(r_outer, 0),
            QPointF(0, r_outer),
            QPointF(-r_outer, 0),
        ]
        path.moveTo(pts[0])
        path.quadTo(QPointF(r_inner, -r_inner), pts[1])
        path.quadTo(QPointF(r_inner, r_inner), pts[2])
        path.quadTo(QPointF(-r_inner, r_inner), pts[3])
        path.quadTo(QPointF(-r_inner, -r_inner), pts[0])
        path.closeSubpath()

        shift = 0.2
        if self._lamp is not None:
            shift = self._lamp.norm_x * 0.75 + self._lamp.norm_y * 0.35 + self._lamp.phase * 0.04

        grad = make_foil_linear_gradient(
            QPointF(-r_outer, -r_outer),
            QPointF(r_outer, r_outer),
            shift=shift,
            light_mode=False,
            alpha=255,
            stops=10,
        )

        pal = get_ui_palette()
        rim_color = QColor("#1a1924") if pal.is_light else QColor("#f3f2f7")
        painter.setPen(QPen(rim_color, 2.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(grad)
        painter.drawPath(path)

        spec = QRadialGradient(QPointF(-r_outer * 0.18, -r_outer * 0.22), r_outer * 0.7)
        spec.setColorAt(0.0, QColor(255, 255, 255, 195))
        spec.setColorAt(0.55, QColor(255, 255, 255, 45))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(spec)
        painter.drawPath(path)
        painter.restore()


class FoilTitleLabel(QWidget):
    """Headline text clipped to a live silver + holographic diffraction gradient."""

    def __init__(
        self,
        text: str,
        lamp: Optional[FoilLampController] = None,
        scale: float = 1.85,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._text = text
        self._lamp = lamp
        self._scale = scale
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        if lamp is not None:
            lamp.register(self)

    def _build_font(self) -> QFont:
        return make_app_font(bold=True, scale=self._scale)

    def refresh_metrics(self) -> None:
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._build_font())
        return QSize(fm.horizontalAdvance(self._text) + 14, fm.height() + 6)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        f = self._build_font()
        fm = QFontMetrics(f)
        baseline_y = (self.height() + fm.ascent() - fm.descent()) / 2.0

        path = QPainterPath()
        path.addText(QPointF(2.0, baseline_y), f, self._text)

        nx = self._lamp.norm_x if self._lamp else 0.5
        ny = self._lamp.norm_y if self._lamp else 0.3
        shift = nx * 0.65 + ny * 0.25
        pal = get_ui_palette()

        # 1. Metallic base inside text glyphs (dark gunmetal on Ivory Light, bright silver on Dark)
        base_grad = QLinearGradient(0, 0, self.width(), self.height())
        if pal.is_light:
            base_grad.setColorAt(0.00, QColor("#242333"))
            base_grad.setColorAt(0.45, QColor("#3d3c52"))
            base_grad.setColorAt(1.00, QColor("#181722"))
        else:
            base_grad.setColorAt(0.00, QColor("#d6d5e0"))
            base_grad.setColorAt(0.32, QColor("#f5f4fa"))
            base_grad.setColorAt(0.65, QColor("#b9b8c7"))
            base_grad.setColorAt(1.00, QColor("#efeff6"))
        painter.fillPath(path, base_grad)

        # 2. Holographic diffraction overlay clipped to glyphs
        foil_alpha = int(min(220, (145 if pal.is_light else 160) * max(0.15, _ACTIVE_FOIL_INTENSITY)))
        foil_grad = make_foil_linear_gradient(
            QPointF(-self.width() * 0.2, 0),
            QPointF(self.width() * 1.2, self.height()),
            shift=shift,
            light_mode=False,
            alpha=foil_alpha,
            stops=14,
        )
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(self.rect(), foil_grad)

        # 3. Radial specular highlight tracking pointer lamp
        lamp_pt = self._lamp.lamp_in_widget(self) if self._lamp else QPointF(self.width() * 0.5, 0)
        sx = max(-40.0, min(self.width() + 40.0, lamp_pt.x()))
        sy = max(-20.0, min(self.height() + 20.0, lamp_pt.y()))
        spec = QRadialGradient(QPointF(sx, sy), max(self.width() * 0.55, 80.0))
        spec.setColorAt(0.0, QColor(255, 255, 255, 160 if pal.is_light else 210))
        spec.setColorAt(0.35, QColor(235, 240, 255, 55 if pal.is_light else 85))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(self.rect(), spec)
        painter.restore()


class DiffractionHeaderBanner(QFrame):
    """Top print-sheet header with pointer-reactive diffraction glow, crop marks & crosshairs."""

    def __init__(self, lamp: Optional[FoilLampController] = None, parent=None) -> None:
        super().__init__(parent)
        self._lamp = lamp
        self.setObjectName("HeroHeader")
        if lamp is not None:
            lamp.register(self)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        r = QRectF(self.rect())
        pal = get_ui_palette()
        painter.fillRect(r, QColor(pal.bg_sheet))

        inten = _ACTIVE_FOIL_INTENSITY
        if inten > 0.01:
            lx = r.width() * (self._lamp.norm_x if self._lamp else 0.6)
            ly = r.height() * (0.15 + 0.7 * (self._lamp.norm_y if self._lamp else 0.25))

            bloom = QRadialGradient(QPointF(lx, ly), max(r.width() * 0.42, 260.0))
            a1 = int(min(110, (55 if pal.is_light else 48) * inten))
            a2 = int(min(50, 18 * inten))
            c_mid = sample_diffraction_color(
                (self._lamp.norm_x if self._lamp else 0.5) * 0.7 + 0.18, light_mode=pal.is_light, alpha=a1
            )
            c_edge = sample_diffraction_color(
                (self._lamp.norm_x if self._lamp else 0.5) * 0.7 + 0.52, light_mode=pal.is_light, alpha=a2
            )
            bloom.setColorAt(0.0, QColor(255, 255, 255, int(36 * min(1.2, inten))))
            bloom.setColorAt(0.32, c_mid)
            bloom.setColorAt(0.68, c_edge)
            bloom.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.fillRect(r, bloom)

            conic = QConicalGradient(QPointF(lx, ly), (self._lamp.norm_x if self._lamp else 0.5) * 140.0)
            ray_a = int(min(48, 22 * inten))
            c_a = sample_diffraction_color(0.15, light_mode=False, alpha=ray_a)
            c_b = sample_diffraction_color(0.45, light_mode=False, alpha=ray_a)
            c_c = sample_diffraction_color(0.75, light_mode=False, alpha=ray_a)
            conic.setColorAt(0.00, c_a)
            conic.setColorAt(0.20, QColor(255, 255, 255, 0))
            conic.setColorAt(0.42, c_b)
            conic.setColorAt(0.60, QColor(255, 255, 255, 0))
            conic.setColorAt(0.78, c_c)
            conic.setColorAt(1.00, c_a)
            painter.fillRect(r, conic)

        if _SHOW_CROP_MARKS:
            mark_c = QColor(22, 21, 32, 42) if pal.is_light else QColor(255, 255, 255, 34)
            painter.setPen(QPen(mark_c, 1.0))
            m = 7.0
            cl = 9.0
            painter.drawLine(QPointF(m, m), QPointF(m + cl, m))
            painter.drawLine(QPointF(m, m), QPointF(m, m + cl))
            painter.drawLine(QPointF(r.width() - m, m), QPointF(r.width() - m - cl, m))
            painter.drawLine(QPointF(r.width() - m, m), QPointF(r.width() - m, m + cl))

            cx = r.width() * 0.5
            cy = 9.0
            painter.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
            painter.drawLine(QPointF(cx - 6.0, cy), QPointF(cx + 6.0, cy))
            painter.drawLine(QPointF(cx, cy - 5.0), QPointF(cx, cy + 5.0))


class DiffractionSpectrumBar(QWidget):
    """Live 3px grating-equation spectrum strip directly below the hero banner."""

    def __init__(self, lamp: Optional[FoilLampController] = None, height: int = 3, parent=None) -> None:
        super().__init__(parent)
        self._lamp = lamp
        self.setFixedHeight(height)
        if lamp is not None:
            lamp.register(self)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        w, h = self.width(), self.height()
        shift = 0.0
        if self._lamp is not None:
            shift = self._lamp.norm_x * 0.85 + self._lamp.phase * 0.03

        grad = make_foil_linear_gradient(
            QPointF(0, 0),
            QPointF(w, 0),
            shift=shift,
            light_mode=False,
            alpha=235,
            stops=20,
        )
        painter.fillRect(0, 0, w, h, grad)

        lx = w * (self._lamp.norm_x if self._lamp else 0.5)
        spec = QRadialGradient(QPointF(lx, h / 2.0), max(80.0, w * 0.14))
        spec.setColorAt(0.0, QColor(255, 255, 255, 210))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(0, 0, w, h, spec)


class FoilButton(QPushButton):
    """Animated Diffraction Foil pill button ('light', 'ring', 'mode', 'slot')."""

    def __init__(
        self,
        text: str = "",
        variant: str = "ring",
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(text, parent)
        self._variant = variant
        self._lamp = lamp
        self._hovered = False
        self._pressed = False
        self._hover_t = 0.0
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_Hover, True)
        if lamp is not None:
            lamp.register(self)

    def _button_font(self, bold: bool = False) -> QFont:
        return make_app_font(bold=bold, scale=0.96 if self._variant == "slot" else 1.0)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._button_font(bold=(self._variant in ("light", "mode"))))
        tw = fm.horizontalAdvance(self.text())
        th = fm.height()
        pad_x = 36 if self._variant in ("light", "mode") else (30 if self._variant == "ring" else 26)
        pad_y = 14 if self._variant in ("light", "mode") else 12
        return QSize(max(70, tw + pad_x), max(34, th + pad_y))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        target_h = 1.0 if self._hovered else 0.0
        self._hover_t += (target_h - self._hover_t) * 0.28

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        dy = 1.0 if self._pressed else (-0.8 * self._hover_t)
        rect = QRectF(1.5, 1.5 + max(0.0, dy), w - 3.0, h - 3.0)
        if dy < 0:
            rect.translate(0.0, dy * 0.5)
        radius = rect.height() / 2.0

        enabled = self.isEnabled()
        checked = self.isCheckable() and self.isChecked()
        pal = get_ui_palette()
        inten = _ACTIVE_FOIL_INTENSITY

        is_light = (self._variant == "light") or (self._variant == "mode" and checked)
        is_ring = (self._variant == "ring") or (self._variant == "slot" and checked)

        nx = self._lamp.norm_x if self._lamp else 0.55
        ny = self._lamp.norm_y if self._lamp else 0.25
        phase = self._lamp.phase if self._lamp else 0.0
        shift = nx * 0.8 + ny * 0.3 + phase * 0.025
        lamp_pt = self._lamp.lamp_in_widget(self) if self._lamp else QPointF(w * 0.5, 0)

        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        if not enabled:
            painter.setPen(QPen(QColor(22, 21, 32, 30) if pal.is_light else QColor(255, 255, 255, 22), 1.0))
            painter.setBrush(QColor("#e5e5ee") if pal.is_light else QColor("#18171f"))
            painter.drawPath(path)
            painter.setPen(QColor("#9291a1") if pal.is_light else QColor("#5d5c69"))
            painter.setFont(self._button_font(bold=False))
            painter.drawText(rect, Qt.AlignCenter, self.text())
            return

        if is_light:
            base = QLinearGradient(rect.topLeft(), rect.bottomRight())
            if pal.is_light:
                # High-contrast obsidian metallic pill on Ivory Paper sheet
                base.setColorAt(0.00, QColor("#201f2d"))
                base.setColorAt(0.38, QColor("#323146"))
                base.setColorAt(0.72, QColor("#232231"))
                base.setColorAt(1.00, QColor("#181722"))
            else:
                base.setColorAt(0.00, QColor("#b7b6c3"))
                base.setColorAt(0.33, QColor("#ecebf3"))
                base.setColorAt(0.66, QColor("#c1c0cd"))
                base.setColorAt(1.00, QColor("#f0eff7"))
            painter.fillPath(path, base)

            foil_alpha = int(min(220, (115 + 55 * self._hover_t) * max(0.1, inten)))
            foil = make_foil_linear_gradient(
                QPointF(rect.left() - rect.width() * 0.25, rect.top()),
                QPointF(rect.right() + rect.width() * 0.25, rect.bottom()),
                shift=shift,
                light_mode=not pal.is_light,
                alpha=foil_alpha,
                stops=12,
            )
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(rect, foil)

            sx = max(rect.left() - 30.0, min(rect.right() + 30.0, lamp_pt.x()))
            sy = max(rect.top() - 20.0, min(rect.bottom() + 20.0, lamp_pt.y()))
            spec = QRadialGradient(QPointF(sx, sy), max(rect.width() * 0.65, 70.0))
            spec.setColorAt(0.0, QColor(255, 255, 255, int((110 if pal.is_light else 175) + 45 * self._hover_t)))
            spec.setColorAt(0.5, QColor(255, 255, 255, 35))
            spec.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(rect, spec)
            painter.restore()

            rim_grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            rim_grad.setColorAt(0.0, QColor(255, 255, 255, 190 if not pal.is_light else 120))
            rim_grad.setColorAt(1.0, QColor(145, 144, 162, 160))
            painter.setPen(QPen(QBrush(rim_grad), 1.2))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

            painter.setFont(self._button_font(bold=True))
            painter.setPen(QColor("#f5f5fc") if pal.is_light else QColor("#16151c"))
            painter.drawText(rect, Qt.AlignCenter, self.text())

        elif is_ring:
            if pal.is_light:
                bg = QColor("#f4f4fa") if self._hovered else QColor("#ffffff")
            else:
                bg = QColor(pal.bg_button_hover) if self._hovered else QColor(pal.bg_button)
            painter.fillPath(path, bg)

            if (self._hover_t > 0.02 or checked) and inten > 0.05:
                painter.save()
                painter.setClipPath(path)
                sx = max(rect.left() - 20.0, min(rect.right() + 20.0, lamp_pt.x()))
                sy = max(rect.top() - 15.0, min(rect.bottom() + 15.0, lamp_pt.y()))
                glow = QRadialGradient(QPointF(sx, sy), max(rect.width() * 0.65, 60.0))
                tint = sample_diffraction_color(
                    shift + 0.25,
                    light_mode=False,
                    alpha=int(min(120, (36 + 38 * self._hover_t) * inten)),
                )
                glow.setColorAt(0.0, tint)
                glow.setColorAt(1.0, QColor(0, 0, 0, 0))
                painter.fillRect(rect, glow)
                painter.restore()

            ring_grad = make_foil_linear_gradient(
                rect.topLeft(),
                rect.bottomRight(),
                shift=shift + 0.15,
                light_mode=False,
                alpha=int(min(255, (205 + 50 * self._hover_t) * max(0.25, inten))),
                stops=14,
            )
            pen_w = 1.8 if (self._hovered or checked) else 1.4
            painter.setPen(QPen(QBrush(ring_grad), pen_w))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

            painter.setFont(self._button_font(bold=checked))
            painter.setPen(QColor(pal.text_primary))
            painter.drawText(rect, Qt.AlignCenter, self.text())

        else:
            if pal.is_light:
                bg = QColor("#f0f0f8") if self._hovered else QColor("#fafafd")
                base_border = QColor(22, 21, 32, 34)
            else:
                bg = QColor(pal.bg_button_hover) if self._hovered else QColor(pal.bg_card)
                base_border = QColor(255, 255, 255, 32)
            painter.fillPath(path, bg)

            if self._hover_t > 0.05 and inten > 0.05:
                ring_grad = make_foil_linear_gradient(
                    rect.topLeft(),
                    rect.bottomRight(),
                    shift=shift,
                    light_mode=False,
                    alpha=int(min(230, 180 * self._hover_t * inten)),
                    stops=10,
                )
                painter.setPen(QPen(QBrush(ring_grad), 1.3))
            else:
                painter.setPen(QPen(base_border, 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

            painter.setFont(self._button_font(bold=False))
            painter.setPen(QColor(pal.text_primary) if self._hovered else QColor(pal.text_muted))
            painter.drawText(rect, Qt.AlignCenter, self.text())


class FoilCard(QFrame):
    """Cardstock panel with hairline border & subtle pointer-reactive holographic glint."""

    def __init__(
        self,
        lamp: Optional[FoilLampController] = None,
        show_crop_marks: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._lamp = lamp
        self._show_crop_marks = show_crop_marks
        self.setObjectName("FoilCard")
        if lamp is not None:
            lamp.register(self)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        pal = get_ui_palette()
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        radius = 13.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        painter.fillPath(path, QColor(pal.bg_card))

        if not pal.is_light:
            top_glint = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + 36))
            top_glint.setColorAt(0.0, QColor(255, 255, 255, 8))
            top_glint.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillPath(path, top_glint)

        base_pen = QColor(22, 21, 32, 32) if pal.is_light else QColor(255, 255, 255, 26)
        painter.setPen(QPen(base_pen, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        inten = _ACTIVE_FOIL_INTENSITY
        if self._lamp is not None and inten > 0.05:
            lamp_pt = self._lamp.lamp_in_widget(self)
            rad = max(rect.width(), rect.height()) * 0.55
            edge_grad = QRadialGradient(lamp_pt, max(160.0, rad))
            a1 = int(min(200, 140 * inten))
            a2 = int(min(120, 65 * inten))
            c1 = sample_diffraction_color(self._lamp.norm_x * 0.8 + 0.15, light_mode=False, alpha=a1)
            c2 = sample_diffraction_color(self._lamp.norm_x * 0.8 + 0.45, light_mode=False, alpha=a2)
            edge_grad.setColorAt(0.0, QColor(245, 245, 255, int(min(180, 130 * inten))))
            edge_grad.setColorAt(0.32, c1)
            edge_grad.setColorAt(0.62, c2)
            edge_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setPen(QPen(QBrush(edge_grad), 1.25))
            painter.drawPath(path)

        if self._show_crop_marks and _SHOW_CROP_MARKS:
            mark_c = QColor(22, 21, 32, 34) if pal.is_light else QColor(255, 255, 255, 28)
            painter.setPen(QPen(mark_c, 1.0))
            ins = 6.0
            ln = 6.0
            painter.drawLine(QPointF(rect.left() + ins, rect.top() + ins), QPointF(rect.left() + ins + ln, rect.top() + ins))
            painter.drawLine(QPointF(rect.left() + ins, rect.top() + ins), QPointF(rect.left() + ins, rect.top() + ins + ln))
            painter.drawLine(QPointF(rect.right() - ins, rect.bottom() - ins), QPointF(rect.right() - ins - ln, rect.bottom() - ins))
            painter.drawLine(QPointF(rect.right() - ins, rect.bottom() - ins), QPointF(rect.right() - ins, rect.bottom() - ins - ln))
