"""Zero-Footprint Categorized Asset Unpack Hub UI (PLATE 07).

Browse all extractable Arknights game assets with Chinese descriptions,
preview transparent images and play BGM/SFX audio directly in memory (0 disk cache),
and export selected PNG/WAV assets on demand.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from PIL import Image
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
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

from app.asset_hub import (
    ASSET_CATEGORIES,
    AssetBundleEntry,
    AssetCategoryDef,
    InspectedAssetItem,
    decode_ab_audio_wav,
    decode_ab_image,
    export_ab_items_to_dir,
    inspect_ab_entries,
    scan_category_bundles,
)
from app.config import AppSettings
from app.exporter import sanitize_filename
from app.ui.crop_canvas import ImageDropPreview
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController

try:
    import winsound
except Exception:
    winsound = None


class _ScanCategoryWorker(QThread):
    finishedSignal = pyqtSignal(str, object)

    def __init__(self, game_root: str, category_key: str) -> None:
        super().__init__()
        self._game_root = game_root
        self._category_key = category_key

    def run(self) -> None:
        entries = scan_category_bundles(self._game_root, self._category_key)
        self.finishedSignal.emit(self._category_key, entries)


class _InspectAbWorker(QThread):
    finishedSignal = pyqtSignal(str, object, str)

    def __init__(self, ab_path: Path) -> None:
        super().__init__()
        self._ab_path = ab_path

    def run(self) -> None:
        try:
            items = inspect_ab_entries(self._ab_path)
            self.finishedSignal.emit(str(self._ab_path), items, "")
        except Exception as exc:
            self.finishedSignal.emit(str(self._ab_path), [], str(exc))


class _DecodePreviewWorker(QThread):
    # Use `object` for Unity 64-bit path_id so PyQt5 never overflows C 32-bit int!
    imageReady = pyqtSignal(object, object, str)
    audioReady = pyqtSignal(object, str, bytes, str)

    def __init__(self, ab_path: Path, item: InspectedAssetItem) -> None:
        super().__init__()
        self._ab_path = ab_path
        self._item = item

    def run(self) -> None:
        try:
            if self._item.media_kind == "image":
                img = decode_ab_image(self._ab_path, self._item)
                self.imageReady.emit(self._item.path_id, img, "")
            elif self._item.media_kind == "audio":
                name, wav_bytes = decode_ab_audio_wav(self._ab_path, self._item)
                self.audioReady.emit(self._item.path_id, name, wav_bytes, "")
        except Exception as exc:
            if self._item.media_kind == "image":
                self.imageReady.emit(self._item.path_id, None, str(exc))
            else:
                self.audioReady.emit(self._item.path_id, "", b"", str(exc))


class AssetHubPanelWidget(QWidget):
    """Unified Zero-Footprint Asset Library & On-Demand Unpack Hub."""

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

        self._current_category: AssetCategoryDef = ASSET_CATEGORIES[0]
        self._all_bundles: List[AssetBundleEntry] = []
        self._filtered_bundles: List[AssetBundleEntry] = []
        self._current_ab_path: Optional[Path] = None
        self._inspected_items: List[InspectedAssetItem] = []
        self._last_wav_bytes: Optional[bytes] = None
        self._last_wav_name: str = ""

        self._scan_worker: Optional[_ScanCategoryWorker] = None
        self._inspect_worker: Optional[_InspectAbWorker] = None
        self._preview_worker: Optional[_DecodePreviewWorker] = None

        self._loaded_once: bool = False
        self._build_ui()

    def ensure_loaded(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.categoryList.setCurrentRow(0)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        # Header card
        head_card = FoilCard(self.lamp, show_crop_marks=True)
        h_lay = QHBoxLayout(head_card)
        h_lay.setContentsMargins(14, 10, 14, 10)
        h_lay.setSpacing(10)

        eyebrow = QLabel("PLATE 07 · ASSET UNPACK HUB")
        eyebrow.setObjectName("ChapterEyebrow")
        h_lay.addWidget(eyebrow)

        sub = QLabel("全游戏可提取素材库（零本地缓存占用 · 点击即内存预览 · 仅导出时写盘）")
        sub.setObjectName("Muted")
        h_lay.addWidget(sub)
        h_lay.addStretch(1)

        self.hubStatusBadge = QLabel("就绪 · 0 MB 缓存")
        self.hubStatusBadge.setObjectName("Badge")
        h_lay.addWidget(self.hubStatusBadge)
        outer.addWidget(head_card)

        # 3-Column Splitter: [Categories & Info] | [AB Bundles List] | [Inside AB & Preview]
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Col 1: Categories + Clear Explanation Card
        col1 = FoilCard(self.lamp, show_crop_marks=True)
        col1.setMinimumWidth(260)
        col1.setMaximumWidth(360)
        c1 = QVBoxLayout(col1)
        c1.setContentsMargins(12, 12, 12, 12)
        c1.setSpacing(8)

        t1 = QLabel("素材分类目录")
        t1.setObjectName("SectionTitle")
        c1.addWidget(t1)

        self.categoryList = QListWidget()
        for cat in ASSET_CATEGORIES:
            li = QListWidgetItem(f"[{cat.badge}]  {cat.title}")
            li.setData(Qt.UserRole, cat)
            self.categoryList.addItem(li)
        self.categoryList.currentItemChanged.connect(self._on_category_selected)
        c1.addWidget(self.categoryList, 1)

        # Explanation card: What is this / Where in game / Studio hint
        info_card = QFrame()
        info_card.setObjectName("SubCard")
        ic = QVBoxLayout(info_card)
        ic.setContentsMargins(10, 8, 10, 8)
        ic.setSpacing(5)
        self.catInfoTitle = QLabel("")
        self.catInfoTitle.setObjectName("SectionTitle")
        self.catInfoTitle.setWordWrap(True)
        ic.addWidget(self.catInfoTitle)

        self.catInfoDesc = QLabel("")
        self.catInfoDesc.setWordWrap(True)
        ic.addWidget(self.catInfoDesc)

        self.catInfoWhere = QLabel("")
        self.catInfoWhere.setObjectName("Muted")
        self.catInfoWhere.setWordWrap(True)
        ic.addWidget(self.catInfoWhere)

        self.catInfoHint = QLabel("")
        self.catInfoHint.setObjectName("Muted")
        self.catInfoHint.setWordWrap(True)
        ic.addWidget(self.catInfoHint)
        c1.addWidget(info_card)

        splitter.addWidget(col1)

        # Col 2: Searchable .ab Bundles in Selected Category
        col2 = FoilCard(self.lamp, show_crop_marks=True)
        col2.setMinimumWidth(290)
        c2 = QVBoxLayout(col2)
        c2.setContentsMargins(12, 12, 12, 12)
        c2.setSpacing(8)

        h2 = QHBoxLayout()
        self.bundleListTitle = QLabel("资源包 (.ab) 索引")
        self.bundleListTitle.setObjectName("SectionTitle")
        h2.addWidget(self.bundleListTitle)
        h2.addStretch(1)
        self.bundleCountLabel = QLabel("0 个包")
        self.bundleCountLabel.setObjectName("Muted")
        h2.addWidget(self.bundleCountLabel)
        c2.addLayout(h2)

        self.bundleSearch = QLineEdit()
        self.bundleSearch.setPlaceholderText("筛选文件名（如 bg_ / m_bat / skchr / enemy）…")
        self.bundleSearch.setClearButtonEnabled(True)
        self.bundleSearch.textChanged.connect(self._filter_bundles)
        c2.addWidget(self.bundleSearch)

        self.bundleList = QListWidget()
        self.bundleList.currentRowChanged.connect(self._on_bundle_selected)
        c2.addWidget(self.bundleList, 1)

        splitter.addWidget(col2)

        # Col 3: Assets inside selected .ab + Live Image/Audio Preview + Export
        col3 = FoilCard(self.lamp, show_crop_marks=True)
        c3 = QVBoxLayout(col3)
        c3.setContentsMargins(12, 12, 12, 12)
        c3.setSpacing(8)

        h3 = QHBoxLayout()
        self.assetListTitle = QLabel("包内可导出素材")
        self.assetListTitle.setObjectName("SectionTitle")
        h3.addWidget(self.assetListTitle)
        h3.addStretch(1)
        self.assetCountLabel = QLabel("点击左侧 .ab 实时解析")
        self.assetCountLabel.setObjectName("Muted")
        h3.addWidget(self.assetCountLabel)
        c3.addLayout(h3)

        right_split = QSplitter(Qt.Vertical)
        right_split.setChildrenCollapsible(False)

        self.assetList = QListWidget()
        self.assetList.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.assetList.currentRowChanged.connect(self._on_asset_selected)
        right_split.addWidget(self.assetList)

        preview_wrap = QWidget()
        pw = QVBoxLayout(preview_wrap)
        pw.setContentsMargins(0, 6, 0, 0)
        pw.setSpacing(6)

        self.imagePreview = ImageDropPreview(placeholder="点击上方图像或音频素材\n立即内存预览（不占本地空间）")
        self.imagePreview.setAcceptDrops(False)
        self.imagePreview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        pw.addWidget(self.imagePreview, 1)

        # Audio preview bar (shown when AudioClip is selected)
        self.audioBar = QFrame()
        self.audioBar.setObjectName("SubCard")
        ab_lay = QHBoxLayout(self.audioBar)
        ab_lay.setContentsMargins(10, 8, 10, 8)
        ab_lay.setSpacing(8)
        self.audioInfoLabel = QLabel("未选择音频")
        ab_lay.addWidget(self.audioInfoLabel, 1)
        self.btnPlayAudio = FoilButton("试听音频", variant="light", lamp=self.lamp)
        self.btnPlayAudio.clicked.connect(self._on_play_audio)
        self.btnStopAudio = FoilButton("停止播放", variant="ring", lamp=self.lamp)
        self.btnStopAudio.clicked.connect(self._stop_audio)
        ab_lay.addWidget(self.btnPlayAudio)
        ab_lay.addWidget(self.btnStopAudio)
        self.audioBar.setVisible(False)
        pw.addWidget(self.audioBar)

        exp_row = QHBoxLayout()
        exp_row.setSpacing(8)
        self.btnExportSelected = FoilButton("导出选中素材", variant="light", lamp=self.lamp)
        self.btnExportSelected.clicked.connect(self._on_export_selected)
        self.btnExportAllInAb = FoilButton("导出本包全部", variant="ring", lamp=self.lamp)
        self.btnExportAllInAb.clicked.connect(self._on_export_all_in_ab)
        exp_row.addWidget(self.btnExportSelected, 1)
        exp_row.addWidget(self.btnExportAllInAb, 1)
        pw.addLayout(exp_row)

        right_split.addWidget(preview_wrap)
        right_split.setSizes([240, 380])
        c3.addWidget(right_split, 1)

        splitter.addWidget(col3)
        splitter.setSizes([310, 340, 620])
        outer.addWidget(splitter, 1)

    # ------------------------------------------------------------------
    # Public Top Actions
    # ------------------------------------------------------------------

    def trigger_open_custom_ab(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "打开任意明日方舟 .ab 文件实时预览/解包",
            self.settings.game_root or "",
            "AssetBundle (*.ab)",
        )
        if path:
            self._inspect_ab_file(Path(path))

    def trigger_refresh(self) -> None:
        self._start_scan_current_category()

    def trigger_open_extract_dir(self) -> None:
        out_dir = Path(self.settings.asset_extract_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(out_dir))

    def shutdown(self) -> None:
        self._stop_audio()
        for w in (self._scan_worker, self._inspect_worker, self._preview_worker):
            if w is not None and w.isRunning():
                w.wait(1200)

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _on_category_selected(self, current: Optional[QListWidgetItem], _prev) -> None:
        if current is None:
            return
        cat: AssetCategoryDef = current.data(Qt.UserRole)
        self._current_category = cat
        self.catInfoTitle.setText(cat.title)
        self.catInfoDesc.setText(f"说明：{cat.description}")
        self.catInfoWhere.setText(f"出现位置：{cat.where_in_game}")
        self.catInfoHint.setText(cat.studio_hint)
        self._start_scan_current_category()

    def _start_scan_current_category(self) -> None:
        self._stop_audio()
        groot = (self.settings.game_root or "").strip()
        if not groot or not (Path(groot) / "Arknights_Data").is_dir():
            self._all_bundles = []
            self._filter_bundles()
            self.bundleCountLabel.setText("未设置游戏目录")
            return

        self.bundleCountLabel.setText("索引目录中…")
        if self._scan_worker is not None and self._scan_worker.isRunning():
            try:
                self._scan_worker.finishedSignal.disconnect()
            except Exception:
                pass
        self._scan_worker = _ScanCategoryWorker(groot, self._current_category.key)
        self._scan_worker.finishedSignal.connect(self._on_scan_finished)
        self._scan_worker.start()

    def _on_scan_finished(self, cat_key: str, entries: list) -> None:
        if cat_key != self._current_category.key:
            return
        self._all_bundles = list(entries)
        self._filter_bundles()

    def _filter_bundles(self) -> None:
        q = self.bundleSearch.text().strip().lower()
        self._filtered_bundles = [
            e
            for e in self._all_bundles
            if not q or q in e.logical_name.lower() or q in e.rel_path.lower()
        ]
        self.bundleList.blockSignals(True)
        self.bundleList.clear()
        # Cap visible rows to 1500 to keep Qt instant; user can narrow with search
        display_list = self._filtered_bundles[:1500]
        for e in display_list:
            hot = " [热更]" if e.is_hot_update else ""
            self.bundleList.addItem(f"{e.logical_name}{hot}   ({e.size_text})")
        self.bundleList.blockSignals(False)

        total = len(self._filtered_bundles)
        if total > 1500:
            self.bundleCountLabel.setText(f"显示前 1500 / 共 {total} 个包（输入关键字精确筛选）")
        else:
            self.bundleCountLabel.setText(f"共 {total} 个包")
        self.hubStatusBadge.setText(f"{self._current_category.title} · {len(self._all_bundles)} 包 · 0 MB 缓存")

    def _on_bundle_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._filtered_bundles):
            return
        entry = self._filtered_bundles[row]
        self._inspect_ab_file(entry.ab_path)

    def _inspect_ab_file(self, ab_path: Path) -> None:
        self._stop_audio()
        self._current_ab_path = ab_path
        self._inspected_items = []
        self.assetList.clear()
        self.imagePreview.set_pil_image(None)
        self.audioBar.setVisible(False)
        self.assetCountLabel.setText(f"解析 {ab_path.name} 中…")

        if self._inspect_worker is not None and self._inspect_worker.isRunning():
            try:
                self._inspect_worker.finishedSignal.disconnect()
            except Exception:
                pass
        self._inspect_worker = _InspectAbWorker(ab_path)
        self._inspect_worker.finishedSignal.connect(self._on_inspect_finished)
        self._inspect_worker.start()

    def _on_inspect_finished(self, ab_path_str: str, items: list, err: str) -> None:
        if self._current_ab_path is None or str(self._current_ab_path) != ab_path_str:
            return
        if err:
            self.assetCountLabel.setText(f"解析失败：{err}")
            return
        self._inspected_items = list(items)
        self.assetList.blockSignals(True)
        self.assetList.clear()
        for it in self._inspected_items:
            tag = "[音频]" if it.media_kind == "audio" else "[图像]"
            self.assetList.addItem(f"{tag}  {it.name}   ({it.detail})")
        self.assetList.blockSignals(False)
        self.assetCountLabel.setText(f"共 {len(self._inspected_items)} 项素材")
        if self._inspected_items:
            self.assetList.setCurrentRow(0)

    def _on_asset_selected(self, row: int) -> None:
        self._stop_audio()
        if self._current_ab_path is None or row < 0 or row >= len(self._inspected_items):
            return
        item = self._inspected_items[row]
        self._last_wav_bytes = None
        if item.media_kind == "audio":
            self.imagePreview.set_pil_image(None)
            self.audioBar.setVisible(True)
            self.audioInfoLabel.setText(f"正在内存解码音频：{item.name}…")
            self.btnPlayAudio.setEnabled(False)
        else:
            self.audioBar.setVisible(False)

        if self._preview_worker is not None and self._preview_worker.isRunning():
            try:
                self._preview_worker.imageReady.disconnect()
                self._preview_worker.audioReady.disconnect()
            except Exception:
                pass
        self._preview_worker = _DecodePreviewWorker(self._current_ab_path, item)
        self._preview_worker.imageReady.connect(self._on_preview_image_ready)
        self._preview_worker.audioReady.connect(self._on_preview_audio_ready)
        self._preview_worker.start()

    def _on_preview_image_ready(self, path_id: int, img: Optional[Image.Image], err: str) -> None:
        row = self.assetList.currentRow()
        if row < 0 or row >= len(self._inspected_items) or self._inspected_items[row].path_id != path_id:
            return
        if err or img is None:
            self.imagePreview.set_pil_image(None)
            return
        self.imagePreview.set_pil_image(img)

    def _on_preview_audio_ready(self, path_id: int, name: str, wav_bytes: bytes, err: str) -> None:
        row = self.assetList.currentRow()
        if row < 0 or row >= len(self._inspected_items) or self._inspected_items[row].path_id != path_id:
            return
        if err or not wav_bytes:
            self.audioInfoLabel.setText(f"音频解码失败：{err or '无音频流'}")
            self.btnPlayAudio.setEnabled(False)
            return
        self._last_wav_bytes = wav_bytes
        self._last_wav_name = name
        kb = len(wav_bytes) / 1024.0
        self.audioInfoLabel.setText(f"[音频] {name}  ({kb:.0f} KB WAV，内存就绪)")
        self.btnPlayAudio.setEnabled(True)

    def _on_play_audio(self) -> None:
        if not self._last_wav_bytes or winsound is None:
            return
        try:
            winsound.PlaySound(None, winsound.SND_PURGE)
            winsound.PlaySound(self._last_wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
        except Exception as exc:
            QMessageBox.warning(self, "试听失败", str(exc))

    def _stop_audio(self) -> None:
        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

    def _on_export_selected(self) -> None:
        if self._current_ab_path is None:
            return
        rows = sorted({idx.row() for idx in self.assetList.selectedIndexes()})
        items = [self._inspected_items[r] for r in rows if 0 <= r < len(self._inspected_items)]
        if not items:
            QMessageBox.information(self, "提示", "请先在右侧列表选中要导出的素材（支持按住 Ctrl/Shift 多选）。")
            return
        self._do_export(items)

    def _on_export_all_in_ab(self) -> None:
        if self._current_ab_path is None or not self._inspected_items:
            return
        self._do_export(self._inspected_items)

    def _do_export(self, items: List[InspectedAssetItem]) -> None:
        assert self._current_ab_path is not None
        out_dir = (
            Path(self.settings.asset_extract_dir)
            / self._current_category.key
            / sanitize_filename(self._current_ab_path.stem)
        )
        try:
            saved = export_ab_items_to_dir(self._current_ab_path, items, out_dir)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("解包导出完成")
        box.setText(f"已导出 {len(saved)} 个素材文件到：\n{out_dir}")
        open_btn = box.addButton("打开目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            os.startfile(str(out_dir))
