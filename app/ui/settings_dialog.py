"""Live-preview Diffraction Foil Appearance & Optical Settings Dialog."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Callable, Dict, Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.config import AppSettings
from app.ui.diffraction_foil import (
    FOIL_PRESETS,
    UI_THEMES,
    DiffractionHeaderBanner,
    DiffractionSpectrumBar,
    FoilButton,
    FoilCard,
    FoilLampController,
    FoilStarBadge,
    FoilTitleLabel,
    app_font_size_px,
    user_fonts_dir,
    list_available_fonts,
    make_app_font,
    register_font_file,
)


class _SwatchChip(QWidget):
    """Small horizontal gradient or solid swatch indicator for presets."""

    def __init__(self, colors: tuple[str, ...], parent=None) -> None:
        super().__init__(parent)
        self._colors = colors
        self.setFixedSize(36, 14)

    def set_colors(self, colors: tuple[str, ...]) -> None:
        self._colors = colors
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), 6, 6)
        if len(self._colors) >= 2:
            grad = QLinearGradient(rect.left(), 0, rect.right(), 0)
            n = len(self._colors) - 1
            for i, hx in enumerate(self._colors):
                grad.setColorAt(i / n, QColor(hx))
            painter.fillPath(path, grad)
        else:
            painter.fillPath(path, QColor(self._colors[0] if self._colors else "#888"))
        painter.setPen(QPen(QColor(255, 255, 255, 75), 1.0))
        painter.drawPath(path)


class SettingsDialog(QDialog):
    """Interactive appearance settings dialog with instant live preview & safe cancel rollback."""

    def __init__(
        self,
        settings: AppSettings,
        apply_callback: Callable[[], None],
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("外观与光学设置 · Diffraction Foil")
        self.resize(900, 620)
        self.setMinimumSize(780, 540)

        self._settings = settings
        self._snapshot = copy.deepcopy(settings)
        self._apply_cb = apply_callback
        self._lamp = lamp or FoilLampController(self, fps=settings.animation_fps, ambient_orbit=settings.ambient_orbit)
        self._building = True

        self._theme_btns: Dict[str, FoilButton] = {}
        self._foil_btns: Dict[str, FoilButton] = {}

        self._build_ui()
        self._sync_controls_from_settings()
        self._building = False

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Diffraction Hero Banner
        hero = DiffractionHeaderBanner(self._lamp)
        hero.setMinimumHeight(70)
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(20, 10, 20, 10)
        h_lay.setSpacing(12)
        h_lay.addWidget(FoilStarBadge(self._lamp, size=34))

        tcol = QVBoxLayout()
        tcol.setSpacing(0)
        eyebrow = QLabel("CUSTOMIZE · TYPOGRAPHY · OPTICAL FOIL · PALETTE")
        eyebrow.setObjectName("BrandEyebrow")
        self._dlgTitle = FoilTitleLabel("外观与光学设置", self._lamp, scale=1.5)
        tcol.addWidget(eyebrow)
        tcol.addWidget(self._dlgTitle)
        h_lay.addLayout(tcol)
        h_lay.addStretch(1)

        live_badge = QLabel("所有修改实时生效")
        live_badge.setObjectName("StatusPositiveBadge")
        live_badge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        h_lay.addWidget(live_badge, 0, Qt.AlignVCenter)
        outer.addWidget(hero)
        outer.addWidget(DiffractionSpectrumBar(self._lamp, height=3))

        # 2. Two-column Settings Body
        body = QWidget()
        b_lay = QHBoxLayout(body)
        b_lay.setContentsMargins(14, 14, 14, 12)
        b_lay.setSpacing(12)

        b_lay.addWidget(self._build_typography_card(), 1)
        b_lay.addWidget(self._build_visual_foil_card(), 1)
        outer.addWidget(body, 1)

        # 3. Footer Action Strip
        footer = QFrame()
        footer.setObjectName("FooterBar")
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(16, 10, 16, 10)
        f_lay.setSpacing(10)

        btnReset = QPushButton("恢复默认外观")
        btnReset.clicked.connect(self._on_reset_defaults)
        f_lay.addWidget(btnReset)

        f_lay.addStretch(1)

        btnCancel = QPushButton("取消")
        btnCancel.clicked.connect(self._on_cancel)
        f_lay.addWidget(btnCancel)

        btnSave = FoilButton("保存并应用", variant="light", lamp=self._lamp)
        btnSave.clicked.connect(self._on_save)
        f_lay.addWidget(btnSave)
        outer.addWidget(footer)

    def _build_typography_card(self) -> FoilCard:
        card = FoilCard(self._lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        eyebrow = QLabel("SECTION 01 · TYPOGRAPHY")
        eyebrow.setObjectName("ChapterEyebrow")
        lay.addWidget(eyebrow)

        sec = QLabel("字体种类与字号")
        sec.setObjectName("SectionTitle")
        lay.addWidget(sec)

        # Font selector row
        font_row = QHBoxLayout()
        font_row.setSpacing(8)
        self.fontCombo = QComboBox()
        self.fontCombo.currentIndexChanged.connect(self._on_font_combo_changed)
        font_row.addWidget(self.fontCombo, 1)

        btnImportFont = FoilButton("导入字体…", variant="ring", lamp=self._lamp)
        btnImportFont.setToolTip("导入新的 .ttf / .otf 字体文件并自动加入字体库")
        btnImportFont.clicked.connect(self._on_import_font)
        font_row.addWidget(btnImportFont)
        lay.addLayout(font_row)

        self.fontDescLabel = QLabel("")
        self.fontDescLabel.setObjectName("Muted")
        lay.addWidget(self.fontDescLabel)

        # Font size slider
        sz_hdr = QHBoxLayout()
        sz_hdr.addWidget(QLabel("界面字体大小"))
        sz_hdr.addStretch(1)
        self.fontSizeValLabel = QLabel("14 px")
        self.fontSizeValLabel.setObjectName("Badge")
        sz_hdr.addWidget(self.fontSizeValLabel)
        lay.addLayout(sz_hdr)

        self.fontSizeSlider = QSlider(Qt.Horizontal)
        self.fontSizeSlider.setRange(11, 20)
        self.fontSizeSlider.setTickPosition(QSlider.NoTicks)
        self.fontSizeSlider.valueChanged.connect(self._on_font_size_changed)
        lay.addWidget(self.fontSizeSlider)

        quick_sz = QHBoxLayout()
        quick_sz.setSpacing(6)
        for label, px in (("紧凑 12", 12), ("标准 14", 14), ("舒适 16", 16), ("大字 18", 18)):
            b = QPushButton(label)
            b.setStyleSheet("padding: 4px 10px;")
            b.clicked.connect(lambda _c=False, v=px: self.fontSizeSlider.setValue(v))
            quick_sz.addWidget(b)
        lay.addLayout(quick_sz)

        # Live Typography & Foil Preview Box
        prev_box = QFrame()
        prev_box.setObjectName("SubCard")
        p_lay = QVBoxLayout(prev_box)
        p_lay.setContentsMargins(14, 12, 14, 12)
        p_lay.setSpacing(8)

        p_hdr = QLabel("实时排版与按钮预览")
        p_hdr.setObjectName("Muted")
        p_lay.addWidget(p_hdr)

        self.previewSampleLabel = QLabel("方舟模组工坊 · 精二立绘 2048×2048 (1:2)")
        self.previewSampleLabel.setWordWrap(True)
        p_lay.addWidget(self.previewSampleLabel)

        self.previewSubLabel = QLabel("拖动滑块或切换字体、光效配色，主窗口与此处同步即时预览 →")
        self.previewSubLabel.setObjectName("Muted")
        self.previewSubLabel.setWordWrap(True)
        p_lay.addWidget(self.previewSubLabel)

        demo_row = QHBoxLayout()
        demo_row.setSpacing(8)
        self._demoLightBtn = FoilButton("银箔主按钮", variant="light", lamp=self._lamp)
        self._demoRingBtn = FoilButton("流光环按钮", variant="ring", lamp=self._lamp)
        demo_row.addWidget(self._demoLightBtn)
        demo_row.addWidget(self._demoRingBtn)
        demo_row.addStretch(1)
        p_lay.addLayout(demo_row)

        lay.addWidget(prev_box, 1)
        return card

    def _build_visual_foil_card(self) -> FoilCard:
        card = FoilCard(self._lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        eyebrow = QLabel("SECTION 02 · PALETTE & OPTICAL FOIL")
        eyebrow.setObjectName("ChapterEyebrow")
        lay.addWidget(eyebrow)

        # 1. Overall UI Theme Palette
        sec_theme = QLabel("整体界面配色")
        sec_theme.setObjectName("SectionTitle")
        lay.addWidget(sec_theme)

        theme_grid = QGridLayout()
        theme_grid.setSpacing(7)
        self._themeGroup = QButtonGroup(self)
        self._themeGroup.setExclusive(True)
        for idx, (tkey, pal) in enumerate(UI_THEMES.items()):
            btn = FoilButton(pal.name, variant="slot", lamp=self._lamp)
            btn.setCheckable(True)
            btn.setToolTip(pal.subtitle)
            btn.clicked.connect(lambda _c=False, k=tkey: self._on_theme_selected(k))
            self._themeGroup.addButton(btn)
            self._theme_btns[tkey] = btn
            theme_grid.addWidget(btn, idx // 3, idx % 3)
        lay.addLayout(theme_grid)

        # 2. Foil Glow Color Presets + Custom Picker
        sec_foil = QLabel("光效颜色方案")
        sec_foil.setObjectName("SectionTitle")
        lay.addWidget(sec_foil)

        foil_grid = QGridLayout()
        foil_grid.setSpacing(7)
        self._foilGroup = QButtonGroup(self)
        self._foilGroup.setExclusive(True)
        preset_keys = ["rainbow", "aurora", "gold", "sakura", "emerald", "silver"]
        for idx, fkey in enumerate(preset_keys):
            meta = FOIL_PRESETS[fkey]
            short_lbl = meta.name.split("（")[0]
            btn = FoilButton(short_lbl, variant="slot", lamp=self._lamp)
            btn.setCheckable(True)
            btn.setToolTip(meta.subtitle)
            btn.clicked.connect(lambda _c=False, k=fkey: self._on_foil_preset_selected(k))
            self._foilGroup.addButton(btn)
            self._foil_btns[fkey] = btn
            foil_grid.addWidget(btn, idx // 3, idx % 3)
        lay.addLayout(foil_grid)

        # Custom color picker row
        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        self.btnFoilCustom = FoilButton("自定义光色", variant="slot", lamp=self._lamp)
        self.btnFoilCustom.setCheckable(True)
        self.btnFoilCustom.clicked.connect(lambda: self._on_foil_preset_selected("custom"))
        self._foilGroup.addButton(self.btnFoilCustom)
        self._foil_btns["custom"] = self.btnFoilCustom
        custom_row.addWidget(self.btnFoilCustom)

        self.customColorSwatch = _SwatchChip((self._settings.foil_custom_color,))
        custom_row.addWidget(self.customColorSwatch)

        btnPickColor = QPushButton("选择颜色…")
        btnPickColor.clicked.connect(self._on_pick_custom_foil_color)
        custom_row.addWidget(btnPickColor)
        custom_row.addStretch(1)
        lay.addLayout(custom_row)

        # 3. Foil Intensity Slider
        int_hdr = QHBoxLayout()
        int_hdr.addWidget(QLabel("全息光效强度"))
        int_hdr.addStretch(1)
        self.intensityValLabel = QLabel("100%")
        self.intensityValLabel.setObjectName("Badge")
        int_hdr.addWidget(self.intensityValLabel)
        lay.addLayout(int_hdr)

        self.intensitySlider = QSlider(Qt.Horizontal)
        self.intensitySlider.setRange(0, 150)
        self.intensitySlider.valueChanged.connect(self._on_intensity_changed)
        lay.addWidget(self.intensitySlider)

        # 4. Motion & Print-Sheet Details
        motion_row = QHBoxLayout()
        motion_row.setSpacing(12)
        self.chkAmbientOrbit = QCheckBox("空闲时自动流光巡游")
        self.chkAmbientOrbit.toggled.connect(self._on_motion_option_changed)
        motion_row.addWidget(self.chkAmbientOrbit)

        self.chkCropMarks = QCheckBox("印版裁切角标")
        self.chkCropMarks.toggled.connect(self._on_motion_option_changed)
        motion_row.addWidget(self.chkCropMarks)
        motion_row.addStretch(1)
        lay.addLayout(motion_row)

        fps_row = QHBoxLayout()
        fps_row.setSpacing(8)
        fps_row.addWidget(QLabel("动效帧率"))
        self.fpsCombo = QComboBox()
        self.fpsCombo.addItem("60 FPS（丝滑全息）", 60)
        self.fpsCombo.addItem("30 FPS（均衡省电）", 30)
        self.fpsCombo.addItem("静态模式（关闭动态流光）", 0)
        self.fpsCombo.currentIndexChanged.connect(self._on_motion_option_changed)
        fps_row.addWidget(self.fpsCombo, 1)
        lay.addLayout(fps_row)

        lay.addStretch(1)
        return card

    # ------------------------------------------------------------------
    # State Sync & Live Apply
    # ------------------------------------------------------------------

    def _populate_font_combo(self) -> None:
        self.fontCombo.blockSignals(True)
        self.fontCombo.clear()
        for opt in list_available_fonts():
            self.fontCombo.addItem(f"{opt.display_name}  —  {opt.style_note}", opt.key)
        if self._settings.font_key == "custom" and self._settings.custom_font_path:
            name = Path(self._settings.custom_font_path).stem
            self.fontCombo.addItem(f"{name}  —  外部自定义字体", "custom")
        self.fontCombo.blockSignals(False)

    def _sync_controls_from_settings(self) -> None:
        self._building = True
        self._populate_font_combo()

        # Select active font
        idx = self.fontCombo.findData(self._settings.font_key)
        self.fontCombo.setCurrentIndex(idx if idx >= 0 else 0)
        self._update_font_desc()

        # Font size
        self.fontSizeSlider.setValue(max(11, min(20, int(self._settings.font_size))))
        self.fontSizeValLabel.setText(f"{self._settings.font_size} px")

        # UI Theme
        for k, b in self._theme_btns.items():
            b.blockSignals(True)
            b.setChecked(k == self._settings.ui_theme)
            b.blockSignals(False)

        # Foil preset
        for k, b in self._foil_btns.items():
            b.blockSignals(True)
            b.setChecked(k == self._settings.foil_preset)
            b.blockSignals(False)
        self.customColorSwatch.set_colors((self._settings.foil_custom_color,))

        # Intensity
        self.intensitySlider.setValue(max(0, min(150, int(self._settings.foil_intensity))))
        self.intensityValLabel.setText(f"{self._settings.foil_intensity}%")

        # Motion options
        self.chkAmbientOrbit.setChecked(bool(self._settings.ambient_orbit))
        self.chkCropMarks.setChecked(bool(self._settings.show_crop_marks))
        fps_idx = self.fpsCombo.findData(int(self._settings.animation_fps))
        self.fpsCombo.setCurrentIndex(fps_idx if fps_idx >= 0 else 0)

        self._refresh_preview_sample()
        self._building = False

    def _update_font_desc(self) -> None:
        key = self._settings.font_key
        if key == "custom" and self._settings.custom_font_path:
            self.fontDescLabel.setText(f"当前字体文件：{self._settings.custom_font_path}")
            return
        for opt in list_available_fonts():
            if opt.key == key:
                self.fontDescLabel.setText(f"风格说明：{opt.style_note}（数字与符号自动无缝回退，无缺字方块）")
                return
        self.fontDescLabel.setText("")

    def _refresh_preview_sample(self) -> None:
        self.previewSampleLabel.setFont(make_app_font(bold=True, scale=1.18))
        self.previewSubLabel.setFont(make_app_font(scale=0.92))
        self._dlgTitle.refresh_metrics()
        self._demoLightBtn.updateGeometry()
        self._demoRingBtn.updateGeometry()

    def _trigger_live_apply(self) -> None:
        if self._building:
            return
        self._apply_cb()
        self._refresh_preview_sample()
        self.update()

    # ------------------------------------------------------------------
    # Event Handlers
    # ------------------------------------------------------------------

    def _on_font_combo_changed(self, idx: int) -> None:
        if self._building or idx < 0:
            return
        key = self.fontCombo.itemData(idx)
        if key:
            self._settings.font_key = str(key)
            self._update_font_desc()
            self._trigger_live_apply()

    def _on_import_font(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入外部字体文件 (.ttf / .otf)",
            "",
            "字体文件 (*.ttf *.otf);;所有文件 (*.*)",
        )
        if not path:
            return
        src = Path(path)
        dst_dir = user_fonts_dir()
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        try:
            if src.resolve() != dst.resolve():
                shutil.copy2(src, dst)
            fam = register_font_file(dst)
            if not fam:
                QMessageBox.warning(self, "字体无法加载", f"Qt 无法解析该字体文件：\n{src.name}")
                return
        except Exception as exc:
            QMessageBox.critical(self, "导入字体失败", str(exc))
            return

        self._settings.font_key = dst.stem
        self._settings.custom_font_path = ""
        self._populate_font_combo()
        idx = self.fontCombo.findData(dst.stem)
        if idx >= 0:
            self.fontCombo.setCurrentIndex(idx)
        self._update_font_desc()
        self._trigger_live_apply()

    def _on_font_size_changed(self, val: int) -> None:
        self.fontSizeValLabel.setText(f"{val} px")
        if self._building:
            return
        self._settings.font_size = int(val)
        self._trigger_live_apply()

    def _on_theme_selected(self, theme_key: str) -> None:
        if self._building:
            return
        self._settings.ui_theme = theme_key
        self._trigger_live_apply()

    def _on_foil_preset_selected(self, preset_key: str) -> None:
        if self._building:
            return
        self._settings.foil_preset = preset_key
        self._trigger_live_apply()

    def _on_pick_custom_foil_color(self) -> None:
        initial = QColor(self._settings.foil_custom_color)
        chosen = QColorDialog.getColor(initial, self, "选择自定义衍射主光色")
        if not chosen.isValid():
            return
        self._settings.foil_custom_color = chosen.name()
        self._settings.foil_preset = "custom"
        self.customColorSwatch.set_colors((chosen.name(),))
        self.btnFoilCustom.setChecked(True)
        self._trigger_live_apply()

    def _on_intensity_changed(self, val: int) -> None:
        self.intensityValLabel.setText(f"{val}%")
        if self._building:
            return
        self._settings.foil_intensity = int(val)
        self._trigger_live_apply()

    def _on_motion_option_changed(self) -> None:
        if self._building:
            return
        self._settings.ambient_orbit = self.chkAmbientOrbit.isChecked()
        self._settings.show_crop_marks = self.chkCropMarks.isChecked()
        fps_val = self.fpsCombo.currentData()
        self._settings.animation_fps = int(fps_val) if fps_val is not None else 60
        self._trigger_live_apply()

    def _on_reset_defaults(self) -> None:
        defaults = AppSettings()
        for attr in (
            "font_key",
            "custom_font_path",
            "font_size",
            "foil_preset",
            "foil_custom_color",
            "foil_intensity",
            "ui_theme",
            "ambient_orbit",
            "animation_fps",
            "show_crop_marks",
        ):
            setattr(self._settings, attr, getattr(defaults, attr))
        self._sync_controls_from_settings()
        self._apply_cb()
        self._refresh_preview_sample()

    def _on_cancel(self) -> None:
        # Roll back all appearance fields cleanly
        for attr in (
            "font_key",
            "custom_font_path",
            "font_size",
            "foil_preset",
            "foil_custom_color",
            "foil_intensity",
            "ui_theme",
            "ambient_orbit",
            "animation_fps",
            "show_crop_marks",
        ):
            setattr(self._settings, attr, getattr(self._snapshot, attr))
        self._apply_cb()
        self.reject()

    def _on_save(self) -> None:
        self._settings.save()
        self.accept()

    def reject(self) -> None:
        # Handle Escape / window close button safely
        if self.result() != QDialog.Accepted:
            for attr in (
                "font_key",
                "custom_font_path",
                "font_size",
                "foil_preset",
                "foil_custom_color",
                "foil_intensity",
                "ui_theme",
                "ambient_orbit",
                "animation_fps",
                "show_crop_marks",
            ):
                setattr(self._settings, attr, getattr(self._snapshot, attr))
            self._apply_cb()
        super().reject()
