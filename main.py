"""Entry point for Arknights M4A Modern Image & Spine Mod Packer (Diffraction Foil edition)."""

from __future__ import annotations

import sys

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication

from app.config import BUNDLED_ASSETS_DIR, AppSettings
from app.ui.diffraction_foil import activate_font, set_active_ui_palette, set_foil_style
from app.ui.main_window import MainWindow
from app.ui.theme import build_diffraction_qss


def main() -> int:
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("ArknightsModPacker")
    icon_path = BUNDLED_ASSETS_DIR / "app_icon.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    settings = AppSettings.load()
    set_active_ui_palette(settings.ui_theme)
    set_foil_style(
        preset=settings.foil_preset,
        custom_hex=settings.foil_custom_color,
        intensity_pct=settings.foil_intensity,
        show_crop_marks=settings.show_crop_marks,
    )
    font_family = activate_font(
        font_key=settings.font_key,
        custom_font_path=settings.custom_font_path,
        font_size_px=settings.font_size,
        app=app,
    )
    app.setStyleSheet(
        build_diffraction_qss(
            font_family=font_family,
            font_size_px=settings.font_size,
            theme_key=settings.ui_theme,
        )
    )

    win = MainWindow()
    win.show()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
