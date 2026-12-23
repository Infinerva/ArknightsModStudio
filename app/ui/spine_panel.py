"""Full-page Spine Studio with live assembled chibi view and synchronized atlas contour highlight."""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QDragEnterEvent, QDropEvent
from PyQt5.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.ab_extractor import (
    ExtractedSpineResult,
    check_ab_dependencies,
    extract_and_save_operator_spine,
)
from app.config import AppSettings
from app.image_ops import load_rgba_image
from app.naming import ModTargetSpec
from app.spine_ops import (
    SPINE_KIND_META,
    SPINE_KIND_ORDER,
    SpineBundleSlot,
    SpineKind,
    load_spine_files_into_slots,
    spine_target_stem,
)
from app.spine_renderer import assemble_spine_setup_pose, parse_atlas_regions
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController
from app.ui.spine_viewer import SpineAssembledWidget, SpineAtlasHighlightWidget


class AbExtractWorker(QThread):
    finishedSignal = pyqtSignal(object, str)

    def __init__(
        self,
        game_root: str,
        spec: ModTargetSpec,
        save_root: str,
        custom_ab_path: Optional[str] = None,
    ) -> None:
        super().__init__()
        self._game_root = game_root
        self._spec = spec
        self._save_root = save_root
        self._custom_ab_path = custom_ab_path

    def run(self) -> None:
        try:
            res = extract_and_save_operator_spine(
                self._game_root,
                self._spec,
                self._save_root,
                custom_ab_path=self._custom_ab_path,
                merge_split_alpha=True,
            )
            self.finishedSignal.emit(res, "")
        except Exception as exc:
            self.finishedSignal.emit(None, str(exc))


