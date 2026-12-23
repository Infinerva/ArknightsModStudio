"""Right-panel Illustration Library Gallery with custom folder picker & async thumbnail grid."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image, ImageOps
from PyQt5.QtCore import QSize, Qt, QThread, pyqtSignal
from PyQt5.QtGui import QColor, QDragEnterEvent, QDropEvent, QIcon, QImage, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.config import AppSettings
from app.ui.crop_canvas import IMAGE_EXTENSIONS
from app.ui.diffraction_foil import get_ui_palette


THUMB_SIZE = 86


def _make_placeholder_icon(size: int = THUMB_SIZE) -> QIcon:
    pal = get_ui_palette()
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setBrush(QColor(pal.bg_subcard))
    p.setPen(QPen(QColor(22, 21, 32, 36) if pal.is_light else QColor(255, 255, 255, 28), 1.0))
    p.drawRoundedRect(1, 1, size - 2, size - 2, 8, 8)
    p.end()
    return QIcon(pm)


def _render_thumbnail_qimage(path: str, size: int = THUMB_SIZE) -> Optional[QImage]:
    """Decode and center-fit an image into a square RGBA QImage thumbnail (worker-thread safe)."""
    try:
        with Image.open(path) as raw:
            img = ImageOps.exif_transpose(raw)
            img = img.convert("RGBA")
            img.thumbnail((size - 6, size - 6), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            ox = (size - img.width) // 2
            oy = (size - img.height) // 2
            canvas.alpha_composite(img, (ox, oy))
            data = canvas.tobytes("raw", "RGBA")
            qimg = QImage(data, size, size, size * 4, QImage.Format_RGBA8888)
            return qimg.copy()
    except Exception:
        return None


class _ThumbnailLoaderThread(QThread):
    thumbReady = pyqtSignal(int, str, QImage)

    def __init__(self, generation: int, paths: List[str], parent=None) -> None:
        super().__init__(parent)
        self._gen = generation
        self._paths = paths
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        for p in self._paths:
            if self._cancel:
                return
            qimg = _render_thumbnail_qimage(p, THUMB_SIZE)
            if self._cancel:
                return
            if qimg is not None:
                self.thumbReady.emit(self._gen, p, qimg)


class IllustGalleryWidget(QWidget):
    """Browse a custom illustration folder and single-click to load into the center editor."""

    imageSelected = pyqtSignal(str, bool)  # (file_path, auto_search_operator)

    def __init__(self, settings: AppSettings, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._all_paths: List[Path] = []
        self._item_by_path: Dict[str, QListWidgetItem] = {}
        self._thumb_cache: Dict[str, QIcon] = {}
        self._generation: int = 0
        self._loader: Optional[_ThumbnailLoaderThread] = None

        self.setAcceptDrops(True)
        self._build_ui()

        if self.settings.illust_library_dir and Path(self.settings.illust_library_dir).is_dir():
            self.dirInput.setText(self.settings.illust_library_dir)
            self.refresh_folder()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(7)

        # Row 1: Custom folder path + Browse + Refresh
        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self.dirInput = QLineEdit()
        self.dirInput.setPlaceholderText("选择立绘文件夹路径（也可直接拖入文件夹）…")
        self.dirInput.editingFinished.connect(self._on_dir_edited)
        dir_row.addWidget(self.dirInput, 1)

        btnBrowse = QPushButton("选择目录…")
        btnBrowse.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnBrowse.setStyleSheet("padding: 5px 10px;")
        btnBrowse.clicked.connect(self._on_browse_dir)
        dir_row.addWidget(btnBrowse)

        btnRefresh = QPushButton("刷新")
        btnRefresh.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnRefresh.setStyleSheet("padding: 5px 10px;")
        btnRefresh.clicked.connect(self.refresh_folder)
        dir_row.addWidget(btnRefresh)
        lay.addLayout(dir_row)

        # Row 2: Quick filter + Subfolders + Auto-search operator toggle
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        self.filterInput = QLineEdit()
        self.filterInput.setPlaceholderText("筛选图片名…")
        self.filterInput.setClearButtonEnabled(True)
        self.filterInput.textChanged.connect(self._apply_filter)
        ctrl_row.addWidget(self.filterInput, 1)

        self.chkRecursive = QCheckBox("含子目录")
        self.chkRecursive.setChecked(bool(self.settings.illust_library_recursive))
        self.chkRecursive.toggled.connect(self._on_recursive_toggled)
        ctrl_row.addWidget(self.chkRecursive)

        self.chkAutoSearch = QCheckBox("自动查干员")
        self.chkAutoSearch.setToolTip("单击图片载入画布时，根据图片文件名自动在左侧搜索并定位对应干员")
        self.chkAutoSearch.setChecked(bool(self.settings.illust_library_auto_search))
        self.chkAutoSearch.toggled.connect(self._on_auto_search_toggled)
        ctrl_row.addWidget(self.chkAutoSearch)
        lay.addLayout(ctrl_row)

        # Row 3: Thumbnail Icon Grid
        self.gridList = QListWidget()
        self.gridList.setViewMode(QListView.IconMode)
        self.gridList.setResizeMode(QListView.Adjust)
        self.gridList.setMovement(QListView.Static)
        self.gridList.setWrapping(True)
        self.gridList.setWordWrap(True)
        self.gridList.setUniformItemSizes(True)
        self.gridList.setIconSize(QSize(THUMB_SIZE, THUMB_SIZE))
        self.gridList.setGridSize(QSize(THUMB_SIZE + 22, THUMB_SIZE + 38))
        self.gridList.setSpacing(6)
        self.gridList.itemClicked.connect(self._on_item_clicked)
        self.gridList.itemActivated.connect(self._on_item_clicked)
        lay.addWidget(self.gridList, 1)

        # Row 4: Status hint
        self.statusLabel = QLabel("未设置素材目录：点击上方「选择目录…」指定存放立绘的文件夹")
        self.statusLabel.setObjectName("Muted")
        self.statusLabel.setWordWrap(True)
        lay.addWidget(self.statusLabel)

    # ------------------------------------------------------------------
    # Drag-and-drop a folder directly onto the gallery
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if not mime or not mime.hasUrls():
            return
        for url in mime.urls():
            if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                folder = str(Path(url.toLocalFile()))
                event.acceptProposedAction()
                self.set_folder(folder)
                return

    # ------------------------------------------------------------------
    # Folder Scanning & Async Thumbnails
    # ------------------------------------------------------------------

    def set_folder(self, folder: str) -> None:
        folder = folder.strip()
        self.dirInput.setText(folder)
        self.settings.illust_library_dir = folder
        self.settings.save()
        self.refresh_folder()

    def _on_browse_dir(self) -> None:
        start = self.dirInput.text().strip() or self.settings.output_dir
        folder = QFileDialog.getExistingDirectory(self, "选择立绘素材库文件夹", start)
        if folder:
            self.set_folder(folder)

    def _on_dir_edited(self) -> None:
        folder = self.dirInput.text().strip()
        if folder != self.settings.illust_library_dir:
            self.settings.illust_library_dir = folder
            self.settings.save()
            self.refresh_folder()

    def _on_recursive_toggled(self, checked: bool) -> None:
        self.settings.illust_library_recursive = checked
        self.settings.save()
        self.refresh_folder()

    def _on_auto_search_toggled(self, checked: bool) -> None:
        self.settings.illust_library_auto_search = checked
        self.settings.save()

    def _stop_loader(self) -> None:
        if self._loader is not None:
            self._loader.cancel()
            if self._loader.isRunning():
                self._loader.wait(400)
            self._loader = None

    def refresh_folder(self) -> None:
        self._stop_loader()
        self._generation += 1
        self._all_paths.clear()
        self._item_by_path.clear()
        self.gridList.clear()

        folder_text = self.dirInput.text().strip()
        if not folder_text:
            self.statusLabel.setText("未设置素材目录：点击上方「选择目录…」指定存放立绘的文件夹")
            return

        folder = Path(folder_text)
        if not folder.is_dir():
            self.statusLabel.setText(f"目录不存在：{folder_text}")
            return

        recursive = self.chkRecursive.isChecked()
        found: List[Path] = []
        try:
            if recursive:
                for root, _dirs, files in os.walk(folder):
                    for fn in files:
                        p = Path(root) / fn
                        if p.suffix.lower() in IMAGE_EXTENSIONS:
                            found.append(p)
            else:
                for p in folder.iterdir():
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS:
                        found.append(p)
        except Exception as exc:
            self.statusLabel.setText(f"读取目录失败：{exc}")
            return

        found.sort(key=lambda p: p.name.lower())
        self._all_paths = found
        self._rebuild_visible_items()

    def _apply_filter(self) -> None:
        self._stop_loader()
        self._generation += 1
        self._rebuild_visible_items()

    def _rebuild_visible_items(self) -> None:
        self.gridList.clear()
        self._item_by_path.clear()

        query = self.filterInput.text().strip().lower()
        visible = [p for p in self._all_paths if not query or query in p.stem.lower() or query in p.name.lower()]

        placeholder = _make_placeholder_icon()
        need_load: List[str] = []

        for p in visible:
            pstr = str(p)
            cached = self._thumb_cache.get(pstr)
            item = QListWidgetItem(cached or placeholder, p.stem)
            item.setData(Qt.UserRole, pstr)
            item.setToolTip(f"{p.name}\n{pstr}\n单击载入画布并自动匹配干员")
            item.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            self.gridList.addItem(item)
            self._item_by_path[pstr] = item
            if cached is None:
                need_load.append(pstr)

        total = len(self._all_paths)
        shown = len(visible)
        if total == 0:
            self.statusLabel.setText("该目录下未找到图片（支持 PNG / JPG / WEBP / BMP）")
        elif query:
            self.statusLabel.setText(f"筛选显示 {shown} / {total} 张 · 单击载入画布")
        else:
            self.statusLabel.setText(f"共 {total} 张立绘 · 单击直接载入画布并自动查干员")

        if need_load:
            self._loader = _ThumbnailLoaderThread(self._generation, need_load, parent=self)
            self._loader.thumbReady.connect(self._on_thumb_ready)
            self._loader.start()

    def _on_thumb_ready(self, generation: int, path_str: str, qimg: QImage) -> None:
        if generation != self._generation:
            return
        pm = QPixmap.fromImage(qimg)
        # Draw subtle rounded backing frame matching active theme
        pal = get_ui_palette()
        framed = QPixmap(THUMB_SIZE, THUMB_SIZE)
        framed.fill(Qt.transparent)
        painter = QPainter(framed)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setBrush(QColor(pal.checker_a))
        painter.setPen(QPen(QColor(22, 21, 32, 36) if pal.is_light else QColor(255, 255, 255, 26), 1.0))
        painter.drawRoundedRect(1, 1, THUMB_SIZE - 2, THUMB_SIZE - 2, 8, 8)
        painter.drawPixmap(0, 0, pm)
        painter.end()

        icon = QIcon(framed)
        self._thumb_cache[path_str] = icon
        item = self._item_by_path.get(path_str)
        if item is not None:
            item.setIcon(icon)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        pstr = item.data(Qt.UserRole)
        if pstr and Path(pstr).is_file():
            self.imageSelected.emit(pstr, self.chkAutoSearch.isChecked())

    def shutdown(self) -> None:
        self._stop_loader()
