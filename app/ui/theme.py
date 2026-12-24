"""Dynamic Diffraction Foil QSS generator supporting custom fonts, font sizes, UI palettes, and foil glow accents."""

from __future__ import annotations

from app.ui.diffraction_foil import foil_accent_stops, get_ui_palette


def build_diffraction_qss(
    font_family: str = "LXGW ZhenKai",
    font_size_px: int = 14,
    theme_key: str = "obsidian",
) -> str:
    """Build the full QSS stylesheet for the active font, size, palette, and foil glow colors."""
    pal = get_ui_palette(theme_key)
    c1, c2, c3 = foil_accent_stops()

    fs = max(11, min(22, int(font_size_px)))
    fs_title = fs + 1
    fs_muted = max(11, fs - 1)
    fs_badge = max(11, fs - 1)
    fs_eyebrow = max(10, fs - 3)

    safe_family = font_family.replace('"', "")
    ff = f'"{safe_family}", "Microsoft YaHei UI", "Segoe UI"'

    if pal.is_light:
        badge_bg = "rgba(255, 255, 255, 0.85)"
        badge_text = "#2b2a38"
        pos_bg = "rgba(255, 255, 255, 0.90)"
        pos_border = "rgba(22, 21, 32, 0.16)"
        pos_text = "#2b2a38"
        list_hover = "rgba(22, 21, 32, 0.05)"
        list_sel_bg = f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0.00 rgba(91, 124, 255, 0.14), stop:0.50 rgba(168, 120, 255, 0.12), stop:1.00 rgba(40, 175, 130, 0.12))"
        list_sel_text = "#151420"
        list_sel_border = pal.accent_focus
        danger_bg = "#fcecef"
        danger_hover = "#f7dce1"
        danger_text = "#b42342"
        danger_border = "rgba(180, 35, 66, 0.30)"
        slider_groove = "#dcdce6"
        slider_handle_bg = "#1b1a26"
        slider_handle_border = "#ffffff"
        scroll_handle = "rgba(22, 21, 32, 0.18)"
        scroll_handle_hover = "rgba(22, 21, 32, 0.34)"
        splitter_bg = "rgba(22, 21, 32, 0.08)"
        btn_disabled_bg = "#e8e8f0"
        btn_disabled_text = "#9a99a8"
        sel_bg = "#201f2d"
        sel_text = "#ffffff"
    else:
        badge_bg = "rgba(255, 255, 255, 0.06)"
        badge_text = pal.text_primary
        pos_bg = "rgba(255, 255, 255, 0.07)"
        pos_border = "rgba(255, 255, 255, 0.18)"
        pos_text = pal.text_primary
        list_hover = "rgba(255, 255, 255, 0.06)"
        list_sel_bg = (
            f"qlineargradient(x1:0, y1:0, x2:1, y2:0, "
            f"stop:0.00 rgba(124, 214, 255, 0.18), "
            f"stop:0.50 rgba(196, 164, 255, 0.16), "
            f"stop:1.00 rgba(123, 224, 164, 0.14))"
        )
        list_sel_text = "#ffffff"
        list_sel_border = c1
        danger_bg = "#23161b"
        danger_hover = "#321d24"
        danger_text = "#f4aab8"
        danger_border = "rgba(244, 150, 170, 0.28)"
        slider_groove = "#24232d"
        slider_handle_bg = "#ecebf4"
        slider_handle_border = "rgba(255, 255, 255, 0.85)"
        scroll_handle = "rgba(255, 255, 255, 0.16)"
        scroll_handle_hover = "rgba(255, 255, 255, 0.32)"
        splitter_bg = "rgba(255, 255, 255, 0.06)"
        btn_disabled_bg = pal.bg_subcard
        btn_disabled_text = "#5b5a68"
        sel_bg = "#c9c8d4"
        sel_text = "#16151c"

    return f"""
QMainWindow, QDialog {{
    background-color: {pal.bg_sheet};
    color: {pal.text_primary};
    font-family: {ff};
    font-size: {fs}px;
}}

QWidget {{
    color: {pal.text_primary};
    font-family: {ff};
    font-size: {fs}px;
}}

QFrame#HeroHeader, QFrame#FoilCard {{
    background: transparent;
    border: none;
}}

QLabel#BrandEyebrow {{
    color: {pal.text_eyebrow};
    font-size: {fs_eyebrow}px;
    font-weight: 600;
    letter-spacing: 2px;
    background: transparent;
}}

QLabel#ChapterEyebrow {{
    color: {pal.text_eyebrow};
    font-size: {fs_eyebrow}px;
    font-weight: 700;
    letter-spacing: 1.5px;
    background: transparent;
}}

QFrame#Card {{
    background-color: {pal.bg_card};
    border: 1px solid {pal.border_subtle};
    border-radius: 13px;
}}

QFrame#SubCard {{
    background-color: {pal.bg_subcard};
    border: 1px solid {pal.border_subtle};
    border-radius: 10px;
}}

QFrame#FooterBar {{
    background-color: {pal.bg_footer};
    border-top: 1px solid {pal.border_subtle};
}}

QLabel {{
    background: transparent;
}}

QLabel#SectionTitle {{
    color: {pal.text_primary};
    font-size: {fs_title}px;
    font-weight: 700;
}}

QLabel#Muted {{
    color: {pal.text_muted};
    font-size: {fs_muted}px;
}}

QLabel#Badge {{
    background-color: {badge_bg};
    color: {badge_text};
    border: 1px solid {pal.border_subtle};
    border-radius: 12px;
    padding: 4px 12px;
    font-size: {fs_badge}px;
    font-weight: 600;
}}

QLabel#StatusPositiveBadge {{
    background-color: {pos_bg};
    color: {pos_text};
    border: 1px solid {pos_border};
    border-radius: 15px;
    padding: 5px 14px;
    min-height: 20px;
    font-size: {fs_badge}px;
    font-weight: 600;
}}

QLineEdit, QComboBox, QSpinBox {{
    background-color: {pal.bg_input};
    color: {pal.text_primary};
    border: 1px solid {pal.border_subtle};
    border-radius: 9px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {sel_bg};
    selection-color: {sel_text};
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border: 1px solid {c1};
}}

QComboBox::drop-down {{
    border: none;
    width: 24px;
}}

QComboBox QAbstractItemView {{
    background-color: {pal.bg_card};
    color: {pal.text_primary};
    border: 1px solid {pal.border_hover};
    selection-background-color: {pal.bg_button_hover};
    selection-color: {pal.text_primary};
}}

QListWidget, QTextEdit, QTableWidget {{
    background-color: {pal.bg_input};
    color: {pal.text_primary};
    border: 1px solid {pal.border_subtle};
    border-radius: 10px;
    padding: 5px;
    outline: none;
    gridline-color: {pal.border_subtle};
}}

QHeaderView::section {{
    background-color: {pal.bg_subcard};
    color: {pal.text_muted};
    border: none;
    border-bottom: 1px solid {pal.border_subtle};
    padding: 6px 8px;
    font-weight: 600;
}}

QListWidget::item {{
    padding: 8px 10px;
    border-radius: 7px;
    margin: 1px 0;
}}

QListWidget::item:hover {{
    background-color: {list_hover};
}}

QListWidget::item:selected {{
    background: {list_sel_bg};
    color: {list_sel_text};
    border: 1px solid {list_sel_border};
    font-weight: 600;
}}

QPushButton {{
    background-color: {pal.bg_button};
    color: {pal.text_primary};
    border: 1px solid {pal.border_subtle};
    border-radius: 14px;
    padding: 6px 14px;
    font-weight: 600;
    min-height: 22px;
}}

QPushButton:hover {{
    background-color: {pal.bg_button_hover};
    border-color: {pal.border_hover};
}}

QPushButton:pressed {{
    background-color: {pal.bg_subcard};
}}

QPushButton:disabled {{
    background-color: {btn_disabled_bg};
    color: {btn_disabled_text};
    border-color: {pal.border_subtle};
}}

QPushButton#PrimaryBtn {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:1,
        stop:0.00 #b9b8c6,
        stop:0.35 #ecebf3,
        stop:0.70 #c5c4d2,
        stop:1.00 #f0eff7
    );
    color: #16151c;
    border: 1px solid rgba(255, 255, 255, 0.65);
    border-radius: 17px;
    padding: 8px 22px;
    font-weight: 700;
}}

QPushButton#DangerBtn {{
    background-color: {danger_bg};
    color: {danger_text};
    border: 1px solid {danger_border};
    border-radius: 14px;
}}

QPushButton#DangerBtn:hover {{
    background-color: {danger_hover};
}}

QPushButton#ConflictBadgeBtn {{
    background-color: {danger_bg};
    color: {danger_text};
    border: 1px solid {danger_border};
    border-radius: 15px;
    padding: 5px 13px;
    min-height: 20px;
    font-size: {fs_badge}px;
    font-weight: 700;
}}

QPushButton#ConflictBadgeBtn:hover {{
    background-color: {danger_hover};
}}

QCheckBox, QRadioButton {{
    spacing: 7px;
    color: {pal.text_primary};
    background: transparent;
}}

QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px;
    height: 16px;
}}

QSlider::groove:horizontal {{
    height: 5px;
    background: {slider_groove};
    border-radius: 3px;
}}

QSlider::sub-page:horizontal {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:0,
        stop:0.00 {c1},
        stop:0.50 {c2},
        stop:1.00 {c3}
    );
    border-radius: 3px;
}}

QSlider::handle:horizontal {{
    width: 15px;
    height: 15px;
    margin: -5px 0;
    border-radius: 8px;
    background: {slider_handle_bg};
    border: 1px solid {slider_handle_border};
}}

QScrollBar:vertical {{
    background: {pal.bg_sheet};
    width: 9px;
    border-radius: 4px;
}}

QScrollBar::handle:vertical {{
    background: {scroll_handle};
    min-height: 24px;
    border-radius: 4px;
}}

QScrollBar::handle:vertical:hover {{
    background: {scroll_handle_hover};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}

QScrollBar:horizontal {{
    background: {pal.bg_sheet};
    height: 9px;
    border-radius: 4px;
}}

QScrollBar::handle:horizontal {{
    background: {scroll_handle};
    min-width: 24px;
    border-radius: 4px;
}}

QScrollBar::handle:horizontal:hover {{
    background: {scroll_handle_hover};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

QSplitter::handle {{
    background-color: {splitter_bg};
    width: 3px;
}}

QMenu {{
    background-color: {pal.bg_card};
    color: {pal.text_primary};
    border: 1px solid {pal.border_hover};
    border-radius: 12px;
    padding: 6px;
}}

QMenu::item {{
    padding: 8px 22px 8px 14px;
    border-radius: 8px;
    margin: 2px 0;
    font-weight: 600;
}}

QMenu::item:selected {{
    background: {list_sel_bg};
    color: {list_sel_text};
}}

QMenu::separator {{
    height: 1px;
    background: {pal.border_subtle};
    margin: 5px 8px;
}}
"""


DIFFRACTION_QSS = build_diffraction_qss()
ATLAS_QSS = DIFFRACTION_QSS
DARK_QSS = DIFFRACTION_QSS