class SpinePanelWidget(QWidget):
    """Full-page Spine Studio: horizontal slot pills + 50/50 Assembled Chibi & Atlas Contour views."""

    spineChanged = pyqtSignal()
    extractBusyChanged = pyqtSignal(bool)

    def __init__(
        self,
        settings: AppSettings,
        spec_provider: Callable[[], Optional[ModTargetSpec]],
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._spec_provider = spec_provider
        self._lamp = lamp
        self._slots: Dict[SpineKind, SpineBundleSlot] = {}
        self._current_kind: SpineKind = "battle_front"
        self._extract_worker: Optional[AbExtractWorker] = None
        self._last_extracted_dir: Optional[Path] = None
        self._slot_buttons: Dict[SpineKind, QPushButton] = {}

        self.setAcceptDrops(True)
        self._build_ui()
        self._refresh_slot_pills()
        self._refresh_current_slot_view()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # Top control strip inside the Spine Studio page
        top_card = FoilCard(self._lamp, show_crop_marks=True)
        tc_lay = QVBoxLayout(top_card)
        tc_lay.setContentsMargins(14, 10, 14, 10)
        tc_lay.setSpacing(8)

        # Row 1: Diffraction eyebrow + 5 horizontal holographic slot pills + game dir quick config
        row1 = QHBoxLayout()
        row1.setSpacing(8)

        eyebrow = QLabel("PLATE 02 · SPINE & CONTOUR")
        eyebrow.setObjectName("ChapterEyebrow")
        row1.addWidget(eyebrow)
        row1.addSpacing(8)

        self.slotBtnGroup = QButtonGroup(self)
        self.slotBtnGroup.setExclusive(True)
        for kind in SPINE_KIND_ORDER:
            short_name = {
                "battle_front": "战斗正面",
                "battle_back": "战斗背面",
                "build": "基建小人",
                "dyn_illust": "动态立绘",
                "dyn_entry": "入场动画",
            }[kind]
            btn = FoilButton(short_name, variant="slot", lamp=self._lamp)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked=False, k=kind: self._select_kind(k))
            self.slotBtnGroup.addButton(btn)
            self._slot_buttons[kind] = btn
            row1.addWidget(btn)

        row1.addStretch(1)

        self.gameRootInput = QLineEdit(self.settings.game_root)
        self.gameRootInput.setPlaceholderText("游戏目录（含 Arknights_Data）")
        self.gameRootInput.setMinimumWidth(210)
        self.gameRootInput.setMaximumWidth(320)
        self.gameRootInput.textChanged.connect(self._on_game_root_changed)
        row1.addWidget(self.gameRootInput)

        btnBrowseGame = QPushButton("游戏目录…")
        btnBrowseGame.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnBrowseGame.clicked.connect(self._on_browse_game_root)
        row1.addWidget(btnBrowseGame)
        tc_lay.addLayout(row1)

        # Row 2: Active slot info + slot-specific actions (generous spacing, never clipped!)
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        self.chkSlotEnabled = QCheckBox("导出当前槽位")
        self.chkSlotEnabled.setChecked(True)
        self.chkSlotEnabled.toggled.connect(self._on_slot_enabled_toggled)
        row2.addWidget(self.chkSlotEnabled)

        self.slotInfoLabel = QLabel("未导入资源")
        self.slotInfoLabel.setObjectName("Muted")
        row2.addWidget(self.slotInfoLabel, 1)

        btnSwapPng = QPushButton("替换贴图 (.png)")
        btnSwapPng.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnSwapPng.setToolTip("保留当前骨骼与图集，仅替换主贴图 PNG（适合 PS 改图后快速更新）")
        btnSwapPng.clicked.connect(self._on_swap_slot_png)
        row2.addWidget(btnSwapPng)

        btnResetView = QPushButton("重置视角")
        btnResetView.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnResetView.clicked.connect(lambda: self.assembledView.reset_view())
        row2.addWidget(btnResetView)

        btnClearSlot = QPushButton("清空此槽位")
        btnClearSlot.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnClearSlot.clicked.connect(self._on_clear_current_slot)
        row2.addWidget(btnClearSlot)

        btnClearAll = QPushButton("清空全部")
        btnClearAll.setObjectName("DangerBtn")
        btnClearAll.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnClearAll.clicked.connect(self.clear_all)
        row2.addWidget(btnClearAll)

        tc_lay.addLayout(row2)
        lay.addWidget(top_card)

        # Main Dual Interactive Views: Left = Live Assembled Chibi | Right = Atlas Parts Sheet
        dual = QSplitter(Qt.Horizontal)
        dual.setChildrenCollapsible(False)

        # Left Card: In-Game Assembled Chibi View
        left_card = FoilCard(self._lamp, show_crop_marks=True)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 10, 12, 10)
        l_lay.setSpacing(6)

        lhdr = QHBoxLayout()
        ltitle = QLabel("局内组装形象视图")
        ltitle.setObjectName("SectionTitle")
        lhdr.addWidget(ltitle)
        lhdr.addStretch(1)
        self.selectedPartBadge = QLabel("点击小人任意部位定位部件")
        self.selectedPartBadge.setObjectName("Badge")
        lhdr.addWidget(self.selectedPartBadge)
        l_lay.addLayout(lhdr)

        self.assembledView = SpineAssembledWidget(lamp=self._lamp)
        self.assembledView.partSelected.connect(self._on_assembled_part_clicked)
        l_lay.addWidget(self.assembledView, 1)

        # Right Card: Unpacked Atlas Sheet + Contour Highlight
        right_card = FoilCard(self._lamp, show_crop_marks=True)
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(12, 10, 12, 10)
        r_lay.setSpacing(6)

        rhdr = QHBoxLayout()
        rtitle = QLabel("部件图集视图（轮廓高亮）")
        rtitle.setObjectName("SectionTitle")
        rhdr.addWidget(rtitle)
        rhdr.addStretch(1)
        self.targetStemLabel = QLabel("")
        self.targetStemLabel.setObjectName("Muted")
        rhdr.addWidget(self.targetStemLabel)
        r_lay.addLayout(rhdr)

        self.atlasView = SpineAtlasHighlightWidget(lamp=self._lamp)
        self.atlasView.regionSelected.connect(self._on_atlas_region_clicked)
        self.atlasView.fileDropped.connect(self._on_single_file_dropped)
        self.atlasView.clickedEmpty.connect(self.trigger_import_files)
        r_lay.addWidget(self.atlasView, 1)

        dual.addWidget(left_card)
        dual.addWidget(right_card)
        dual.setSizes([540, 540])
        lay.addWidget(dual, 1)

    # ------------------------------------------------------------------
    # Public API (called by MainWindow top header buttons)
    # ------------------------------------------------------------------

    def get_slots_copy(self) -> Dict[SpineKind, SpineBundleSlot]:
        return {k: copy.deepcopy(v) for k, v in self._slots.items() if v.has_content()}

    def has_any_enabled_content(self) -> bool:
        return any(s.enabled and s.has_content() for s in self._slots.values())

    def clear_all(self) -> None:
        self._slots.clear()
        self._refresh_slot_pills()
        self._refresh_current_slot_view()
        self.spineChanged.emit()

    def refresh_target_labels(self) -> None:
        spec = self._spec_provider()
        if spec is None:
            self.targetStemLabel.setText("请先在左侧选择干员")
            return
        try:
            stem = spine_target_stem(spec, self._current_kind)
            self.targetStemLabel.setText(f"输出：spine/{stem}.*")
        except ValueError as exc:
            self.targetStemLabel.setText(f"⚠ {exc}")

    def trigger_extract_from_game(self) -> None:
        self._start_extract(custom_ab_path=None)

    def trigger_extract_from_custom_ab(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要提取 Spine 小人的 .ab 文件",
            self.gameRootInput.text().strip(),
            "AssetBundle (*.ab *.bundle);;所有文件 (*.*)",
        )
        if path:
            self._start_extract(custom_ab_path=path)

    def trigger_import_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            f"导入 {SPINE_KIND_META[self._current_kind][0]} 文件（可多选 .skel/.atlas/.png）",
            str(self._last_extracted_dir or self.settings.extract_dir),
            "Spine 资源 (*.skel *.json *.atlas *.png *.jpg *.webp *.bytes *.txt);;所有文件 (*.*)",
        )
        if files:
            self._import_paths(files)

    def trigger_open_extract_dir(self) -> None:
        target = self._last_extracted_dir or Path(self.settings.extract_dir)
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))

    # ------------------------------------------------------------------
    # Bidirectional Click Sync (Chibi <-> Atlas Sheet)
    # ------------------------------------------------------------------

    def _on_assembled_part_clicked(self, region_name: str, slot_name: str) -> None:
        self.atlasView.set_selected_region(region_name)
        label = region_name if region_name == slot_name else f"{region_name}  ({slot_name})"
        self.selectedPartBadge.setText(f"选中部件：{label}")

    def _on_atlas_region_clicked(self, region_name: str) -> None:
        self.assembledView.set_selected_region(region_name)
        self.selectedPartBadge.setText(f"选中部件：{region_name}")

    # ------------------------------------------------------------------
    # Drag & Drop
    # ------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime and mime.hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if not mime or not mime.hasUrls():
            return
        paths = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
        if not paths:
            return
        event.acceptProposedAction()
        if len(paths) == 1 and Path(paths[0]).is_file() and Path(paths[0]).suffix.lower() == ".ab":
            self._start_extract(custom_ab_path=paths[0])
            return
        self._import_paths(paths)

    def _on_single_file_dropped(self, path: str) -> None:
        if Path(path).suffix.lower() == ".ab":
            self._start_extract(custom_ab_path=path)
        else:
            self._import_paths([path])

    def _import_paths(self, paths: List[str]) -> None:
        try:
            loaded = load_spine_files_into_slots(
                paths,
                fallback_kind=self._current_kind,
                merge_split_alpha=True,
            )
        except Exception as exc:
            QMessageBox.critical(self, "导入 Spine 文件失败", str(exc))
            return

        if not loaded:
            QMessageBox.information(
                self,
                "未识别到 Spine 文件",
                "请拖入 .skel / .json / .atlas / .png 文件（或整个小人文件夹），也可直接拖入 .ab 文件提取。",
            )
            return

        for kind, new_slot in loaded.items():
            if kind in self._slots:
                cur = self._slots[kind]
                if new_slot.skel_bytes is not None:
                    cur.skel_bytes = new_slot.skel_bytes
                    cur.skel_ext = new_slot.skel_ext
                    cur.skel_source_name = new_slot.skel_source_name
                if new_slot.atlas_text is not None:
                    cur.atlas_text = new_slot.atlas_text
                    cur.atlas_source_name = new_slot.atlas_source_name
                if new_slot.textures:
                    cur.textures = new_slot.textures
                    cur.alpha_textures = new_slot.alpha_textures
                cur.enabled = True
            else:
                self._slots[kind] = new_slot

        self._current_kind = next(iter(loaded.keys()))
        self._refresh_slot_pills()
        self._refresh_current_slot_view()
        self.spineChanged.emit()

    # ------------------------------------------------------------------
    # Slot Selection & Rendering
    # ------------------------------------------------------------------

    def _select_kind(self, kind: SpineKind) -> None:
        self._current_kind = kind
        self._refresh_slot_pills()
        self._refresh_current_slot_view()

    def _refresh_slot_pills(self) -> None:
        short_names = {
            "battle_front": "战斗正面",
            "battle_back": "战斗背面",
            "build": "基建小人",
            "dyn_illust": "动态立绘",
            "dyn_entry": "入场动画",
        }
        for kind in SPINE_KIND_ORDER:
            btn = self._slot_buttons[kind]
            slot = self._slots.get(kind)
            prefix = "● " if (slot and slot.has_content() and slot.enabled) else (
                "○ " if (slot and slot.has_content()) else ""
            )
            btn.setText(f"{prefix}{short_names[kind]}")
            btn.blockSignals(True)
            btn.setChecked(kind == self._current_kind)
            btn.blockSignals(False)

    def _refresh_current_slot_view(self) -> None:
        self.refresh_target_labels()
        slot = self._slots.get(self._current_kind)

        self.chkSlotEnabled.blockSignals(True)
        self.chkSlotEnabled.setChecked(slot.enabled if slot else True)
        self.chkSlotEnabled.blockSignals(False)

        self.selectedPartBadge.setText("点击小人任意部位定位部件")

        if not slot or not slot.has_content():
            self.slotInfoLabel.setText("当前槽位尚未导入资源（可点顶部「一键提取原版小人」或直接拖入文件）")
            self.assembledView.set_spine(None, [])
            self.atlasView.set_atlas_data(None, {})
            return

        self.slotInfoLabel.setText(f"{SPINE_KIND_META[self._current_kind][0]}：{slot.summary_text()}")

        page_imgs = [img for _, img in slot.textures]
        regions = {}
        if slot.atlas_text:
            _, regions = parse_atlas_regions(slot.atlas_text)

        self.atlasView.set_atlas_data(page_imgs[0] if page_imgs else None, regions)

        if slot.skel_bytes and slot.atlas_text and page_imgs:
            try:
                assembled = assemble_spine_setup_pose(slot.skel_bytes, slot.skel_ext, slot.atlas_text)
                self.assembledView.set_spine(assembled, page_imgs)
            except Exception as exc:
                self.assembledView.set_spine(
                    None,
                    [],
                    error_text=f"局内组装预览解析失败（不影响打包导出）：\n{exc}",
                )
        else:
            self.assembledView.set_spine(
                None,
                [],
                error_text="仅导入了部分文件。\n补齐 .skel + .atlas + .png 后可在此预览局内组装形象。",
            )

    def _on_slot_enabled_toggled(self, checked: bool) -> None:
        slot = self._slots.get(self._current_kind)
        if slot is not None:
            slot.enabled = checked
            self._refresh_slot_pills()
            self.spineChanged.emit()

    def _on_swap_slot_png(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"选择新的 {SPINE_KIND_META[self._current_kind][0]} 贴图 PNG",
            str(self._last_extracted_dir or self.settings.extract_dir),
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not path:
            return
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.critical(self, "读取图片失败", str(exc))
            return

        slot = self._slots.setdefault(
            self._current_kind, SpineBundleSlot(kind=self._current_kind, enabled=True)
        )
        if slot.textures:
            slot.textures[0] = (Path(path).name, img)
        else:
            slot.textures.append((Path(path).name, img))
        slot.alpha_textures.pop(0, None)
        slot.enabled = True
        self._refresh_slot_pills()
        self._refresh_current_slot_view()
        self.spineChanged.emit()

    def _on_clear_current_slot(self) -> None:
        if self._current_kind in self._slots:
            del self._slots[self._current_kind]
            self._refresh_slot_pills()
            self._refresh_current_slot_view()
            self.spineChanged.emit()

    # ------------------------------------------------------------------
    # Local Game AB Extraction
    # ------------------------------------------------------------------

    def _on_game_root_changed(self, text: str) -> None:
        self.settings.game_root = text.strip()
        self.settings.save()

    def _on_browse_game_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "选择明日方舟游戏目录（含 Arknights_Data）", self.gameRootInput.text().strip()
        )
        if folder:
            self.gameRootInput.setText(folder)

    def _start_extract(self, custom_ab_path: Optional[str]) -> None:
        if self._extract_worker is not None and self._extract_worker.isRunning():
            return
        ok, dep_msg = check_ab_dependencies()
        if not ok:
            QMessageBox.warning(self, "缺少 AB 解包库", dep_msg)
            return

        spec = self._spec_provider()
        if spec is None:
            QMessageBox.warning(self, "未选择干员", "请先在左侧选择目标干员与形态。")
            return
        try:
            spine_target_stem(spec, "battle_front")
        except ValueError as exc:
            QMessageBox.warning(self, "形态未填完整", str(exc))
            return

        game_root = self.gameRootInput.text().strip()
        if not custom_ab_path and not (Path(game_root) / "Arknights_Data").is_dir():
            QMessageBox.warning(
                self,
                "未配置游戏目录",
                "请先点击「游戏目录…」选择包含 Arknights_Data 的明日方舟游戏目录，或点击顶部「从 .ab 提取」。",
            )
            return

        self.extractBusyChanged.emit(True)
        self._extract_worker = AbExtractWorker(
            game_root=game_root,
            spec=spec,
            save_root=self.settings.extract_dir,
            custom_ab_path=custom_ab_path,
        )
        self._extract_worker.finishedSignal.connect(self._on_extract_finished)
        self._extract_worker.start()

    def _on_extract_finished(self, res: Optional[ExtractedSpineResult], err: str) -> None:
        self.extractBusyChanged.emit(False)
        if err or res is None:
            QMessageBox.warning(self, "提取失败", err or "未知错误")
            return

        for kind, slot in res.slots.items():
            self._slots[kind] = slot
        self._last_extracted_dir = res.saved_dir
        if "build" in res.slots:
            self._current_kind = "build"
        elif res.slots:
            self._current_kind = next(iter(res.slots.keys()))

        self._refresh_slot_pills()
        self._refresh_current_slot_view()
        self.spineChanged.emit()

        kinds_cn = "、".join(SPINE_KIND_META[k][0] for k in res.slots.keys())
        msg = (
            f"已成功提取并载入：{kinds_cn}\n"
            f"（共导出 {len(res.saved_files)} 个文件，分离透明通道已自动合并为透明 RGBA PNG）\n\n"
            f"提取目录：{res.saved_dir}\n\n"
            f"现在可以直接在左侧局内视图上点击小人部位，在右侧部件图中定位并高亮轮廓；\n"
            f"用 PS 改完 .png 后点「替换贴图 (.png)」再一键导出即可！"
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("提取成功")
        box.setText(msg)
        open_btn = box.addButton("打开提取目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            self.trigger_open_extract_dir()
