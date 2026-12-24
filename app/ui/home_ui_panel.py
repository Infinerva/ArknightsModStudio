"""Home UI Studio panel (PLATE 05): Home Backgrounds, Home Theme Buttons, and NameCard Skins."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.config import AppSettings
from app.exporter import sanitize_filename
from app.home_ui_ops import (
    HomeUiCategory,
    HomeUiItemMeta,
    HomeUiSpriteSlot,
    default_slots_for_item,
    inspect_home_ui_item_slots,
    list_home_ui_items,
    split_wide_image_to_home_bg_pair,
)
from app.image_ops import load_rgba_image
from app.ui.crop_canvas import ImageDropPreview
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController


class _InspectHomeItemWorker(QThread):
    finishedSignal = pyqtSignal(str, object, str)

    def __init__(self, item: HomeUiItemMeta) -> None:
        super().__init__()
        self._item = item

    def run(self) -> None:
        try:
            slots = inspect_home_ui_item_slots(self._item)
            self.finishedSignal.emit(self._item.item_id, slots, "")
        except Exception as exc:
            self.finishedSignal.emit(self._item.item_id, [], str(exc))


class HomeUiPanelWidget(QWidget):
    """Full-page Home UI Studio for Home Backgrounds, Home Theme Buttons, and NameCard Skins."""

    contentChanged = pyqtSignal()

    def __init__(
        self,
        settings: AppSettings,
        *,
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.lamp = lamp

        self._category: HomeUiCategory = "background"
        self._all_items: List[HomeUiItemMeta] = []
        self._current_item: Optional[HomeUiItemMeta] = None
        self._current_slots: List[HomeUiSpriteSlot] = []
        # Persistent replacements across category/item switches: m4a_filename -> (Image, label)
        self._replacements: Dict[str, Image.Image] = {}
        self._replacement_labels: Dict[str, str] = {}
        self._worker: Optional[_InspectHomeItemWorker] = None

        self._loaded_once: bool = False
        self._build_ui()

    def ensure_loaded(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self._reload_category_items()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        # Top header bar inside Home UI Studio
        top_card = FoilCard(self.lamp, show_crop_marks=True)
        t_lay = QHBoxLayout(top_card)
        t_lay.setContentsMargins(14, 10, 14, 10)
        t_lay.setSpacing(10)

        eyebrow = QLabel("PLATE 05 · HOME & NAMECARD STUDIO")
        eyebrow.setObjectName("ChapterEyebrow")
        t_lay.addWidget(eyebrow)

        self.btnCatBg = FoilButton("主界面背景", variant="mode", lamp=self.lamp)
        self.btnCatBg.setCheckable(True)
        self.btnCatBg.setChecked(True)
        self.btnCatBg.clicked.connect(lambda: self._switch_category("background"))

        self.btnCatTheme = FoilButton("主题大按钮", variant="mode", lamp=self.lamp)
        self.btnCatTheme.setCheckable(True)
        self.btnCatTheme.clicked.connect(lambda: self._switch_category("theme"))

        self.btnCatNamecard = FoilButton("个人名片", variant="mode", lamp=self.lamp)
        self.btnCatNamecard.setCheckable(True)
        self.btnCatNamecard.clicked.connect(lambda: self._switch_category("namecard"))

        t_lay.addWidget(self.btnCatBg)
        t_lay.addWidget(self.btnCatTheme)
        t_lay.addWidget(self.btnCatNamecard)

        t_lay.addStretch(1)

        self.replaceCountBadge = QLabel("已替换 0 张")
        self.replaceCountBadge.setObjectName("Badge")
        t_lay.addWidget(self.replaceCountBadge)

        outer.addWidget(top_card)

        # 3-Column Splitter: [Items List] | [Slots List & Controls] | [Large Live Preview]
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Col 1: Background / Theme / NameCard Catalog
        col1 = FoilCard(self.lamp, show_crop_marks=True)
        col1.setMinimumWidth(250)
        col1.setMaximumWidth(350)
        c1 = QVBoxLayout(col1)
        c1.setContentsMargins(12, 12, 12, 12)
        c1.setSpacing(8)

        self.col1Title = QLabel("主界面背景列表")
        self.col1Title.setObjectName("SectionTitle")
        c1.addWidget(self.col1Title)

        self.itemSearch = QLineEdit()
        self.itemSearch.setPlaceholderText("搜索名称或 ID（如 庆典 / arcade / rhodes）…")
        self.itemSearch.setClearButtonEnabled(True)
        self.itemSearch.textChanged.connect(self._filter_items)
        c1.addWidget(self.itemSearch)

        self.itemList = QListWidget()
        self.itemList.currentItemChanged.connect(self._on_item_selected)
        c1.addWidget(self.itemList, 1)

        self.itemDescLabel = QLabel("点击任意项目即可按需读取原图（零硬盘占用）。")
        self.itemDescLabel.setObjectName("Muted")
        self.itemDescLabel.setWordWrap(True)
        c1.addWidget(self.itemDescLabel)

        splitter.addWidget(col1)

        # Col 2: Sprites / Slots inside selected item
        col2 = FoilCard(self.lamp, show_crop_marks=True)
        col2.setMinimumWidth(310)
        c2 = QVBoxLayout(col2)
        c2.setContentsMargins(12, 12, 12, 12)
        c2.setSpacing(8)

        head2 = QHBoxLayout()
        self.slotSectionTitle = QLabel("可替换贴图槽位")
        self.slotSectionTitle.setObjectName("SectionTitle")
        head2.addWidget(self.slotSectionTitle)
        head2.addStretch(1)
        self.slotStatusLabel = QLabel("就绪")
        self.slotStatusLabel.setObjectName("Muted")
        head2.addWidget(self.slotStatusLabel)
        c2.addLayout(head2)

        # Special 1-click wide-image auto-split bar (only visible in Home Background mode!)
        self.wideSplitBox = QFrame()
        self.wideSplitBox.setObjectName("SubCard")
        ws_lay = QVBoxLayout(self.wideSplitBox)
        ws_lay.setContentsMargins(10, 8, 10, 8)
        ws_lay.setSpacing(6)
        ws_hint = QLabel("提示：主界面背景由左半图 (910×1024) + 右半图 (910×1024) 拼成；可直接选一张 16:9 壁纸一键自动切分。")
        ws_hint.setObjectName("Muted")
        ws_hint.setWordWrap(True)
        ws_lay.addWidget(ws_hint)
        self.btnWideSplit = FoilButton("一键导入宽屏壁纸并切分左右图", variant="light", lamp=self.lamp)
        self.btnWideSplit.clicked.connect(self.trigger_wide_image_split)
        ws_lay.addWidget(self.btnWideSplit)
        c2.addWidget(self.wideSplitBox)

        self.slotList = QListWidget()
        self.slotList.currentRowChanged.connect(self._on_slot_selected)
        c2.addWidget(self.slotList, 1)

        slot_btn_row1 = QHBoxLayout()
        slot_btn_row1.setSpacing(6)
        self.btnReplaceSlot = FoilButton("选择替换图…", variant="light", lamp=self.lamp)
        self.btnReplaceSlot.clicked.connect(self.trigger_replace_current_slot)
        self.btnExtractSlot = FoilButton("导出此原图 PNG", variant="ring", lamp=self.lamp)
        self.btnExtractSlot.clicked.connect(self.trigger_extract_current_slot)
        slot_btn_row1.addWidget(self.btnReplaceSlot, 1)
        slot_btn_row1.addWidget(self.btnExtractSlot, 1)
        c2.addLayout(slot_btn_row1)

        slot_btn_row2 = QHBoxLayout()
        slot_btn_row2.setSpacing(6)
        self.btnExtractAllSlots = FoilButton("导出本项目全部原图", variant="ring", lamp=self.lamp)
        self.btnExtractAllSlots.clicked.connect(self.trigger_extract_all_slots)
        self.btnRevertSlot = FoilButton("恢复此槽位", variant="ring", lamp=self.lamp)
        self.btnRevertSlot.clicked.connect(self._on_revert_current_slot)
        slot_btn_row2.addWidget(self.btnExtractAllSlots, 1)
        slot_btn_row2.addWidget(self.btnRevertSlot)
        c2.addLayout(slot_btn_row2)

        splitter.addWidget(col2)

        # Col 3: Large Live Preview & M4A Filename Info
        col3 = FoilCard(self.lamp, show_crop_marks=True)
        c3 = QVBoxLayout(col3)
        c3.setContentsMargins(12, 12, 12, 12)
        c3.setSpacing(8)

        head3 = QHBoxLayout()
        p_title = QLabel("实时预览（支持直接拖入 PNG 替换当前槽位）")
        p_title.setObjectName("SectionTitle")
        head3.addWidget(p_title)
        head3.addStretch(1)
        self.targetFileBadge = QLabel("未选择槽位")
        self.targetFileBadge.setObjectName("Badge")
        head3.addWidget(self.targetFileBadge)
        c3.addLayout(head3)

        self.previewCanvas = ImageDropPreview(
            placeholder="请选择左侧槽位查看原图\n或直接将 PNG/JPG 拖入此处替换"
        )
        self.previewCanvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.previewCanvas.fileDropped.connect(self._on_preview_file_dropped)
        c3.addWidget(self.previewCanvas, 1)

        self.previewMetaLabel = QLabel(
            "纯 PNG 覆盖模式：生成标准 M4A 现代模组，不改动任何游戏本体文件，进游戏按 F10 即可热刷新。"
        )
        self.previewMetaLabel.setObjectName("Muted")
        self.previewMetaLabel.setWordWrap(True)
        c3.addWidget(self.previewMetaLabel)

        splitter.addWidget(col3)
        splitter.setSizes([280, 360, 660])
        outer.addWidget(splitter, 1)

    # ------------------------------------------------------------------
    # Public API (for MainWindow top actions & bottom export bar)
    # ------------------------------------------------------------------

    def has_replacements(self) -> bool:
        return bool(self._replacements)

    def get_replacements_copy(self) -> Dict[str, Image.Image]:
        return {k: v.copy() for k, v in self._replacements.items()}

    def suggested_mod_name(self) -> str:
        if self._current_item is not None:
            cat_cn = {
                "background": "主界面背景",
                "theme": "主题UI",
                "namecard": "名片",
            }.get(self._current_item.category, "主界面")
            return f"{self._current_item.name}_{cat_cn}"
        return "主界面UI替换"

    def refresh_from_game_root(self) -> None:
        self._reload_category_items()

    def trigger_clear_all(self) -> None:
        if not self._replacements:
            return
        self._replacements.clear()
        self._replacement_labels.clear()
        for sl in self._current_slots:
            sl.replacement_image = None
            sl.replacement_source = ""
        self._refresh_slot_list_ui()
        self._update_badges()
        self.contentChanged.emit()

    def trigger_open_extract_dir(self) -> None:
        out_dir = Path(self.settings.asset_extract_dir) / "home_ui"
        out_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(out_dir))

    def trigger_wide_image_split(self) -> None:
        if self._category != "background" or self._current_item is None:
            QMessageBox.information(self, "提示", "请先切换到「主界面背景」并选择一个背景项目。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择宽屏壁纸（自动居中裁切并拆分为左/右两张 910×1024）",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not path:
            return
        try:
            src = load_rgba_image(path)
            left_img, right_img = split_wide_image_to_home_bg_pair(src, half_width=910, height=1024)
        except Exception as exc:
            QMessageBox.warning(self, "读取图片失败", str(exc))
            return

        iid = self._current_item.item_id.lower()
        left_fn = f"{iid}_left.png"
        right_fn = f"{iid}_right.png"
        self._replacements[left_fn] = left_img
        self._replacements[right_fn] = right_img
        self._replacement_labels[left_fn] = f"{self._current_item.name} · 左半图"
        self._replacement_labels[right_fn] = f"{self._current_item.name} · 右半图"

        for sl in self._current_slots:
            if sl.m4a_filename.lower() == left_fn:
                sl.replacement_image = left_img
                sl.replacement_source = f"自动切分自 {Path(path).name}"
            elif sl.m4a_filename.lower() == right_fn:
                sl.replacement_image = right_img
                sl.replacement_source = f"自动切分自 {Path(path).name}"

        self._refresh_slot_list_ui()
        self._update_badges()
        self.contentChanged.emit()
        QMessageBox.information(
            self,
            "自动切分完成",
            f"已将「{Path(path).name}」自动裁切并写入：\n• {left_fn} (910×1024)\n• {right_fn} (910×1024)\n\n现在可直接点击底部「一键打包导出 Mod」！",
        )

    def trigger_replace_current_slot(self) -> None:
        slot = self._selected_slot()
        if slot is None:
            QMessageBox.information(self, "提示", "请先在中间列表选择一个贴图槽位。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"选择替换图片 → {slot.m4a_filename}",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self._apply_replacement_to_slot(slot, path)

    def trigger_extract_current_slot(self) -> None:
        slot = self._selected_slot()
        if slot is None or slot.original_image is None:
            QMessageBox.information(self, "暂无原图", "当前槽位尚未读取到游戏原图（请检查游戏目录设置或确认本机已下载该资源）。")
            return
        out_dir = Path(self.settings.asset_extract_dir) / "home_ui" / sanitize_filename(
            self._current_item.item_id if self._current_item else "home"
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / slot.m4a_filename
        slot.original_image.convert("RGBA").save(dest, format="PNG")
        QMessageBox.information(self, "导出成功", f"已导出原版贴图：\n{dest}")

    def trigger_extract_all_slots(self) -> None:
        if self._current_item is None:
            return
        valid = [sl for sl in self._current_slots if sl.original_image is not None]
        if not valid:
            QMessageBox.information(self, "暂无原图", "当前项目未读取到任何原图资源。")
            return
        out_dir = Path(self.settings.asset_extract_dir) / "home_ui" / sanitize_filename(
            self._current_item.item_id
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        for sl in valid:
            sl.original_image.convert("RGBA").save(out_dir / sl.m4a_filename, format="PNG")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("批量导出完成")
        box.setText(f"已导出「{self._current_item.name}」共 {len(valid)} 张原版贴图：\n{out_dir}")
        open_btn = box.addButton("打开目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            os.startfile(str(out_dir))

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(1500)

    # ------------------------------------------------------------------
    # Internal Interactions
    # ------------------------------------------------------------------

    def _switch_category(self, cat: HomeUiCategory) -> None:
        self._category = cat
        self.btnCatBg.setChecked(cat == "background")
        self.btnCatTheme.setChecked(cat == "theme")
        self.btnCatNamecard.setChecked(cat == "namecard")
        titles = {
            "background": "主界面背景列表",
            "theme": "主界面主题大按钮列表",
            "namecard": "个人名片皮肤列表",
        }
        self.col1Title.setText(titles[cat])
        self.wideSplitBox.setVisible(cat == "background")
        self._reload_category_items()

    def _reload_category_items(self) -> None:
        self._all_items = list_home_ui_items(self.settings.game_root, self._category)
        self._filter_items()

    def _filter_items(self) -> None:
        q = self.itemSearch.text().strip().lower()
        prev_id = self._current_item.item_id if self._current_item else ""
        self.itemList.blockSignals(True)
        self.itemList.clear()
        sel_row = -1
        for it in self._all_items:
            hay = f"{it.name} {it.item_id} {it.desc}".lower()
            if q and q not in hay:
                continue
            li = QListWidgetItem(it.display_title)
            li.setData(Qt.UserRole, it)
            self.itemList.addItem(li)
            if it.item_id == prev_id:
                sel_row = self.itemList.count() - 1
        self.itemList.blockSignals(False)
        if sel_row >= 0:
            self.itemList.setCurrentRow(sel_row)
        elif self.itemList.count() > 0:
            self.itemList.setCurrentRow(0)
        else:
            self._current_item = None
            self._current_slots = []
            self._refresh_slot_list_ui()

    def _on_item_selected(self, current: Optional[QListWidgetItem], _prev) -> None:
        if current is None:
            return
        item: HomeUiItemMeta = current.data(Qt.UserRole)
        self._current_item = item
        self.itemDescLabel.setText(item.desc or f"资源 ID：{item.item_id}")
        self.contentChanged.emit()

        # Immediately show default placeholder slots while background thread reads AB
        self._current_slots = default_slots_for_item(item)
        self._sync_replacements_into_slots()
        self._refresh_slot_list_ui()

        if item.ab_path is None or not item.ab_path.is_file():
            self.slotStatusLabel.setText("未找到本地 AB（仍可直接拖图制作 Mod）")
            return

        self.slotStatusLabel.setText("读取 AB 原图中…")
        if self._worker is not None and self._worker.isRunning():
            try:
                self._worker.finishedSignal.disconnect()
            except Exception:
                pass
        self._worker = _InspectHomeItemWorker(item)
        self._worker.finishedSignal.connect(self._on_inspect_finished)
        self._worker.start()

    def _on_inspect_finished(self, item_id: str, slots: list, err: str) -> None:
        if self._current_item is None or self._current_item.item_id != item_id:
            return
        if err:
            self.slotStatusLabel.setText(f"读取失败：{err}")
            return
        self._current_slots = list(slots)
        self._sync_replacements_into_slots()
        self.slotStatusLabel.setText(f"共 {len(self._current_slots)} 个贴图槽位（内存预览）")
        self._refresh_slot_list_ui()

    def _sync_replacements_into_slots(self) -> None:
        low_map = {k.lower(): v for k, v in self._replacements.items()}
        for sl in self._current_slots:
            rep = low_map.get(sl.m4a_filename.lower())
            if rep is not None:
                sl.replacement_image = rep

    def _refresh_slot_list_ui(self) -> None:
        prev_row = self.slotList.currentRow()
        self.slotList.blockSignals(True)
        self.slotList.clear()
        for sl in self._current_slots:
            prefix = "● [已替换] " if sl.is_replaced else ("○ " if sl.original_image is not None else "◌ ")
            self.slotList.addItem(f"{prefix}{sl.label}")
        self.slotList.blockSignals(False)
        if 0 <= prev_row < self.slotList.count():
            self.slotList.setCurrentRow(prev_row)
            self._on_slot_selected(prev_row)
        elif self.slotList.count() > 0:
            self.slotList.setCurrentRow(0)
            self._on_slot_selected(0)
        else:
            self._on_slot_selected(-1)

    def _selected_slot(self) -> Optional[HomeUiSpriteSlot]:
        row = self.slotList.currentRow()
        if 0 <= row < len(self._current_slots):
            return self._current_slots[row]
        return None

    def _on_slot_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._current_slots):
            self.targetFileBadge.setText("未选择槽位")
            self.previewCanvas.set_pil_image(None)
            return
        sl = self._current_slots[row]
        self.targetFileBadge.setText(sl.m4a_filename)
        img = sl.active_image
        self.previewCanvas.set_pil_image(img)
        if sl.is_replaced:
            sz = f"{img.width}×{img.height}" if img else ""
            src_note = f"（来源：{sl.replacement_source}）" if sl.replacement_source else ""
            self.previewMetaLabel.setText(
                f"当前显示：自定义替换图 {sz} {src_note}  →  导出文件名：{sl.m4a_filename}"
            )
        elif img is not None:
            self.previewMetaLabel.setText(
                f"当前显示：游戏原版贴图 ({img.width}×{img.height})  →  拖入图片即可覆盖 {sl.m4a_filename}"
            )
        else:
            self.previewMetaLabel.setText(
                f"尚未读取到原图，但可直接拖入 PNG 替换目标文件：{sl.m4a_filename}"
            )

    def _on_preview_file_dropped(self, path: str) -> None:
        slot = self._selected_slot()
        if slot is None:
            return
        self._apply_replacement_to_slot(slot, path)

    def _apply_replacement_to_slot(self, slot: HomeUiSpriteSlot, path: str) -> None:
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.warning(self, "无法读取图片", str(exc))
            return
        slot.replacement_image = img
        slot.replacement_source = Path(path).name
        self._replacements[slot.m4a_filename] = img
        self._replacement_labels[slot.m4a_filename] = slot.label
        self._refresh_slot_list_ui()
        self._update_badges()
        self.contentChanged.emit()

    def _on_revert_current_slot(self) -> None:
        slot = self._selected_slot()
        if slot is None:
            return
        slot.replacement_image = None
        slot.replacement_source = ""
        for k in list(self._replacements.keys()):
            if k.lower() == slot.m4a_filename.lower():
                self._replacements.pop(k, None)
                self._replacement_labels.pop(k, None)
        self._refresh_slot_list_ui()
        self._update_badges()
        self.contentChanged.emit()

    def _update_badges(self) -> None:
        n = len(self._replacements)
        self.replaceCountBadge.setText(f"已替换 {n} 张")
