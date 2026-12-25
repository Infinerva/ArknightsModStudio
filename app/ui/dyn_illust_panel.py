"""Dynamic Illustration Studio UI Panel (PLATE 08).

Dedicated full-page studio for Arknights Dynamic Illustrations:
  1. Preview & Part Editing: full assembled view + clickable part contour + upright single-part export & lossless repack
  2. Particle & Environment FX: browse, preview, hide (transparent), or replace effect textures from the bundle
  3. Scale / Position / Slot Hiding: import external 3-piece packs, check Spine 3.8 compatibility, tweak JSON root & hide slots
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set

from PIL import Image
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QShortcut,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import AppSettings
from app.dyn_illust_ops import (
    DynEffectTexture,
    DynIllustProject,
    apply_json_skeleton_tweaks,
    detect_spine_version,
    export_all_regions_to_dir,
    export_spine_3875_workspace,
    extract_dyn_illust_bundle,
    extract_region_upright,
    import_dyn_illust_from_paths,
    inspect_json_skeleton,
    reorder_json_skeleton_slots_by_regions,
    repack_region_into_page,
    repack_regions_from_dir,
)
from app.exporter import sanitize_filename
from app.image_ops import load_rgba_image
from app.naming import ModTargetSpec
from app.spine_ops import SpineBundleSlot, spine_base_key
from app.spine_renderer import AtlasRegion, assemble_spine_setup_pose, parse_atlas_regions
from app.ui.crop_canvas import ImageDropPreview
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController
from app.ui.spine_viewer import SpineAssembledWidget, SpineAtlasHighlightWidget


class _DynExtractWorker(QThread):
    finishedSignal = pyqtSignal(object, str)

    def __init__(
        self,
        game_root: str,
        spec: Optional[ModTargetSpec],
        custom_ab_path: Optional[str] = None,
    ) -> None:
        super().__init__()
        self._game_root = game_root
        self._spec = spec
        self._custom_ab_path = custom_ab_path

    def run(self) -> None:
        try:
            proj = extract_dyn_illust_bundle(
                self._game_root,
                self._spec,
                custom_ab_path=self._custom_ab_path,
            )
            self.finishedSignal.emit(proj, "")
        except Exception as exc:
            self.finishedSignal.emit(None, str(exc))


class DynIllustPanelWidget(QWidget):
    """Dedicated Dynamic Illustration Studio synchronized with the left Operator Sidebar."""

    contentChanged = pyqtSignal()
    extractBusyChanged = pyqtSignal(bool)

    def __init__(
        self,
        settings: AppSettings,
        spec_provider: Callable[[], Optional[ModTargetSpec]],
        *,
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._spec_provider = spec_provider
        self.lamp = lamp

        self._project = DynIllustProject()
        self._active_slot_key: str = "main"  # "main" | "entry" | "portrait"
        self._active_page_idx: int = 0
        self._all_regions: Dict[str, AtlasRegion] = {}
        self._selected_region_name: str = ""
        # Layer draw-order X-ray state (top-to-bottom region names) + original texture snapshots for per-part restore
        self._draw_order_regions: List[str] = []
        self._xray_hidden_regions: Set[str] = set()
        self._orig_page_snapshots: Dict[tuple, Image.Image] = {}

        # Unified Undo / Redo history stack (covers layer reorder, X-ray hide/show, part erase/restore/repack)
        self._undo_stack: List[dict] = []
        self._redo_stack: List[dict] = []
        self._max_history: int = 30

        # Original JSON bytes snapshot for non-destructive root scale / offset / hidden slots
        self._base_json_bytes: Optional[bytes] = None
        self._hidden_slots: Set[str] = set()
        self._updating_ui: bool = False
        self._extract_worker: Optional[_DynExtractWorker] = None

        self._build_ui()
        self._bind_undo_redo_shortcuts()
        self._refresh_all_views()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        # Top sub-navigation header
        top_card = FoilCard(self.lamp, show_crop_marks=True)
        t_lay = QHBoxLayout(top_card)
        t_lay.setContentsMargins(14, 10, 14, 10)
        t_lay.setSpacing(8)

        eyebrow = QLabel("PLATE 08 · DYNAMIC ILLUSTRATION STUDIO")
        eyebrow.setObjectName("ChapterEyebrow")
        t_lay.addWidget(eyebrow)

        self.btnSubPreview = FoilButton("预览与改图", variant="mode", lamp=self.lamp)
        self.btnSubFx = FoilButton("粒子与特效", variant="mode", lamp=self.lamp)
        self.btnSubTweak = FoilButton("大小与部件隐藏", variant="mode", lamp=self.lamp)
        self._sub_btns = [self.btnSubPreview, self.btnSubFx, self.btnSubTweak]
        for idx, b in enumerate(self._sub_btns):
            b.setCheckable(True)
            b.setChecked(idx == 0)
            b.clicked.connect(lambda _=False, i=idx: self._switch_subtab(i))
            t_lay.addWidget(b)

        t_lay.addStretch(1)

        self.versionBadge = QLabel("尚未载入动态立绘")
        self.versionBadge.setObjectName("Badge")
        t_lay.addWidget(self.versionBadge)

        outer.addWidget(top_card)

        self.subStack = QStackedWidget()
        self.subStack.addWidget(self._build_preview_edit_page())
        self.subStack.addWidget(self._build_fx_page())
        self.subStack.addWidget(self._build_tweak_page())
        outer.addWidget(self.subStack, 1)

    def _build_preview_edit_page(self) -> QWidget:
        wrap = QWidget()
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # Compact toolbar strip
        ctrl_card = FoilCard(self.lamp, show_crop_marks=True)
        c_lay = QHBoxLayout(ctrl_card)
        c_lay.setContentsMargins(12, 8, 12, 8)
        c_lay.setSpacing(8)

        c_lay.addWidget(QLabel("当前编辑项"))
        self.slotCombo = QComboBox()
        self.slotCombo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.slotCombo.setMinimumWidth(140)
        self.slotCombo.currentIndexChanged.connect(self._on_slot_combo_changed)
        c_lay.addWidget(self.slotCombo)

        self.chkSlotExport = QCheckBox("导出此项")
        self.chkSlotExport.setChecked(True)
        self.chkSlotExport.toggled.connect(self._on_slot_export_toggled)
        c_lay.addWidget(self.chkSlotExport)

        c_lay.addSpacing(8)
        c_lay.addWidget(QLabel("贴图页"))
        self.pageCombo = QComboBox()
        self.pageCombo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.pageCombo.setMinimumWidth(120)
        self.pageCombo.currentIndexChanged.connect(self._on_page_combo_changed)
        c_lay.addWidget(self.pageCombo)

        self.chkOnlyTextures = QCheckBox("仅导出贴图（轻量覆盖）")
        self.chkOnlyTextures.setToolTip("勾选后仅打包修改后的 PNG 贴图；取消勾选则导出完整三件套（推荐）")
        self.chkOnlyTextures.setChecked(False)
        c_lay.addWidget(self.chkOnlyTextures)

        c_lay.addSpacing(6)
        self.btnUndo = QPushButton("撤回")
        self.btnUndo.setToolTip("撤回上一步图层调整、隐藏或改图操作 (Ctrl+Z)")
        self.btnUndo.setEnabled(False)
        self.btnUndo.clicked.connect(self.trigger_undo)
        c_lay.addWidget(self.btnUndo)

        self.btnRedo = QPushButton("重做")
        self.btnRedo.setToolTip("重做已撤回的操作 (Ctrl+Y / Ctrl+Shift+Z)")
        self.btnRedo.setEnabled(False)
        self.btnRedo.clicked.connect(self.trigger_redo)
        c_lay.addWidget(self.btnRedo)

        c_lay.addStretch(1)

        self.targetInfoLabel = QLabel("")
        self.targetInfoLabel.setObjectName("Muted")
        c_lay.addWidget(self.targetInfoLabel)
        lay.addWidget(ctrl_card)

        # 3-Column Interactive Views: [HD Assembled View] | [Layer Order & X-Ray] | [Atlas + Unpack/Repack]
        dual = QSplitter(Qt.Horizontal)
        dual.setChildrenCollapsible(False)

        left_card = FoilCard(self.lamp, show_crop_marks=True)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 10, 12, 10)
        l_lay.setSpacing(6)

        lhdr = QHBoxLayout()
        lhdr.setSpacing(6)
        lt = QLabel("高清拼装预览")
        lt.setObjectName("SectionTitle")
        lhdr.addWidget(lt)
        lhdr.addStretch(1)
        self.partBadge = QLabel("点画面定位零件")
        self.partBadge.setObjectName("Badge")
        lhdr.addWidget(self.partBadge)
        btnReset = QPushButton("重置视角")
        btnReset.clicked.connect(lambda: self.assembledView.reset_view())
        lhdr.addWidget(btnReset)
        l_lay.addLayout(lhdr)

        self.assembledView = SpineAssembledWidget(lamp=self.lamp, canvas_size=1536)
        self.assembledView.partSelected.connect(self._on_assembled_part_clicked)
        l_lay.addWidget(self.assembledView, 1)
        dual.addWidget(left_card)

        # Middle Card: Top-to-Bottom Draw Order Layer X-Ray Panel
        mid_card = FoilCard(self.lamp, show_crop_marks=True)
        mid_card.setMinimumWidth(220)
        mid_card.setMaximumWidth(320)
        m_lay = QVBoxLayout(mid_card)
        m_lay.setContentsMargins(10, 10, 10, 10)
        m_lay.setSpacing(6)

        mhdr = QHBoxLayout()
        mt = QLabel("图层（上→下）")
        mt.setObjectName("SectionTitle")
        mhdr.addWidget(mt)
        mhdr.addStretch(1)
        self.xrayCountLabel = QLabel("0 层")
        self.xrayCountLabel.setObjectName("Muted")
        mhdr.addWidget(self.xrayCountLabel)
        m_lay.addLayout(mhdr)

        self.layerFilterInput = QLineEdit()
        self.layerFilterInput.setPlaceholderText("筛选零件（如 LB_ / Coat / Dress）…")
        self.layerFilterInput.setClearButtonEnabled(True)
        self.layerFilterInput.textChanged.connect(self._refresh_layer_order_list)
        m_lay.addWidget(self.layerFilterInput)

        # 1-click hide/show all currently filtered search results!
        m_search_row = QHBoxLayout()
        m_search_row.setSpacing(6)
        btnHideFiltered = QPushButton("隐藏搜索项")
        btnHideFiltered.setToolTip("一键隐藏下方列表中当前筛选出的所有零件（例如搜 LB_ 后一键隐藏全部备用手）")
        btnHideFiltered.clicked.connect(lambda: self._set_filtered_layers_hidden(True))
        btnShowFiltered = QPushButton("显示搜索项")
        btnShowFiltered.setToolTip("一键恢复显示当前筛选出的所有零件")
        btnShowFiltered.clicked.connect(lambda: self._set_filtered_layers_hidden(False))
        m_search_row.addWidget(btnHideFiltered, 1)
        m_search_row.addWidget(btnShowFiltered, 1)
        m_lay.addLayout(m_search_row)

        self.layerOrderList = QListWidget()
        self.layerOrderList.currentItemChanged.connect(self._on_layer_row_selected)
        self.layerOrderList.itemChanged.connect(self._on_layer_check_changed)
        m_lay.addWidget(self.layerOrderList, 1)

        # Layer draw-order movement controls (Up / Down / Top / Bottom)
        m_ord_row = QHBoxLayout()
        m_ord_row.setSpacing(4)
        btnLayerUp = QPushButton("上移")
        btnLayerUp.setToolTip("把选中图层往最前移动一层（盖住原本在它上面的图层）")
        btnLayerUp.clicked.connect(lambda: self._move_selected_layer(-1))
        btnLayerDown = QPushButton("下移")
        btnLayerDown.setToolTip("把选中图层往后移动一层（放到下一层后面）")
        btnLayerDown.clicked.connect(lambda: self._move_selected_layer(1))
        btnLayerTop = QPushButton("置顶")
        btnLayerTop.setToolTip("把选中图层移到最顶层")
        btnLayerTop.clicked.connect(lambda: self._move_selected_layer_extreme(to_top=True))
        btnLayerBottom = QPushButton("置底")
        btnLayerBottom.setToolTip("把选中图层移到最底层")
        btnLayerBottom.clicked.connect(lambda: self._move_selected_layer_extreme(to_top=False))
        for b in (btnLayerUp, btnLayerDown, btnLayerTop, btnLayerBottom):
            b.setStyleSheet("padding: 4px 4px; min-width: 38px;")
            m_ord_row.addWidget(b, 1)
        m_lay.addLayout(m_ord_row)

        m_btn_row1 = QHBoxLayout()
        m_btn_row1.setSpacing(6)
        btnHideSel = QPushButton("隐藏/显示")
        btnHideSel.setToolTip("临时隐藏选中零件以便透视查看下方是否有裙子或身体，并且鼠标可直接穿透点选下层")
        btnHideSel.clicked.connect(self._on_toggle_xray_selected)
        btnShowAll = QPushButton("全部显示")
        btnShowAll.clicked.connect(self._on_xray_show_all)
        m_btn_row1.addWidget(btnHideSel, 1)
        m_btn_row1.addWidget(btnShowAll, 1)
        m_lay.addLayout(m_btn_row1)

        m_btn_row2 = QHBoxLayout()
        m_btn_row2.setSpacing(6)
        btnErasePart = QPushButton("擦成透明")
        btnErasePart.setObjectName("DangerBtn")
        btnErasePart.setToolTip("把当前选中零件在贴图上真正清空成全透明（导出后游戏里也会隐藏该零件）")
        btnErasePart.clicked.connect(self._on_erase_selected_part_transparent)
        btnRestorePart = QPushButton("还原零件")
        btnRestorePart.setToolTip("恢复当前选中零件在刚提取/导入时的原始画面")
        btnRestorePart.clicked.connect(self._on_restore_selected_part)
        m_btn_row2.addWidget(btnErasePart, 1)
        m_btn_row2.addWidget(btnRestorePart, 1)
        m_lay.addLayout(m_btn_row2)

        self.layerModeTip = QLabel("勾选仅用于透视看下层；调整顺序支持撤回(Ctrl+Z)/重做(Ctrl+Y)。")
        self.layerModeTip.setObjectName("Muted")
        self.layerModeTip.setWordWrap(True)
        m_lay.addWidget(self.layerModeTip)

        dual.addWidget(mid_card)

        right_card = FoilCard(self.lamp, show_crop_marks=True)
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(12, 10, 12, 10)
        r_lay.setSpacing(6)

        rhdr = QHBoxLayout()
        rt = QLabel("零件大图与无损拆图回填")
        rt.setObjectName("SectionTitle")
        rhdr.addWidget(rt)
        rhdr.addStretch(1)
        self.regionDetailLabel = QLabel("未选中零件")
        self.regionDetailLabel.setObjectName("Muted")
        rhdr.addWidget(self.regionDetailLabel)
        r_lay.addLayout(rhdr)

        self.atlasView = SpineAtlasHighlightWidget(lamp=self.lamp)
        self.atlasView.regionSelected.connect(self._on_atlas_region_clicked)
        self.atlasView.fileDropped.connect(self._on_atlas_file_dropped)
        self.atlasView.clickedEmpty.connect(self.trigger_import_external)
        r_lay.addWidget(self.atlasView, 1)

        # Single-part & batch unpack/repack actions
        p_row1 = QHBoxLayout()
        p_row1.setSpacing(6)
        self.btnExportPart = FoilButton("导出选中零件（自动摆正）", variant="light", lamp=self.lamp)
        self.btnExportPart.setToolTip("把当前高亮零件单独保存为已摆正方向的透明 PNG，方便进画图软件修改")
        self.btnExportPart.clicked.connect(self._on_export_selected_part)
        self.btnRepackPart = FoilButton("回填此零件 PNG", variant="ring", lamp=self.lamp)
        self.btnRepackPart.setToolTip("把改好的单个零件 PNG 按原坐标与旋转角度精准拼回大图，绝不污染周围零件")
        self.btnRepackPart.clicked.connect(self._on_repack_selected_part)
        p_row1.addWidget(self.btnExportPart, 1)
        p_row1.addWidget(self.btnRepackPart, 1)
        r_lay.addLayout(p_row1)

        p_row2 = QHBoxLayout()
        p_row2.setSpacing(6)
        btnExportAll = QPushButton("拆出全部")
        btnExportAll.clicked.connect(self._on_export_all_parts)
        btnBatchRepack = QPushButton("批量回填")
        btnBatchRepack.clicked.connect(self._on_repack_parts_from_dir)
        btnSwapWhole = QPushButton("换整张图")
        btnSwapWhole.clicked.connect(self._on_swap_whole_atlas_page)
        p_row2.addWidget(btnExportAll, 1)
        p_row2.addWidget(btnBatchRepack, 1)
        p_row2.addWidget(btnSwapWhole, 1)
        r_lay.addLayout(p_row2)

        btnSpineProj = FoilButton("导出 Spine 3.8.75 工程包（一键进 Spine 调层级与动作）", variant="ring", lamp=self.lamp)
        btnSpineProj.setToolTip(
            "一键生成可直接导入 Spine 3.8.75 的完整工程包（自动将 3.8.99 骨骼兼容降至 3.8.75，并按原目录结构还原全部未裁切零件到 images/）"
        )
        btnSpineProj.clicked.connect(self.trigger_export_spine_3875_project)
        r_lay.addWidget(btnSpineProj)

        dual.addWidget(right_card)
        dual.setSizes([500, 240, 440])
        lay.addWidget(dual, 1)
        return wrap

    def _build_fx_page(self) -> QWidget:
        card = FoilCard(self.lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        hint = QLabel(
            "这里展示动态立绘周围飘动的火焰、烟雾、光点、花瓣等小特效图。你可以导出原图修改，或一键换成全透明图片把碍眼的特效关掉（不改动游戏原文件）。"
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)

        left_w = QWidget()
        lw = QVBoxLayout(left_w)
        lw.setContentsMargins(0, 0, 4, 0)
        lw.setSpacing(6)
        self.fxSearch = QLineEdit()
        self.fxSearch.setPlaceholderText("筛选特效小图名称…")
        self.fxSearch.setClearButtonEnabled(True)
        self.fxSearch.textChanged.connect(self._refresh_fx_list)
        lw.addWidget(self.fxSearch)
        self.fxList = QListWidget()
        self.fxList.currentRowChanged.connect(self._on_fx_selected)
        lw.addWidget(self.fxList, 1)
        split.addWidget(left_w)

        right_w = QWidget()
        rw = QVBoxLayout(right_w)
        rw.setContentsMargins(4, 0, 0, 0)
        rw.setSpacing(8)
        self.fxPreview = ImageDropPreview(placeholder="点击左侧特效小图预览\n或直接拖入 PNG 替换")
        self.fxPreview.fileDropped.connect(self._on_fx_dropped)
        rw.addWidget(self.fxPreview, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btnFxReplace = FoilButton("导入替换图…", variant="light", lamp=self.lamp)
        btnFxReplace.clicked.connect(self._on_fx_pick_replacement)
        btnFxHide = FoilButton("换成全透明（隐藏此特效）", variant="ring", lamp=self.lamp)
        btnFxHide.clicked.connect(self._on_fx_toggle_hide)
        btnFxExport = QPushButton("导出原图")
        btnFxExport.clicked.connect(self._on_fx_export_orig)
        btnFxRevert = QPushButton("恢复原版")
        btnFxRevert.clicked.connect(self._on_fx_revert)
        btn_row.addWidget(btnFxReplace)
        btn_row.addWidget(btnFxHide)
        btn_row.addWidget(btnFxExport)
        btn_row.addWidget(btnFxRevert)
        rw.addLayout(btn_row)
        split.addWidget(right_w)

        split.setSizes([340, 680])
        lay.addWidget(split, 1)
        return card

    def _build_tweak_page(self) -> QWidget:
        card = FoilCard(self.lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        # External import & version check card
        imp_box = QFrame()
        imp_box.setObjectName("SubCard")
        ib = QHBoxLayout(imp_box)
        ib.setContentsMargins(12, 10, 12, 10)
        ib.setSpacing(10)
        self.tweakStatusLabel = QLabel("可导入外部下载的动态立绘文件夹或 ZIP，自动检查版本并一键换绑给左侧选中的干员/皮肤。")
        self.tweakStatusLabel.setWordWrap(True)
        ib.addWidget(self.tweakStatusLabel, 1)
        btnImp = FoilButton("导入外部动态立绘（文件 / ZIP）", variant="light", lamp=self.lamp)
        btnImp.clicked.connect(self.trigger_import_external)
        ib.addWidget(btnImp)
        lay.addWidget(imp_box)

        # Transform controls (works for JSON skeletons)
        tr_row = QHBoxLayout()
        tr_row.setSpacing(10)
        tr_row.addWidget(QLabel("整体缩放 (%)"))
        self.spinScalePct = QSpinBox()
        self.spinScalePct.setRange(25, 300)
        self.spinScalePct.setValue(100)
        tr_row.addWidget(self.spinScalePct)

        tr_row.addWidget(QLabel("左右偏移 (X)"))
        self.spinOffX = QSpinBox()
        self.spinOffX.setRange(-2000, 2000)
        self.spinOffX.setValue(0)
        tr_row.addWidget(self.spinOffX)

        tr_row.addWidget(QLabel("上下偏移 (Y)"))
        self.spinOffY = QSpinBox()
        self.spinOffY.setRange(-2000, 2000)
        self.spinOffY.setValue(0)
        tr_row.addWidget(self.spinOffY)

        self.btnApplyJsonTweaks = FoilButton("应用微调与部件隐藏", variant="light", lamp=self.lamp)
        self.btnApplyJsonTweaks.clicked.connect(self._on_apply_json_tweaks)
        tr_row.addWidget(self.btnApplyJsonTweaks)

        self.btnResetJsonTweaks = QPushButton("恢复默认")
        self.btnResetJsonTweaks.clicked.connect(self._on_reset_json_tweaks)
        tr_row.addWidget(self.btnResetJsonTweaks)
        tr_row.addStretch(1)
        lay.addLayout(tr_row)

        self.tweakHintLabel = QLabel("说明：整体大小、位置与部件隐藏功能适用于 .json 格式动态立绘（如外部导出的动态立绘三件套）。")
        self.tweakHintLabel.setObjectName("Muted")
        self.tweakHintLabel.setWordWrap(True)
        lay.addWidget(self.tweakHintLabel)

        # Slot checklist for hiding unwanted decorations
        self.slotFilterInput = QLineEdit()
        self.slotFilterInput.setPlaceholderText("搜索部件插槽名（勾选即隐藏该部件，如 bg / smoke / frame）…")
        self.slotFilterInput.setClearButtonEnabled(True)
        self.slotFilterInput.textChanged.connect(self._filter_json_slots)
        lay.addWidget(self.slotFilterInput)

        self.jsonSlotList = QListWidget()
        self.jsonSlotList.itemChanged.connect(self._on_json_slot_item_changed)
        lay.addWidget(self.jsonSlotList, 1)
        return card

    # ------------------------------------------------------------------
    # Public API (for MainWindow top actions & footer export bar)
    # ------------------------------------------------------------------

    def get_project(self) -> DynIllustProject:
        return self._project

    def only_textures_mode(self) -> bool:
        return self.chkOnlyTextures.isChecked()

    def refresh_target_labels(self) -> None:
        spec = self._spec_provider()
        if spec is None:
            self.targetInfoLabel.setText("请在左侧选择干员与形态")
            return
        try:
            key = spine_base_key(spec)
            self.targetInfoLabel.setText(f"导出命名：dyn_illust_{key}.*")
        except ValueError as exc:
            self.targetInfoLabel.setText(str(exc))

    def trigger_extract_from_game(self) -> None:
        spec = self._spec_provider()
        if spec is None:
            QMessageBox.information(self, "提示", "请先在左侧选择一位干员及形态（精二或动态皮肤）。")
            return
        groot = (self.settings.game_root or "").strip()
        if not groot or not (Path(groot) / "Arknights_Data").is_dir():
            QMessageBox.warning(self, "未设置游戏目录", "请先配置正确的明日方舟 PC 游戏目录。")
            return
        self._start_extract_worker(groot, spec, custom_ab=None)

    def trigger_extract_from_ab(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择动态立绘 .ab 文件（arts/dynchars/*.ab）",
            self.settings.game_root or "",
            "AssetBundle (*.ab)",
        )
        if path:
            self._start_extract_worker(self.settings.game_root, self._spec_provider(), custom_ab=path)

    def trigger_import_external(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择动态立绘文件（支持 .zip 含安卓/PC .ab、.ab、.skel / .json / .atlas / .png）",
            "",
            "动态立绘与压缩包 (*.zip *.ab *.skel *.json *.atlas *.png *.jpg *.webp);;所有文件 (*.*)",
        )
        if not paths:
            return
        self._load_external_paths(paths)

    def trigger_export_spine_3875_project(self) -> None:
        sl = self._active_slot()
        if sl is None or not sl.skel_bytes or not sl.atlas_text or not sl.textures:
            QMessageBox.information(
                self,
                "尚未载入完整动态立绘",
                "请先提取原版动态立绘，或导入外部动态立绘（含安卓 .ab 压缩包），再导出 Spine 3.8.75 工程包。",
            )
            return
        spec = self._spec_provider()
        if spec is not None:
            try:
                stem = f"dyn_illust_{spine_base_key(spec)}"
            except ValueError:
                stem = sanitize_filename(spec.char_name or "dyn_illust")
            folder_name = sanitize_filename(f"{spec.char_name}_{stem}_Spine3875")
        else:
            stem = Path(sl.skel_source_name or "dyn_illust").stem
            folder_name = sanitize_filename(f"{stem}_Spine3875")

        out_dir = Path(self.settings.asset_extract_dir) / "spine_3875_projects" / folder_name
        try:
            skel_fp, img_cnt, orig_ver, patched = export_spine_3875_workspace(
                sl, out_dir, stem=stem, target_version="3.8.75"
            )
        except Exception as exc:
            QMessageBox.warning(self, "导出 Spine 工程失败", str(exc))
            return

        ver_line = (
            f"• 骨骼版本已自动从 {orig_ver} 兼容转为 3.8.75\n"
            if patched
            else f"• 骨骼版本：{orig_ver or '3.8.75'}（直接兼容）\n"
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Spine 3.8.75 工程包已生成")
        box.setText(
            f"导出成功！目录：\n{out_dir}\n\n"
            f"{ver_line}"
            f"• 骨骼文件：{skel_fp.name}\n"
            f"• 已按原目录与原始尺寸还原 {img_cnt} 张零件图到 images/\n\n"
            "在 Spine 3.8.75 中点击「导入数据 (Import Data)」选择该骨骼文件，并将图片路径指向本目录的 images 即可直接编辑动作与换身子！"
        )
        open_btn = box.addButton("打开工程目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            os.startfile(str(out_dir))

    def trigger_open_extract_dir(self) -> None:
        out_dir = Path(self.settings.asset_extract_dir) / "dyn_illust_parts"
        out_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(out_dir))

    def trigger_clear_all(self) -> None:
        self._project = DynIllustProject()
        self._base_json_bytes = None
        self._hidden_slots.clear()
        self._xray_hidden_regions.clear()
        self._draw_order_regions = []
        self._orig_page_snapshots.clear()
        self._clear_history()
        self._selected_region_name = ""
        self._refresh_all_views()
        self.contentChanged.emit()

    def shutdown(self) -> None:
        if self._extract_worker is not None and self._extract_worker.isRunning():
            self._extract_worker.wait(1500)

    # ------------------------------------------------------------------
    # Internal Extraction & Import
    # ------------------------------------------------------------------

    def _switch_subtab(self, idx: int) -> None:
        self.subStack.setCurrentIndex(idx)
        for i, b in enumerate(self._sub_btns):
            b.blockSignals(True)
            b.setChecked(i == idx)
            b.blockSignals(False)

    def _start_extract_worker(
        self,
        game_root: str,
        spec: Optional[ModTargetSpec],
        *,
        custom_ab: Optional[str] = None,
    ) -> None:
        if self._extract_worker is not None and self._extract_worker.isRunning():
            return
        self.extractBusyChanged.emit(True)
        self.versionBadge.setText("正在提取动态立绘…")
        self._extract_worker = _DynExtractWorker(game_root, spec, custom_ab)
        self._extract_worker.finishedSignal.connect(self._on_extract_done)
        self._extract_worker.start()

    def _on_extract_done(self, proj: Optional[DynIllustProject], err: str) -> None:
        self.extractBusyChanged.emit(False)
        if err or proj is None:
            self.versionBadge.setText("提取未找到资源")
            QMessageBox.warning(self, "提取动态立绘失败", err or "未找到动态立绘资源。")
            return
        self._project = proj
        self._capture_base_json()
        self._capture_orig_page_snapshots()
        self._xray_hidden_regions.clear()
        self._clear_history()
        self._active_slot_key = "main" if proj.main_slot else ("entry" if proj.entry_slot else "portrait")
        self._active_page_idx = 0
        self._refresh_all_views()
        self.contentChanged.emit()

    def _load_external_paths(self, paths: List[str]) -> None:
        try:
            proj = import_dyn_illust_from_paths(paths)
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        if not proj.has_any_content():
            QMessageBox.warning(self, "未找到动态立绘", "所选文件/压缩包内未识别到有效的骨骼、图集或贴图。")
            return
        self._project = proj
        self._capture_base_json()
        self._capture_orig_page_snapshots()
        self._xray_hidden_regions.clear()
        self._clear_history()
        self._active_slot_key = "main" if proj.main_slot else ("entry" if proj.entry_slot else "portrait")
        self._active_page_idx = 0
        self._refresh_all_views()
        self.contentChanged.emit()

        # Check Spine 3.8 version and warn immediately if incompatible
        sl = self._active_slot()
        if sl and sl.skel_bytes:
            ver, ok, msg = detect_spine_version(sl.skel_bytes, sl.skel_ext)
            if not ok:
                QMessageBox.warning(self, "Spine 版本提醒", msg)

    def _capture_base_json(self) -> None:
        self._hidden_slots.clear()
        sl = self._project.main_slot
        if sl and sl.skel_bytes and sl.skel_ext == ".json":
            self._base_json_bytes = bytes(sl.skel_bytes)
        else:
            self._base_json_bytes = None

    def _capture_orig_page_snapshots(self) -> None:
        self._orig_page_snapshots.clear()
        for key, sl in (
            ("main", self._project.main_slot),
            ("entry", self._project.entry_slot),
            ("portrait", self._project.portrait_slot),
        ):
            if sl is None:
                continue
            for idx, (_lbl, im) in enumerate(sl.textures):
                self._orig_page_snapshots[(key, idx)] = im.convert("RGBA").copy()

    def _active_slot(self) -> Optional[SpineBundleSlot]:
        if self._active_slot_key == "entry":
            return self._project.entry_slot
        if self._active_slot_key == "portrait":
            return self._project.portrait_slot
        return self._project.main_slot

    # ------------------------------------------------------------------
    # Refresh Views
    # ------------------------------------------------------------------

    def _refresh_all_views(self) -> None:
        prev_upd = self._updating_ui
        self._updating_ui = True
        try:
            self.slotCombo.clear()
            mapping = [
                ("main", "主体动态立绘", self._project.main_slot),
                ("entry", "入场动画", self._project.entry_slot),
                ("portrait", "动态半身卡", self._project.portrait_slot),
            ]
            target_idx = 0
            for key, label, sl in mapping:
                status = "已载入" if sl and sl.has_content() else "无"
                self.slotCombo.addItem(f"{label}（{status}）", key)
                if key == self._active_slot_key:
                    target_idx = self.slotCombo.count() - 1
            self.slotCombo.setCurrentIndex(target_idx)
        finally:
            self._updating_ui = prev_upd

        self._refresh_active_slot_canvas()
        self._refresh_fx_list()
        self._refresh_json_tweak_ui()
        self.refresh_target_labels()

    def _refresh_active_slot_canvas(self, *, preserve_view: bool = False) -> None:
        sl = self._active_slot()
        prev_upd = self._updating_ui
        self._updating_ui = True
        try:
            self.chkSlotExport.setChecked(bool(sl and sl.enabled))
            self.pageCombo.clear()
            if sl and sl.textures:
                for i, (tname, im) in enumerate(sl.textures):
                    self.pageCombo.addItem(f"第 {i + 1} 页 ({im.width}×{im.height})", i)
                self._active_page_idx = max(0, min(self._active_page_idx, len(sl.textures) - 1))
                self.pageCombo.setCurrentIndex(self._active_page_idx)
            else:
                self.pageCombo.addItem("无贴图", 0)
                self._active_page_idx = 0
        finally:
            self._updating_ui = prev_upd

        if sl is None or not sl.has_content():
            self.versionBadge.setText("尚未载入动态立绘")
            self._all_regions = {}
            self._draw_order_regions = []
            self.assembledView.set_spine(None, [])
            self.atlasView.set_atlas_data(None, {})
            self._refresh_layer_order_list()
            self.partBadge.setText("点击画面任意部位定位零件")
            self.regionDetailLabel.setText("未选中零件")
            return

        ver, ok, msg = detect_spine_version(sl.skel_bytes, sl.skel_ext)
        self.versionBadge.setText(msg if ok else f"⚠ {msg}")

        page_imgs = [im for _lbl, im in sl.textures]
        if sl.atlas_text:
            _pages, self._all_regions = parse_atlas_regions(sl.atlas_text)
        else:
            self._all_regions = {}

        if sl.skel_bytes and sl.atlas_text and page_imgs:
            try:
                assembled = assemble_spine_setup_pose(sl.skel_bytes, sl.skel_ext, sl.atlas_text)
                # Preserve custom draw order when only textures refreshed; reset on fresh load
                if not preserve_view or not self._draw_order_regions:
                    seen_r: Set[str] = set()
                    ordered: List[str] = []
                    for p in reversed(assembled.parts):
                        rn = p.region.name
                        if rn not in seen_r:
                            seen_r.add(rn)
                            ordered.append(rn)
                    self._draw_order_regions = ordered
                self.assembledView.set_spine(
                    assembled,
                    page_imgs,
                    preserve_view=preserve_view,
                    hidden_regions=self._xray_hidden_regions,
                )
                if preserve_view and self._draw_order_regions:
                    self.assembledView.set_custom_draw_order(self._draw_order_regions)
            except Exception:
                self._draw_order_regions = list(self._all_regions.keys())
                self.assembledView.set_spine(None, [])
        else:
            self._draw_order_regions = list(self._all_regions.keys())
            self.assembledView.set_spine(None, [])

        if hasattr(self, "layerModeTip"):
            if sl.skel_ext == ".json":
                self.layerModeTip.setText("当前为 .json 骨骼：图层上下调整会直接写入导出文件；支持 Ctrl+Z 撤回 / Ctrl+Y 重做。")
            else:
                self.layerModeTip.setText("勾选与图层排序可实时预览（支持 Ctrl+Z/Y）；.skel 若需写入游戏顺序请导出 Spine 3.8.75 工程。")

        self._refresh_layer_order_list()
        self._show_active_atlas_page()

    def _show_active_atlas_page(self) -> None:
        sl = self._active_slot()
        if sl is None or not sl.textures:
            self.atlasView.set_atlas_data(None, {})
            return
        pidx = max(0, min(self._active_page_idx, len(sl.textures) - 1))
        page_img = sl.textures[pidx][1]
        page_regs = {k: r for k, r in self._all_regions.items() if r.page_index == pidx}
        self.atlasView.set_atlas_data(page_img, page_regs)
        if self._selected_region_name in page_regs:
            self.atlasView.set_selected_region(self._selected_region_name)

    def _on_slot_combo_changed(self, _idx: int) -> None:
        if self._updating_ui:
            return
        key = self.slotCombo.currentData()
        if key:
            self._active_slot_key = str(key)
            self._active_page_idx = 0
            self._selected_region_name = ""
            self._refresh_active_slot_canvas()

    def _on_slot_export_toggled(self, checked: bool) -> None:
        if self._updating_ui:
            return
        sl = self._active_slot()
        if sl is not None:
            sl.enabled = checked
            self.contentChanged.emit()

    def _on_page_combo_changed(self, idx: int) -> None:
        if self._updating_ui or idx < 0:
            return
        self._active_page_idx = idx
        self._show_active_atlas_page()

    def _on_assembled_part_clicked(self, region_name: str) -> None:
        self._select_region(region_name, from_assembled=True)

    def _on_atlas_region_clicked(self, region_name: str) -> None:
        self._select_region(region_name, from_assembled=False)

    def _select_region(self, region_name: str, *, from_assembled: bool) -> None:
        self._selected_region_name = region_name
        reg = self._all_regions.get(region_name)
        if reg is not None:
            if reg.page_index != self._active_page_idx:
                self._active_page_idx = reg.page_index
                self._updating_ui = True
                if 0 <= reg.page_index < self.pageCombo.count():
                    self.pageCombo.setCurrentIndex(reg.page_index)
                self._updating_ui = False
                self._show_active_atlas_page()
            rot_note = " · 原图旋转90°(导出自动摆正)" if reg.rotate else ""
            self.partBadge.setText(f"已选零件：{region_name}")
            self.regionDetailLabel.setText(
                f"{region_name}  ({reg.width}×{reg.height} · 第{reg.page_index + 1}页{rot_note})"
            )
        else:
            self.partBadge.setText("点击画面任意部位定位零件")
            self.regionDetailLabel.setText("未选中零件")
        self.atlasView.set_selected_region(region_name)
        if not from_assembled:
            self.assembledView.set_selected_region(region_name)
        # Sync selection in the Layer Order list without re-triggering signals
        if hasattr(self, "layerOrderList"):
            self.layerOrderList.blockSignals(True)
            for row in range(self.layerOrderList.count()):
                it = self.layerOrderList.item(row)
                if it and it.data(Qt.UserRole) == region_name:
                    self.layerOrderList.setCurrentRow(row)
                    self.layerOrderList.scrollToItem(it)
                    break
            self.layerOrderList.blockSignals(False)

    # ------------------------------------------------------------------
    # Unified Undo / Redo History Stack
    # ------------------------------------------------------------------

    def _bind_undo_redo_shortcuts(self) -> None:
        sc_undo = QShortcut(QKeySequence.Undo, self)
        sc_undo.setContext(Qt.WidgetWithChildrenShortcut)
        sc_undo.activated.connect(self.trigger_undo)

        sc_redo1 = QShortcut(QKeySequence.Redo, self)
        sc_redo1.setContext(Qt.WidgetWithChildrenShortcut)
        sc_redo1.activated.connect(self.trigger_redo)

        sc_redo2 = QShortcut(QKeySequence("Ctrl+Y"), self)
        sc_redo2.setContext(Qt.WidgetWithChildrenShortcut)
        sc_redo2.activated.connect(self.trigger_redo)

    def _capture_history_state(self, *, copy_textures: bool = False) -> Optional[dict]:
        sl = self._active_slot()
        if sl is None:
            return None
        tex_snap = [
            (lbl, im.copy() if copy_textures else im)
            for lbl, im in sl.textures
        ]
        return {
            "slot_key": self._active_slot_key,
            "textures": tex_snap,
            "skel_bytes": bytes(sl.skel_bytes) if sl.skel_bytes is not None else None,
            "draw_order": list(self._draw_order_regions),
            "xray_hidden": set(self._xray_hidden_regions),
            "selected_region": self._selected_region_name,
        }

    def _push_undo_state(self, *, copy_textures: bool = False) -> None:
        st = self._capture_history_state(copy_textures=copy_textures)
        if st is None:
            return
        self._undo_stack.append(st)
        if len(self._undo_stack) > self._max_history:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._update_undo_redo_buttons()

    def _clear_history(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._update_undo_redo_buttons()

    def _update_undo_redo_buttons(self) -> None:
        if hasattr(self, "btnUndo"):
            u = len(self._undo_stack)
            self.btnUndo.setEnabled(u > 0)
            self.btnUndo.setText(f"撤回 ({u})" if u > 0 else "撤回")
        if hasattr(self, "btnRedo"):
            r = len(self._redo_stack)
            self.btnRedo.setEnabled(r > 0)
            self.btnRedo.setText(f"重做 ({r})" if r > 0 else "重做")

    def _apply_history_state(self, st: dict) -> None:
        self._active_slot_key = st["slot_key"]
        sl = self._active_slot()
        if sl is None:
            return
        tex_changed = (
            len(sl.textures) != len(st["textures"])
            or any(sl.textures[i][1] is not st["textures"][i][1] for i in range(len(sl.textures)))
        )
        sl.textures = [(lbl, im) for lbl, im in st["textures"]]
        sl.skel_bytes = bytes(st["skel_bytes"]) if st["skel_bytes"] is not None else None
        self._draw_order_regions = list(st["draw_order"])
        self._xray_hidden_regions = set(st["xray_hidden"])
        self._selected_region_name = str(st.get("selected_region") or "")

        if tex_changed:
            self._refresh_active_slot_canvas(preserve_view=True)
        else:
            self.assembledView.set_hidden_regions(self._xray_hidden_regions)
            self.assembledView.set_custom_draw_order(self._draw_order_regions)
            self._refresh_layer_order_list()
        if self._selected_region_name:
            self._select_region(self._selected_region_name, from_assembled=False)
        self.contentChanged.emit()

    def trigger_undo(self) -> None:
        if not self._undo_stack:
            return
        cur = self._capture_history_state(copy_textures=False)
        prev = self._undo_stack.pop()
        if cur is not None:
            self._redo_stack.append(cur)
        self._apply_history_state(prev)
        self._update_undo_redo_buttons()

    def trigger_redo(self) -> None:
        if not self._redo_stack:
            return
        cur = self._capture_history_state(copy_textures=False)
        nxt = self._redo_stack.pop()
        if cur is not None:
            self._undo_stack.append(cur)
        self._apply_history_state(nxt)
        self._update_undo_redo_buttons()

    # ------------------------------------------------------------------
    # Layer Order X-Ray Inspection, Reordering & Per-Part Erase / Restore
    # ------------------------------------------------------------------

    def _refresh_layer_order_list(self) -> None:
        if not hasattr(self, "layerOrderList"):
            return
        q = self.layerFilterInput.text().strip().lower()
        self.layerOrderList.blockSignals(True)
        self.layerOrderList.clear()
        total = len(self._draw_order_regions)
        hidden_cnt = len(self._xray_hidden_regions)
        for rank, rname in enumerate(self._draw_order_regions, start=1):
            if q and q not in rname.lower():
                continue
            item = QListWidgetItem(f"{rank:03d}  {rname}")
            item.setData(Qt.UserRole, rname)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked if rname in self._xray_hidden_regions else Qt.Checked)
            self.layerOrderList.addItem(item)
            if rname == self._selected_region_name:
                self.layerOrderList.setCurrentItem(item)
        self.layerOrderList.blockSignals(False)
        suffix = f"（藏 {hidden_cnt}）" if hidden_cnt else ""
        self.xrayCountLabel.setText(f"{total} 层{suffix}")

    def _on_layer_row_selected(self, current: Optional[QListWidgetItem], _prev) -> None:
        if current is None:
            return
        rname = str(current.data(Qt.UserRole) or "")
        if rname and rname != self._selected_region_name:
            self._select_region(rname, from_assembled=False)

    def _on_layer_check_changed(self, item: QListWidgetItem) -> None:
        rname = str(item.data(Qt.UserRole) or "")
        if not rname:
            return
        want_hidden = item.checkState() != Qt.Checked
        if want_hidden == (rname in self._xray_hidden_regions):
            return
        self._push_undo_state(copy_textures=False)
        if want_hidden:
            self._xray_hidden_regions.add(rname)
        else:
            self._xray_hidden_regions.discard(rname)
        self.assembledView.set_hidden_regions(self._xray_hidden_regions)
        hidden_cnt = len(self._xray_hidden_regions)
        suffix = f"（藏 {hidden_cnt}）" if hidden_cnt else ""
        self.xrayCountLabel.setText(f"{len(self._draw_order_regions)} 层{suffix}")

    def _set_filtered_layers_hidden(self, hide: bool) -> None:
        """Hide or show all layers currently displayed in `layerOrderList` (matching the search query)."""
        targets: List[str] = []
        for row in range(self.layerOrderList.count()):
            it = self.layerOrderList.item(row)
            if it is not None:
                rn = str(it.data(Qt.UserRole) or "")
                if rn:
                    targets.append(rn)
        if not targets:
            return
        changed = any((rn not in self._xray_hidden_regions) if hide else (rn in self._xray_hidden_regions) for rn in targets)
        if not changed:
            return
        self._push_undo_state(copy_textures=False)
        if hide:
            self._xray_hidden_regions.update(targets)
        else:
            self._xray_hidden_regions.difference_update(targets)
        self.assembledView.set_hidden_regions(self._xray_hidden_regions)
        self._refresh_layer_order_list()

    def _sync_layer_order_to_json_and_view(self) -> None:
        sl = self._active_slot()
        if sl is not None and sl.skel_bytes and sl.skel_ext == ".json":
            try:
                sl.skel_bytes = reorder_json_skeleton_slots_by_regions(
                    sl.skel_bytes, self._draw_order_regions
                )
            except Exception:
                pass
        self.assembledView.set_custom_draw_order(self._draw_order_regions)
        self._refresh_layer_order_list()
        if self._selected_region_name:
            self._select_region(self._selected_region_name, from_assembled=False)
        self.contentChanged.emit()

    def _move_selected_layer(self, delta: int) -> None:
        rname = self._selected_region_name
        if not rname or rname not in self._draw_order_regions:
            QMessageBox.information(self, "提示", "请先选中一个要调整层级的零件。")
            return
        idx = self._draw_order_regions.index(rname)
        new_idx = idx + delta
        if not (0 <= new_idx < len(self._draw_order_regions)):
            return
        self._push_undo_state(copy_textures=False)
        self._draw_order_regions[idx], self._draw_order_regions[new_idx] = (
            self._draw_order_regions[new_idx],
            self._draw_order_regions[idx],
        )
        self._sync_layer_order_to_json_and_view()

    def _move_selected_layer_extreme(self, *, to_top: bool) -> None:
        rname = self._selected_region_name
        if not rname or rname not in self._draw_order_regions:
            QMessageBox.information(self, "提示", "请先选中一个要调整层级的零件。")
            return
        idx = self._draw_order_regions.index(rname)
        target_idx = 0 if to_top else len(self._draw_order_regions) - 1
        if idx == target_idx:
            return
        self._push_undo_state(copy_textures=False)
        self._draw_order_regions.pop(idx)
        if to_top:
            self._draw_order_regions.insert(0, rname)
        else:
            self._draw_order_regions.append(rname)
        self._sync_layer_order_to_json_and_view()

    def _on_toggle_xray_selected(self) -> None:
        rname = self._selected_region_name
        if not rname:
            QMessageBox.information(self, "提示", "请先在左侧画面或中间列表选中一个零件。")
            return
        self._push_undo_state(copy_textures=False)
        if rname in self._xray_hidden_regions:
            self._xray_hidden_regions.discard(rname)
        else:
            self._xray_hidden_regions.add(rname)
        self.assembledView.set_hidden_regions(self._xray_hidden_regions)
        self._refresh_layer_order_list()

    def _on_xray_show_all(self) -> None:
        if not self._xray_hidden_regions:
            return
        self._push_undo_state(copy_textures=False)
        self._xray_hidden_regions.clear()
        self.assembledView.set_hidden_regions(self._xray_hidden_regions)
        self._refresh_layer_order_list()

    def _on_erase_selected_part_transparent(self) -> None:
        sl = self._active_slot()
        reg = self._all_regions.get(self._selected_region_name)
        if sl is None or reg is None or not (0 <= reg.page_index < len(sl.textures)):
            QMessageBox.information(self, "提示", "请先选中要清空为透明的零件。")
            return
        self._push_undo_state(copy_textures=False)
        blank = Image.new("RGBA", (max(1, reg.width), max(1, reg.height)), (0, 0, 0, 0))
        lbl, cur_page = sl.textures[reg.page_index]
        sl.textures[reg.page_index] = (lbl, repack_region_into_page(cur_page, reg, blank))
        # Ensure it's not also hidden in X-ray so user sees the true erased state
        self._xray_hidden_regions.discard(reg.name)
        self._refresh_active_slot_canvas(preserve_view=True)
        self._select_region(reg.name, from_assembled=False)
        self.contentChanged.emit()

    def _on_restore_selected_part(self) -> None:
        sl = self._active_slot()
        reg = self._all_regions.get(self._selected_region_name)
        if sl is None or reg is None or not (0 <= reg.page_index < len(sl.textures)):
            QMessageBox.information(self, "提示", "请先选中要还原的零件。")
            return
        orig_page = self._orig_page_snapshots.get((self._active_slot_key, reg.page_index))
        if orig_page is None:
            QMessageBox.information(self, "暂无快照", "没有找到该零件的原始备份，请重新提取或导入。")
            return
        self._push_undo_state(copy_textures=False)
        orig_part = extract_region_upright(orig_page, reg)
        lbl, cur_page = sl.textures[reg.page_index]
        sl.textures[reg.page_index] = (lbl, repack_region_into_page(cur_page, reg, orig_part))
        self._xray_hidden_regions.discard(reg.name)
        self._refresh_active_slot_canvas(preserve_view=True)
        self._select_region(reg.name, from_assembled=False)
        self.contentChanged.emit()

    # ------------------------------------------------------------------
    # Single-Part & Batch Unpack / Lossless Repack
    # ------------------------------------------------------------------

    def _on_export_selected_part(self) -> None:
        sl = self._active_slot()
        reg = self._all_regions.get(self._selected_region_name)
        if sl is None or reg is None or not (0 <= reg.page_index < len(sl.textures)):
            QMessageBox.information(self, "提示", "请先在左侧人物图或右侧大图集上点击选中一个零件。")
            return
        upright = extract_region_upright(sl.textures[reg.page_index][1], reg)
        out_dir = Path(self.settings.asset_extract_dir) / "dyn_illust_parts"
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / f"{sanitize_filename(reg.name.replace('/', '_'))}.png"
        upright.save(fp, format="PNG")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("零件已单独导出")
        box.setText(
            f"已将零件「{reg.name}」（{upright.width}×{upright.height}，已自动摆正方向）保存到：\n{fp}\n\n"
            "用画图软件改完这张小图后，点击「回填此零件 PNG」即可无损拼回大图！"
        )
        open_btn = box.addButton("打开目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            os.startfile(str(out_dir))

    def _on_repack_selected_part(self) -> None:
        sl = self._active_slot()
        reg = self._all_regions.get(self._selected_region_name)
        if sl is None or reg is None or not (0 <= reg.page_index < len(sl.textures)):
            QMessageBox.information(self, "提示", "请先选中要回填的零件。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"选择改好的零件图片 → 回填到 {reg.name}",
            str(Path(self.settings.asset_extract_dir) / "dyn_illust_parts"),
            "图片文件 (*.png *.webp *.jpg *.jpeg)",
        )
        if not path:
            return
        try:
            edited = load_rgba_image(path)
            lbl, orig_page = sl.textures[reg.page_index]
            updated_page = repack_region_into_page(orig_page, reg, edited)
            self._push_undo_state(copy_textures=False)
            sl.textures[reg.page_index] = (lbl, updated_page)
        except Exception as exc:
            QMessageBox.warning(self, "回填失败", str(exc))
            return
        self._refresh_active_slot_canvas(preserve_view=True)
        self._select_region(reg.name, from_assembled=False)
        self.contentChanged.emit()

    def _on_export_all_parts(self) -> None:
        sl = self._active_slot()
        if sl is None or not sl.atlas_text or not sl.textures:
            QMessageBox.information(self, "提示", "请先提取或导入动态立绘。")
            return
        spec = self._spec_provider()
        sub = sanitize_filename(spec.char_name if spec else "dyn_parts")
        out_dir = Path(self.settings.asset_extract_dir) / "dyn_illust_parts" / sub
        try:
            saved = export_all_regions_to_dir(sl.atlas_text, [im for _l, im in sl.textures], out_dir)
        except Exception as exc:
            QMessageBox.warning(self, "拆图失败", str(exc))
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("全部零件拆出完成")
        box.setText(
            f"已拆出 {len(saved)} 个摆正后的独立透明零件 PNG（附回填清单）：\n{out_dir}\n\n"
            "改完其中任意几张图后，点「从文件夹批量回填」即可一次性全部拼回大图！"
        )
        open_btn = box.addButton("打开目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            os.startfile(str(out_dir))

    def _on_repack_parts_from_dir(self) -> None:
        sl = self._active_slot()
        if sl is None or not sl.atlas_text or not sl.textures:
            QMessageBox.information(self, "提示", "请先提取或导入动态立绘。")
            return
        folder = QFileDialog.getExistingDirectory(
            self,
            "选择改好零件所在的文件夹",
            str(Path(self.settings.asset_extract_dir) / "dyn_illust_parts"),
        )
        if not folder:
            return
        try:
            new_pages, count = repack_regions_from_dir(
                sl.atlas_text, [im for _l, im in sl.textures], folder
            )
        except Exception as exc:
            QMessageBox.warning(self, "批量回填失败", str(exc))
            return
        if count <= 0:
            QMessageBox.information(self, "未匹配到零件", "该文件夹中没有匹配到当前图集的零件 PNG。")
            return
        self._push_undo_state(copy_textures=False)
        for i, new_im in enumerate(new_pages):
            sl.textures[i] = (sl.textures[i][0], new_im)
        self._refresh_active_slot_canvas(preserve_view=True)
        self.contentChanged.emit()
        QMessageBox.information(self, "批量回填完成", f"已精准回填 {count} 个零件到大图集并刷新预览！")

    def _on_swap_whole_atlas_page(self) -> None:
        sl = self._active_slot()
        if sl is None or not sl.textures:
            QMessageBox.information(self, "提示", "请先提取或导入动态立绘。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"替换整张图集（第 {self._active_page_idx + 1} 页）",
            "",
            "图片文件 (*.png *.webp *.jpg *.jpeg)",
        )
        if path:
            self._on_atlas_file_dropped(path)

    def _on_atlas_file_dropped(self, path: str) -> None:
        sl = self._active_slot()
        if sl is None or not sl.textures:
            self._load_external_paths([path])
            return
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.warning(self, "读取失败", str(exc))
            return
        pidx = max(0, min(self._active_page_idx, len(sl.textures) - 1))
        self._push_undo_state(copy_textures=False)
        sl.textures[pidx] = (Path(path).name, img)
        self._refresh_active_slot_canvas(preserve_view=True)
        self.contentChanged.emit()

    # ------------------------------------------------------------------
    # Particle / Environment FX Tab
    # ------------------------------------------------------------------

    def _refresh_fx_list(self) -> None:
        q = self.fxSearch.text().strip().lower()
        prev_row = self.fxList.currentRow()
        self.fxList.blockSignals(True)
        self.fxList.clear()
        self._filtered_fx: List[DynEffectTexture] = []
        for fx in self._project.fx_textures:
            if q and q not in fx.name.lower():
                continue
            self._filtered_fx.append(fx)
            tag = "[已隐藏] " if fx.hidden_transparent else ("[已替换] " if fx.replacement_image is not None else "")
            self.fxList.addItem(f"{tag}{fx.name}   ({fx.width}×{fx.height})")
        self.fxList.blockSignals(False)
        if 0 <= prev_row < self.fxList.count():
            self.fxList.setCurrentRow(prev_row)
            self._on_fx_selected(prev_row)
        elif self.fxList.count() > 0:
            self.fxList.setCurrentRow(0)
            self._on_fx_selected(0)
        else:
            self.fxPreview.set_pil_image(None)

    def _current_fx(self) -> Optional[DynEffectTexture]:
        row = self.fxList.currentRow()
        if hasattr(self, "_filtered_fx") and 0 <= row < len(self._filtered_fx):
            return self._filtered_fx[row]
        return None

    def _on_fx_selected(self, _row: int) -> None:
        fx = self._current_fx()
        self.fxPreview.set_pil_image(fx.effective_image() if fx else None)

    def _on_fx_pick_replacement(self) -> None:
        fx = self._current_fx()
        if fx is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, f"替换特效贴图 → {fx.name}", "", "图片文件 (*.png *.webp *.jpg *.jpeg)"
        )
        if path:
            self._on_fx_dropped(path)

    def _on_fx_dropped(self, path: str) -> None:
        fx = self._current_fx()
        if fx is None:
            return
        try:
            fx.replacement_image = load_rgba_image(path)
            fx.hidden_transparent = False
            fx.source_note = Path(path).name
        except Exception as exc:
            QMessageBox.warning(self, "读取失败", str(exc))
            return
        self._refresh_fx_list()
        self.contentChanged.emit()

    def _on_fx_toggle_hide(self) -> None:
        fx = self._current_fx()
        if fx is None:
            return
        fx.hidden_transparent = not fx.hidden_transparent
        if fx.hidden_transparent:
            fx.replacement_image = None
        self._refresh_fx_list()
        self.contentChanged.emit()

    def _on_fx_export_orig(self) -> None:
        fx = self._current_fx()
        if fx is None:
            return
        out_dir = Path(self.settings.asset_extract_dir) / "dyn_illust_fx"
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / f"{sanitize_filename(fx.name)}.png"
        fx.original_image.convert("RGBA").save(fp, format="PNG")
        QMessageBox.information(self, "导出成功", f"已导出特效原图：\n{fp}")

    def _on_fx_revert(self) -> None:
        fx = self._current_fx()
        if fx is None:
            return
        fx.replacement_image = None
        fx.hidden_transparent = False
        self._refresh_fx_list()
        self.contentChanged.emit()

    # ------------------------------------------------------------------
    # JSON Skeleton Scale / Offset / Hide Slots Tab
    # ------------------------------------------------------------------

    def _refresh_json_tweak_ui(self) -> None:
        summary = inspect_json_skeleton(self._base_json_bytes)
        is_json = summary is not None
        for w in (self.spinScalePct, self.spinOffX, self.spinOffY, self.btnApplyJsonTweaks, self.btnResetJsonTweaks, self.jsonSlotList):
            w.setEnabled(is_json)

        self._all_json_slots = summary.slots if summary else []
        if summary:
            anims = "、".join(summary.animations[:6]) or "无"
            self.tweakStatusLabel.setText(
                f"当前为 .json 格式骨骼（Spine {summary.version or '3.8'} · 动作：{anims} · 共 {len(summary.slots)} 个部件插槽），可直接微调大小、位置与隐藏部件。"
            )
        else:
            sl = self._project.main_slot
            if sl and sl.skel_bytes:
                ver, _ok, _msg = detect_spine_version(sl.skel_bytes, sl.skel_ext)
                self.tweakStatusLabel.setText(
                    f"当前为游戏原版二进制 .skel 骨骼（Spine {ver}）。二进制骨骼的改图与拆图回填请在「预览与改图」标签页操作；大小/位置与部件隐藏微调支持 .json 格式动态立绘。"
                )
            else:
                self.tweakStatusLabel.setText(
                    "可导入外部下载的动态立绘文件夹或 ZIP，自动检查版本并一键换绑给左侧选中的干员/皮肤。"
                )
        self._filter_json_slots()

    def _filter_json_slots(self) -> None:
        q = self.slotFilterInput.text().strip().lower()
        self.jsonSlotList.blockSignals(True)
        self.jsonSlotList.clear()
        for sname, att in getattr(self, "_all_json_slots", []):
            if q and q not in sname.lower() and q not in att.lower():
                continue
            item = QListWidgetItem(f"{sname}   （当前部件：{att or '空'}）")
            item.setData(Qt.UserRole, sname)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if sname in self._hidden_slots else Qt.Unchecked)
            self.jsonSlotList.addItem(item)
        self.jsonSlotList.blockSignals(False)

    def _on_json_slot_item_changed(self, item: QListWidgetItem) -> None:
        sname = str(item.data(Qt.UserRole) or "")
        if not sname:
            return
        if item.checkState() == Qt.Checked:
            self._hidden_slots.add(sname)
        else:
            self._hidden_slots.discard(sname)

    def _on_apply_json_tweaks(self) -> None:
        if self._base_json_bytes is None or self._project.main_slot is None:
            return
        try:
            patched = apply_json_skeleton_tweaks(
                self._base_json_bytes,
                scale_mul=self.spinScalePct.value() / 100.0,
                offset_x=float(self.spinOffX.value()),
                offset_y=float(self.spinOffY.value()),
                hidden_slots=self._hidden_slots,
            )
        except Exception as exc:
            QMessageBox.warning(self, "应用失败", str(exc))
            return
        self._project.main_slot.skel_bytes = patched
        self._refresh_active_slot_canvas()
        self.contentChanged.emit()
        QMessageBox.information(
            self,
            "已应用微调",
            f"已更新缩放 {self.spinScalePct.value()}%、偏移 ({self.spinOffX.value()}, {self.spinOffY.value()})，并隐藏 {len(self._hidden_slots)} 个部件。",
        )

    def _on_reset_json_tweaks(self) -> None:
        self._hidden_slots.clear()
        self.spinScalePct.setValue(100)
        self.spinOffX.setValue(0)
        self.spinOffY.setValue(0)
        if self._base_json_bytes is not None and self._project.main_slot is not None:
            self._project.main_slot.skel_bytes = bytes(self._base_json_bytes)
        self._filter_json_slots()
        self._refresh_active_slot_canvas()
        self.contentChanged.emit()
