"""Main PyQt5 window: Diffraction Foil optical style, top action bar, full-page Illust & Spine studios."""

from __future__ import annotations

import copy
import os
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QAction,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QShortcut,
    QSizePolicy,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.ab_extractor import (
    ExtractedIllustResult,
    check_ab_dependencies,
    extract_and_save_operator_illust,
)
from app.config import AppSettings
from app.dyn_illust_ops import export_dyn_illust_mod
from app.exporter import ModSlotItem, export_mod_package
from app.gamedata import CharacterInfo, GameDataStore
from app.home_ui_ops import export_home_ui_mod
from app.hotkey import GlobalHotkeyManager
from app.image_ops import (
    IllustTransform,
    NormCropRect,
    default_crop_for_aspect,
    load_rgba_image,
    render_cropped_asset,
    render_illustration,
    smart_crop_for_subject,
)
from app.mod_manager import create_category
from app.naming import ModTargetSpec, VariantKind
from app.operator_kit_ops import export_operator_kit_mod
from app.ui.asset_hub_panel import AssetHubPanelWidget
from app.ui.crop_canvas import ImageDropPreview, InteractiveCropWidget
from app.ui.diffraction_foil import (
    DiffractionHeaderBanner,
    DiffractionSpectrumBar,
    FoilButton,
    FoilCard,
    FoilLampController,
    FoilStarBadge,
    FoilTitleLabel,
    activate_font,
    app_font_family,
    set_active_ui_palette,
    set_foil_style,
)
from app.ui.dyn_illust_panel import DynIllustPanelWidget
from app.ui.home_ui_panel import HomeUiPanelWidget
from app.ui.illust_gallery import IllustGalleryWidget
from app.ui.mod_manager_panel import ModManagerPanelWidget
from app.ui.operator_kit_panel import OperatorKitPanelWidget
from app.ui.settings_dialog import SettingsDialog
from app.ui.spine_panel import SpinePanelWidget
from app.ui.theme import build_diffraction_qss
from app.ui.voice_archive_panel import VoiceArchivePanelWidget


class OnlineSyncWorker(QThread):
    finishedSignal = pyqtSignal(bool, str)

    def __init__(self, store: GameDataStore, include_chars: bool = False) -> None:
        super().__init__()
        self._store = store
        self._include_chars = include_chars

    def run(self) -> None:
        ok, msg = self._store.sync_online(include_characters=self._include_chars)
        self.finishedSignal.emit(ok, msg)


class IllustExtractWorker(QThread):
    finishedSignal = pyqtSignal(object, str)

    def __init__(
        self,
        game_root: str,
        spec: ModTargetSpec,
        save_root: str,
        *,
        all_forms: bool = False,
        custom_ab_path: Optional[str] = None,
        skin_name_map: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__()
        self._game_root = game_root
        self._spec = spec
        self._save_root = save_root
        self._all_forms = all_forms
        self._custom_ab_path = custom_ab_path
        self._skin_name_map = skin_name_map

    def run(self) -> None:
        try:
            res = extract_and_save_operator_illust(
                self._game_root,
                self._spec,
                self._save_root,
                all_forms=self._all_forms,
                custom_ab_path=self._custom_ab_path,
                skin_name_map=self._skin_name_map,
            )
            self.finishedSignal.emit(res, "")
        except Exception as exc:
            self.finishedSignal.emit(None, str(exc))


class QueueDialog(QDialog):
    """Clean dialog to review or edit the multi-form bundling queue (e.g. E1 + E2 in one ZIP)."""

    def __init__(self, slots: List[ModSlotItem], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("多形态打包队列")
        self.resize(520, 380)
        self._slots = slots

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hint = QLabel("队列非空时，点击「一键打包导出 Mod」会把队列中所有形态合并打进同一个 Mod 包。")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.listWidget = QListWidget()
        lay.addWidget(self.listWidget, 1)

        btn_row = QHBoxLayout()
        btnRemove = QPushButton("移除选中")
        btnRemove.setObjectName("DangerBtn")
        btnRemove.clicked.connect(self._remove_selected)
        btnClear = QPushButton("清空队列")
        btnClear.clicked.connect(self._clear_all)
        btnClose = QPushButton("完成")
        btnClose.setObjectName("PrimaryBtn")
        btnClose.clicked.connect(self.accept)
        btn_row.addWidget(btnRemove)
        btn_row.addWidget(btnClear)
        btn_row.addStretch(1)
        btn_row.addWidget(btnClose)
        lay.addLayout(btn_row)

        self._refresh()

    def _refresh(self) -> None:
        self.listWidget.clear()
        for slot in self._slots:
            files = slot.planned_files()
            self.listWidget.addItem(f"{slot.spec.display_label}   （{len(files)} 个文件）")

    def _remove_selected(self) -> None:
        row = self.listWidget.currentRow()
        if 0 <= row < len(self._slots):
            self._slots.pop(row)
            self._refresh()

    def _clear_all(self) -> None:
        self._slots.clear()
        self._refresh()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"方舟模组工坊 · Diffraction Foil v{__version__}")
        self.resize(1460, 880)
        self.setMinimumSize(1180, 720)

        self.settings = AppSettings.load()
        self.store = GameDataStore()
        self._sync_worker: Optional[OnlineSyncWorker] = None
        self._illust_extract_worker: Optional[IllustExtractWorker] = None
        self._last_extracted_illust_file: Optional[Path] = None
        self._last_extracted_illust_dir: Optional[Path] = None
        self.lamp = FoilLampController(
            self,
            fps=self.settings.animation_fps,
            ambient_orbit=self.settings.ambient_orbit,
        )

        # Current editor state
        self._current_char: Optional[CharacterInfo] = None
        self._illust_img: Optional[Image.Image] = None
        self._illust_label: str = ""
        self._portrait_custom_img: Optional[Image.Image] = None
        self._avatar_custom_img: Optional[Image.Image] = None
        self._portrait_crop: NormCropRect = NormCropRect(0.25, 0.05, 0.5, 0.9)
        self._avatar_crop: NormCropRect = NormCropRect(0.25, 0.05, 0.5, 0.5)
        self._mod_name_edited: bool = False
        self._updating_ui: bool = False

        # Multi-slot bundle queue
        self._queued_slots: List[ModSlotItem] = []

        self._build_ui()
        self.apply_appearance_settings()
        self._bind_shortcuts()
        self._setup_global_hotkey()
        self._load_initial_data()

    # ------------------------------------------------------------------
    # UI Construction (Hero Top Bar + Editorial Divider + Full-Page Studios + Footer)
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Diffraction Foil Print-Sheet Hero Header with Top Mode Switcher & Action Pills
        outer.addWidget(self._build_hero_header())

        # 2. Live animated grating-equation diffraction spectrum divider bar
        outer.addWidget(DiffractionSpectrumBar(self.lamp, height=3))

        # 3. Main Content Area (Left Operator Sidebar + Full-Page Stacked Studio)
        content_wrap = QWidget()
        c_lay = QHBoxLayout(content_wrap)
        c_lay.setContentsMargins(12, 12, 12, 10)
        c_lay.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.operatorSidebar = self._build_operator_sidebar()
        splitter.addWidget(self.operatorSidebar)

        self.workspaceStack = QStackedWidget()
        self.workspaceStack.addWidget(self._build_illust_studio_page())
        self.spinePanel = SpinePanelWidget(
            self.settings, self._build_current_spec, lamp=self.lamp, parent=self
        )
        self.spinePanel.spineChanged.connect(self._refresh_export_preview)
        self.spinePanel.extractBusyChanged.connect(self._on_spine_extract_busy)
        self.workspaceStack.addWidget(self.spinePanel)

        self.voiceArchivePanel = VoiceArchivePanelWidget(
            self.settings,
            self.store,
            self._build_current_spec,
            lamp=self.lamp,
            parent=self,
        )
        self.voiceArchivePanel.contentChanged.connect(self._on_voice_archive_changed)
        self.voiceArchivePanel.extractBusyChanged.connect(self._on_voice_extract_busy)
        self.workspaceStack.addWidget(self.voiceArchivePanel)

        self.homeUiPanel = HomeUiPanelWidget(
            self.settings, lamp=self.lamp, parent=self
        )
        self.homeUiPanel.contentChanged.connect(self._on_home_ui_changed)
        self.workspaceStack.addWidget(self.homeUiPanel)

        self.operatorKitPanel = OperatorKitPanelWidget(
            self.settings, self._build_current_spec, lamp=self.lamp, parent=self
        )
        self.operatorKitPanel.contentChanged.connect(self._on_operator_kit_changed)
        self.workspaceStack.addWidget(self.operatorKitPanel)

        self.dynIllustPanel = DynIllustPanelWidget(
            self.settings, self._build_current_spec, lamp=self.lamp, parent=self
        )
        self.dynIllustPanel.contentChanged.connect(self._on_dyn_illust_changed)
        self.dynIllustPanel.extractBusyChanged.connect(self._on_dyn_extract_busy)
        self.workspaceStack.addWidget(self.dynIllustPanel)

        self.assetHubPanel = AssetHubPanelWidget(
            self.settings, lamp=self.lamp, parent=self
        )
        self.workspaceStack.addWidget(self.assetHubPanel)

        self.modManagerPanel = ModManagerPanelWidget(
            self.settings, lamp=self.lamp, parent=self
        )
        self.modManagerPanel.hotkeyConfigChanged.connect(self._apply_global_hotkey)
        self.modManagerPanel.panicStateChanged.connect(self._on_panic_state_changed)
        self.workspaceStack.addWidget(self.modManagerPanel)

        splitter.addWidget(self.workspaceStack)
        splitter.setSizes([280, 1140])

        c_lay.addWidget(splitter, 1)
        outer.addWidget(content_wrap, 1)

        # 4. Sleek Bottom Export Footer Bar
        self.footerBar = self._build_footer_bar()
        outer.addWidget(self.footerBar)

        # Default to Illustration Studio
        self._switch_workspace(0)

    def _build_hero_header(self) -> QFrame:
        hero = DiffractionHeaderBanner(self.lamp)
        hero.setMinimumHeight(82)
        hero.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        lay = QHBoxLayout(hero)
        lay.setContentsMargins(20, 11, 20, 11)
        lay.setSpacing(14)

        # Die-cut 4-point holographic star emblem
        self.starBadge = FoilStarBadge(self.lamp, size=40)
        lay.addWidget(self.starBadge)

        # Brand identity with foil-clipped headline text
        brand_col = QVBoxLayout()
        brand_col.setSpacing(0)
        eyebrow = QLabel("DIFFRACTION FOIL · BY INFINERVA")
        eyebrow.setObjectName("BrandEyebrow")
        self.brandTitle = FoilTitleLabel("方舟模组工坊", self.lamp, scale=1.72)
        brand_col.addWidget(eyebrow)
        brand_col.addWidget(self.brandTitle)
        lay.addLayout(brand_col)

        lay.addSpacing(6)

        # Collapsible Top Workshop Dropdown Menu + Asset Unpack Hub + Mod Manager
        self._studio_entries = [
            (0, "立绘工坊", "立绘工坊 · 静态立绘 / 半身像 / 头像"),
            (5, "动态立绘工坊", "动态立绘工坊 · 原版改图回填 / 粒子特效 / 外部换绑"),
            (1, "小人工坊", "小人工坊 · 战斗正面 / 战斗背面 / 基建小人"),
            (2, "语音/档案工坊", "语音 / 档案工坊 · 语音音频 / 语音文案 / 档案"),
            (3, "主界面工坊", "主界面工坊 · 主界面背景 / 主题大按钮 / 个人名片"),
            (4, "角色工坊", "角色工坊 · 技能图标 / 信物 / 技能与模组文案"),
        ]
        self._active_studio_idx = 0

        self.btnStudioMenu = FoilButton("立绘工坊 ▼", variant="mode", lamp=self.lamp)
        self.btnStudioMenu.setCheckable(True)
        self.btnStudioMenu.setChecked(True)
        self.btnStudioMenu.setToolTip("展开切换各创作工坊（立绘 / 动态立绘 / 小人 / 语音档案 / 主界面 / 角色）")
        self.btnStudioMenu.clicked.connect(self._open_studio_dropdown)

        self.studioMenu = QMenu(self)
        self._studio_actions: Dict[int, QAction] = {}
        for s_idx, _short_name, menu_title in self._studio_entries:
            act = QAction(menu_title, self)
            act.setCheckable(True)
            act.setChecked(s_idx == 0)
            act.triggered.connect(lambda _=False, target=s_idx: self._switch_workspace(target))
            self.studioMenu.addAction(act)
            self._studio_actions[s_idx] = act

        self.btnModeAssetHub = FoilButton("解包中心", variant="mode", lamp=self.lamp)
        self.btnModeAssetHub.setCheckable(True)
        self.btnModeAssetHub.setToolTip("零本地缓存占用的全游戏分类素材库，支持按需预览、BGM/音效试听与导出")
        self.btnModeAssetHub.clicked.connect(lambda: self._switch_workspace(6))

        self.btnModeMods = FoilButton("模组管理", variant="mode", lamp=self.lamp)
        self.btnModeMods.setCheckable(True)
        self.btnModeMods.clicked.connect(lambda: self._switch_workspace(7))

        lay.addWidget(self.btnStudioMenu)
        lay.addWidget(self.btnModeAssetHub)
        lay.addWidget(self.btnModeMods)

        lay.addStretch(1)

        # Context-aware Top Action Buttons (switched with workspace so nothing is ever cramped!)
        self.topActionsStack = QStackedWidget()
        self.topActionsStack.setStyleSheet("background: transparent;")
        self.topActionsStack.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)

        # Page 0 top actions: Illustration Studio
        act0 = QWidget()
        act0.setStyleSheet("background: transparent;")
        a0_lay = QHBoxLayout(act0)
        a0_lay.setContentsMargins(0, 0, 0, 0)
        a0_lay.setSpacing(6)

        self.btnTopOpenIllust = FoilButton("选择立绘图片", variant="light", lamp=self.lamp)
        self.btnTopOpenIllust.clicked.connect(self._on_choose_illust)
        a0_lay.addWidget(self.btnTopOpenIllust)

        self.btnTopExtractIllust = FoilButton("提取原版立绘", variant="ring", lamp=self.lamp)
        self.btnTopExtractIllust.setToolTip(
            "从本机游戏 .ab 导出当前干员所选形态（精一/精二/皮肤）的原版高清透明立绘 PNG，方便直接进 PS 改图"
        )
        self.btnTopExtractIllust.clicked.connect(self._on_extract_illust_single)
        a0_lay.addWidget(self.btnTopExtractIllust)

        self.btnTopPaste = FoilButton("粘贴 (Ctrl+V)", variant="ring", lamp=self.lamp)
        self.btnTopPaste.clicked.connect(self._on_paste_clipboard)
        a0_lay.addWidget(self.btnTopPaste)

        self.btnTopClearIllust = FoilButton("清空", variant="ring", lamp=self.lamp)
        self.btnTopClearIllust.clicked.connect(self._on_clear_images)
        a0_lay.addWidget(self.btnTopClearIllust)
        self.topActionsStack.addWidget(act0)

        # Page 1 top actions: Spine Studio
        act1 = QWidget()
        act1.setStyleSheet("background: transparent;")
        a1_lay = QHBoxLayout(act1)
        a1_lay.setContentsMargins(0, 0, 0, 0)
        a1_lay.setSpacing(8)

        self.btnTopExtractGame = FoilButton("提取原版小人", variant="light", lamp=self.lamp)
        self.btnTopExtractGame.clicked.connect(lambda: self.spinePanel.trigger_extract_from_game())
        a1_lay.addWidget(self.btnTopExtractGame)

        self.btnTopExtractAb = FoilButton("从 .ab 提取", variant="ring", lamp=self.lamp)
        self.btnTopExtractAb.clicked.connect(lambda: self.spinePanel.trigger_extract_from_custom_ab())
        a1_lay.addWidget(self.btnTopExtractAb)

        self.btnTopImportSpine = FoilButton("导入三件套", variant="ring", lamp=self.lamp)
        self.btnTopImportSpine.clicked.connect(lambda: self.spinePanel.trigger_import_files())
        a1_lay.addWidget(self.btnTopImportSpine)

        self.btnTopOpenExtract = FoilButton("提取目录", variant="ring", lamp=self.lamp)
        self.btnTopOpenExtract.clicked.connect(lambda: self.spinePanel.trigger_open_extract_dir())
        a1_lay.addWidget(self.btnTopOpenExtract)
        self.topActionsStack.addWidget(act1)

        # Page 2 top actions: Voice & Archive Studio
        act2 = QWidget()
        act2.setStyleSheet("background: transparent;")
        a2_lay = QHBoxLayout(act2)
        a2_lay.setContentsMargins(0, 0, 0, 0)
        a2_lay.setSpacing(6)

        self.btnTopExtractText = FoilButton("提取档案/文案", variant="light", lamp=self.lamp)
        self.btnTopExtractText.clicked.connect(lambda: self.voiceArchivePanel.trigger_extract_text())
        a2_lay.addWidget(self.btnTopExtractText)

        self.btnTopExtractVoice = FoilButton("提取语音", variant="ring", lamp=self.lamp)
        self.btnTopExtractVoice.clicked.connect(lambda: self.voiceArchivePanel.trigger_extract_voice_from_game())
        a2_lay.addWidget(self.btnTopExtractVoice)

        self.btnTopImportVA = FoilButton("导入文件", variant="ring", lamp=self.lamp)
        self.btnTopImportVA.clicked.connect(lambda: self.voiceArchivePanel.trigger_import_files())
        a2_lay.addWidget(self.btnTopImportVA)

        self.btnTopOpenVoiceDir = FoilButton("提取目录", variant="ring", lamp=self.lamp)
        self.btnTopOpenVoiceDir.clicked.connect(lambda: self.voiceArchivePanel.trigger_open_extract_dir())
        a2_lay.addWidget(self.btnTopOpenVoiceDir)
        self.topActionsStack.addWidget(act2)

        # Page 3 top actions: Home UI Studio
        act_home = QWidget()
        act_home.setStyleSheet("background: transparent;")
        ah_lay = QHBoxLayout(act_home)
        ah_lay.setContentsMargins(0, 0, 0, 0)
        ah_lay.setSpacing(6)

        self.btnTopWideSplit = FoilButton("宽屏图切分左右", variant="light", lamp=self.lamp)
        self.btnTopWideSplit.clicked.connect(lambda: self.homeUiPanel.trigger_wide_image_split())
        ah_lay.addWidget(self.btnTopWideSplit)

        self.btnTopExtractHomeAll = FoilButton("导出原图", variant="ring", lamp=self.lamp)
        self.btnTopExtractHomeAll.clicked.connect(lambda: self.homeUiPanel.trigger_extract_all_slots())
        ah_lay.addWidget(self.btnTopExtractHomeAll)

        self.btnTopOpenHomeExtract = FoilButton("提取目录", variant="ring", lamp=self.lamp)
        self.btnTopOpenHomeExtract.clicked.connect(lambda: self.homeUiPanel.trigger_open_extract_dir())
        ah_lay.addWidget(self.btnTopOpenHomeExtract)

        self.btnTopClearHome = FoilButton("清空替换", variant="ring", lamp=self.lamp)
        self.btnTopClearHome.clicked.connect(lambda: self.homeUiPanel.trigger_clear_all())
        ah_lay.addWidget(self.btnTopClearHome)
        self.topActionsStack.addWidget(act_home)

        # Page 4 top actions: Operator Kit Studio
        act_kit = QWidget()
        act_kit.setStyleSheet("background: transparent;")
        ak_lay = QHBoxLayout(act_kit)
        ak_lay.setContentsMargins(0, 0, 0, 0)
        ak_lay.setSpacing(6)

        self.btnTopExtractSkillIcons = FoilButton("提取技能图标", variant="light", lamp=self.lamp)
        self.btnTopExtractSkillIcons.clicked.connect(lambda: self.operatorKitPanel.trigger_extract_skill_icons())
        ak_lay.addWidget(self.btnTopExtractSkillIcons)

        self.btnTopOpenKitExtract = FoilButton("图标目录", variant="ring", lamp=self.lamp)
        self.btnTopOpenKitExtract.clicked.connect(lambda: self.operatorKitPanel.trigger_open_extract_dir())
        ak_lay.addWidget(self.btnTopOpenKitExtract)

        self.btnTopClearKit = FoilButton("清空修改", variant="ring", lamp=self.lamp)
        self.btnTopClearKit.clicked.connect(lambda: self.operatorKitPanel.trigger_clear_all())
        ak_lay.addWidget(self.btnTopClearKit)
        self.topActionsStack.addWidget(act_kit)

        # Page 5 top actions: Dynamic Illustration Studio
        act_dyn = QWidget()
        act_dyn.setStyleSheet("background: transparent;")
        ad_lay = QHBoxLayout(act_dyn)
        ad_lay.setContentsMargins(0, 0, 0, 0)
        ad_lay.setSpacing(6)

        self.btnTopExtractDyn = FoilButton("提取动态立绘", variant="light", lamp=self.lamp)
        self.btnTopExtractDyn.clicked.connect(lambda: self.dynIllustPanel.trigger_extract_from_game())
        ad_lay.addWidget(self.btnTopExtractDyn)

        self.btnTopExtractDynAb = FoilButton("从 .ab 提取", variant="ring", lamp=self.lamp)
        self.btnTopExtractDynAb.clicked.connect(lambda: self.dynIllustPanel.trigger_extract_from_ab())
        ad_lay.addWidget(self.btnTopExtractDynAb)

        self.btnTopImportDyn = FoilButton("导入外部/安卓包", variant="ring", lamp=self.lamp)
        self.btnTopImportDyn.setToolTip("支持导入 .zip（含安卓 .ab 动态包）、.ab、或 .skel/.json/.atlas/.png 三件套")
        self.btnTopImportDyn.clicked.connect(lambda: self.dynIllustPanel.trigger_import_external())
        ad_lay.addWidget(self.btnTopImportDyn)

        self.btnTopOpenDynDir = FoilButton("拆图目录", variant="ring", lamp=self.lamp)
        self.btnTopOpenDynDir.clicked.connect(lambda: self.dynIllustPanel.trigger_open_extract_dir())
        ad_lay.addWidget(self.btnTopOpenDynDir)
        self.topActionsStack.addWidget(act_dyn)

        # Page 6 top actions: Asset Unpack Hub
        act_hub = QWidget()
        act_hub.setStyleSheet("background: transparent;")
        ab_lay = QHBoxLayout(act_hub)
        ab_lay.setContentsMargins(0, 0, 0, 0)
        ab_lay.setSpacing(6)

        self.btnTopOpenAnyAb = FoilButton("打开任意 .ab…", variant="light", lamp=self.lamp)
        self.btnTopOpenAnyAb.clicked.connect(lambda: self.assetHubPanel.trigger_open_custom_ab())
        ab_lay.addWidget(self.btnTopOpenAnyAb)

        self.btnTopRefreshHub = FoilButton("刷新索引", variant="ring", lamp=self.lamp)
        self.btnTopRefreshHub.clicked.connect(lambda: self.assetHubPanel.trigger_refresh())
        ab_lay.addWidget(self.btnTopRefreshHub)

        self.btnTopOpenAssetDir = FoilButton("导出目录", variant="ring", lamp=self.lamp)
        self.btnTopOpenAssetDir.clicked.connect(lambda: self.assetHubPanel.trigger_open_extract_dir())
        ab_lay.addWidget(self.btnTopOpenAssetDir)
        self.topActionsStack.addWidget(act_hub)

        # Page 6 top actions: Mod Manager & Safe M4A Launcher
        act3 = QWidget()
        act3.setStyleSheet("background: transparent;")
        a3_lay = QHBoxLayout(act3)
        a3_lay.setContentsMargins(0, 0, 0, 0)
        a3_lay.setSpacing(6)

        self.btnTopLaunchM4A = FoilButton("通过 M4A 启动游戏 →", variant="light", lamp=self.lamp)
        self.btnTopLaunchM4A.clicked.connect(lambda: self.modManagerPanel.trigger_launch_m4a())
        a3_lay.addWidget(self.btnTopLaunchM4A)

        self.btnTopImportMod = FoilButton("导入模组", variant="ring", lamp=self.lamp)
        self.btnTopImportMod.clicked.connect(lambda: self.modManagerPanel.trigger_import_mod())
        a3_lay.addWidget(self.btnTopImportMod)

        self.btnTopOpenModLib = FoilButton("打开模组库", variant="ring", lamp=self.lamp)
        self.btnTopOpenModLib.clicked.connect(lambda: self.modManagerPanel.trigger_open_library_dir())
        a3_lay.addWidget(self.btnTopOpenModLib)

        self.btnTopRefreshMods = FoilButton("刷新", variant="ring", lamp=self.lamp)
        self.btnTopRefreshMods.clicked.connect(lambda: self.modManagerPanel.refresh_library())
        a3_lay.addWidget(self.btnTopRefreshMods)
        self.topActionsStack.addWidget(act3)

        lay.addWidget(self.topActionsStack)

        self.btnSettings = FoilButton("设置", variant="ring", lamp=self.lamp)
        self.btnSettings.setToolTip("自定义字体、字号、全息光效颜色、整体配色与动效")
        self.btnSettings.clicked.connect(self._on_open_settings)
        lay.addWidget(self.btnSettings)

        self.statusBadge = QLabel("加载中…")
        self.statusBadge.setObjectName("StatusPositiveBadge")
        self.statusBadge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        lay.addWidget(self.statusBadge, 0, Qt.AlignVCenter)

        return hero

    def _build_operator_sidebar(self) -> QFrame:
        card = FoilCard(self.lamp, show_crop_marks=True)
        card.setMinimumWidth(250)
        card.setMaximumWidth(360)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        sec1 = QLabel("干员与目标形态")
        sec1.setObjectName("SectionTitle")
        lay.addWidget(sec1)

        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.searchInput = QLineEdit()
        self.searchInput.setPlaceholderText("搜索干员名 / ID…")
        self.searchInput.setClearButtonEnabled(True)
        self.searchInput.textChanged.connect(self._refresh_char_list)
        search_row.addWidget(self.searchInput, 1)

        self.rarityFilter = QComboBox()
        self.rarityFilter.addItems(["全部", "6★", "5★", "4★", "≤3★"])
        self.rarityFilter.currentIndexChanged.connect(self._refresh_char_list)
        search_row.addWidget(self.rarityFilter)
        lay.addLayout(search_row)

        self.charList = QListWidget()
        self.charList.currentItemChanged.connect(self._on_char_selected)
        lay.addWidget(self.charList, 1)

        data_row = QHBoxLayout()
        data_row.setSpacing(6)
        self.btnSyncSkins = QPushButton("同步干员/皮肤")
        self.btnSyncSkins.setToolTip("在线拉取最新官方干员名册与全皮肤表（支持最新更新）")
        self.btnSyncSkins.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnSyncSkins.clicked.connect(self._on_sync_online)
        data_row.addWidget(self.btnSyncSkins, 1)

        self.btnPickChars = QPushButton("指定名册")
        self.btnPickChars.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnPickChars.clicked.connect(self._on_pick_characters_json)
        data_row.addWidget(self.btnPickChars)
        lay.addLayout(data_row)

        var_title = QLabel("替换形态")
        var_title.setObjectName("SectionTitle")
        lay.addWidget(var_title)

        var_row = QHBoxLayout()
        var_row.setSpacing(6)
        self.rbE1 = QRadioButton("精一")
        self.rbE2 = QRadioButton("精二")
        self.rbSkin = QRadioButton("皮肤")
        self.rbE2.setChecked(True)
        self.variantGroup = QButtonGroup(self)
        for rb in (self.rbE1, self.rbE2, self.rbSkin):
            self.variantGroup.addButton(rb)
            var_row.addWidget(rb)
            rb.toggled.connect(self._on_variant_changed)
        lay.addLayout(var_row)

        self.skinBox = QWidget()
        skin_lay = QVBoxLayout(self.skinBox)
        skin_lay.setContentsMargins(0, 2, 0, 0)
        skin_lay.setSpacing(6)

        self.skinCombo = QComboBox()
        self.skinCombo.currentIndexChanged.connect(self._on_skin_combo_changed)
        skin_lay.addWidget(self.skinCombo)

        self.skinIdInput = QLineEdit()
        self.skinIdInput.setPlaceholderText("皮肤后缀或ID，如 yun#10")
        self.skinIdInput.textChanged.connect(self._on_skin_input_changed)
        skin_lay.addWidget(self.skinIdInput)

        self.skinBox.setVisible(False)
        lay.addWidget(self.skinBox)

        return card

    def _build_illust_studio_page(self) -> QWidget:
        """Full dedicated Illustration Studio page (Left: spacious canvas/cropper | Right: 3-in-1 preview & manifest)."""
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left spacious editor card
        editor_card = FoilCard(self.lamp, show_crop_marks=True)
        e_lay = QVBoxLayout(editor_card)
        e_lay.setContentsMargins(14, 12, 14, 12)
        e_lay.setSpacing(8)

        hdr = QHBoxLayout()
        eyebrow = QLabel("PLATE 01 · ILLUSTRATION STUDIO")
        eyebrow.setObjectName("ChapterEyebrow")
        hdr.addWidget(eyebrow)
        hdr.addStretch(1)
        self.imgInfoLabel = QLabel("尚未导入立绘（可点顶部「选择立绘图片」或直接拖入下方画布）")
        self.imgInfoLabel.setObjectName("Muted")
        hdr.addWidget(self.imgInfoLabel)
        e_lay.addLayout(hdr)

        sub_tab_row = QHBoxLayout()
        sub_tab_row.setSpacing(8)
        self._illust_sub_btns: List[FoilButton] = []
        self._illust_sub_group = QButtonGroup(self)
        self._illust_sub_group.setExclusive(True)
        for idx, label in enumerate(("立绘画布 (illust)", "半身像裁剪 (1:2)", "头像裁剪 (1:1)")):
            btn = FoilButton(label, variant="slot", lamp=self.lamp)
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.clicked.connect(lambda _c=False, i=idx: self._switch_illust_subtab(i))
            self._illust_sub_group.addButton(btn)
            self._illust_sub_btns.append(btn)
            sub_tab_row.addWidget(btn)
        sub_tab_row.addStretch(1)
        e_lay.addLayout(sub_tab_row)

        sub_frame = QFrame()
        sub_frame.setObjectName("SubCard")
        sf_lay = QVBoxLayout(sub_frame)
        sf_lay.setContentsMargins(2, 2, 2, 2)
        self.illustTabs = QStackedWidget()
        self.illustTabs.addWidget(self._build_illust_tab())
        self.illustTabs.addWidget(self._build_portrait_tab())
        self.illustTabs.addWidget(self._build_avatar_tab())
        sf_lay.addWidget(self.illustTabs, 1)
        e_lay.addWidget(sub_frame, 1)

        # Right preview + Illustration Library / Manifest card
        side_card = FoilCard(self.lamp, show_crop_marks=True)
        side_card.setMinimumWidth(330)
        s_lay = QVBoxLayout(side_card)
        s_lay.setContentsMargins(14, 12, 14, 12)
        s_lay.setSpacing(9)

        p_title = QLabel("三合一成品实时预览")
        p_title.setObjectName("SectionTitle")
        s_lay.addWidget(p_title)

        p_hint = QLabel("取消勾选即保留游戏原版；点下方按钮可直接跳转裁剪或单独换图。")
        p_hint.setObjectName("Muted")
        p_hint.setWordWrap(True)
        s_lay.addWidget(p_hint)

        preview_frame = QFrame()
        preview_frame.setObjectName("SubCard")
        strip = QHBoxLayout(preview_frame)
        strip.setContentsMargins(10, 8, 10, 8)
        strip.setSpacing(10)

        # Mini card 1: Illust
        c1 = QVBoxLayout()
        c1.setSpacing(5)
        self.quickChkIllust = QCheckBox("立绘")
        self.quickChkIllust.setChecked(True)
        self.quickChkIllust.toggled.connect(self._on_quick_chk_illust)
        self.miniIllust = ImageDropPreview(placeholder="无")
        self.miniIllust.setMinimumSize(78, 104)
        self.miniIllust.setMaximumSize(110, 108)
        btnJumpIllust = QPushButton("调整画布")
        btnJumpIllust.setStyleSheet("padding: 4px 8px; font-size: 11px;")
        btnJumpIllust.clicked.connect(lambda: self._switch_illust_subtab(0))
        c1.addWidget(self.quickChkIllust, 0, Qt.AlignHCenter)
        c1.addWidget(self.miniIllust, 0, Qt.AlignHCenter)
        c1.addWidget(btnJumpIllust)
        strip.addLayout(c1, 1)

        # Mini card 2: Portrait
        c2 = QVBoxLayout()
        c2.setSpacing(5)
        self.quickChkPortrait = QCheckBox("半身像")
        self.quickChkPortrait.setChecked(True)
        self.quickChkPortrait.toggled.connect(self._on_quick_chk_portrait)
        self.miniPortrait = ImageDropPreview(placeholder="无")
        self.miniPortrait.setMinimumSize(58, 104)
        self.miniPortrait.setMaximumSize(110, 108)
        btnJumpPortrait = QPushButton("裁剪/换图")
        btnJumpPortrait.setStyleSheet("padding: 4px 8px; font-size: 11px;")
        btnJumpPortrait.clicked.connect(lambda: self._switch_illust_subtab(1))
        c2.addWidget(self.quickChkPortrait, 0, Qt.AlignHCenter)
        c2.addWidget(self.miniPortrait, 0, Qt.AlignHCenter)
        c2.addWidget(btnJumpPortrait)
        strip.addLayout(c2, 1)

        # Mini card 3: Avatar
        c3 = QVBoxLayout()
        c3.setSpacing(5)
        self.quickChkAvatar = QCheckBox("头像")
        self.quickChkAvatar.setChecked(True)
        self.quickChkAvatar.toggled.connect(self._on_quick_chk_avatar)
        self.miniAvatar = ImageDropPreview(placeholder="无")
        self.miniAvatar.setMinimumSize(78, 104)
        self.miniAvatar.setMaximumSize(110, 108)
        btnJumpAvatar = QPushButton("裁剪/换图")
        btnJumpAvatar.setStyleSheet("padding: 4px 8px; font-size: 11px;")
        btnJumpAvatar.clicked.connect(lambda: self._switch_illust_subtab(2))
        c3.addWidget(self.quickChkAvatar, 0, Qt.AlignHCenter)
        c3.addWidget(self.miniAvatar, 0, Qt.AlignHCenter)
        c3.addWidget(btnJumpAvatar)
        strip.addLayout(c3, 1)

        s_lay.addWidget(preview_frame)

        # Keep tab checkboxes synchronized
        self.chkIllust.toggled.connect(self._sync_quick_checks)
        self.chkPortrait.toggled.connect(self._sync_quick_checks)
        self.chkAvatar.toggled.connect(self._sync_quick_checks)

        # Lower right section: Switcher between Illustration Library Gallery & Export Manifest
        right_tab_row = QHBoxLayout()
        right_tab_row.setSpacing(8)
        self.btnRightGallery = FoilButton("立绘素材库", variant="slot", lamp=self.lamp)
        self.btnRightGallery.setCheckable(True)
        self.btnRightGallery.setChecked(True)
        self.btnRightGallery.clicked.connect(lambda: self._switch_right_lower_tab(0))

        self.btnRightManifest = FoilButton("导出文件清单", variant="slot", lamp=self.lamp)
        self.btnRightManifest.setCheckable(True)
        self.btnRightManifest.clicked.connect(lambda: self._switch_right_lower_tab(1))

        self._right_lower_group = QButtonGroup(self)
        self._right_lower_group.setExclusive(True)
        self._right_lower_group.addButton(self.btnRightGallery)
        self._right_lower_group.addButton(self.btnRightManifest)
        right_tab_row.addWidget(self.btnRightGallery)
        right_tab_row.addWidget(self.btnRightManifest)
        right_tab_row.addStretch(1)
        s_lay.addLayout(right_tab_row)

        self.rightLowerStack = QStackedWidget()
        self.illustGallery = IllustGalleryWidget(self.settings, parent=self)
        self.illustGallery.imageSelected.connect(self._on_gallery_image_selected)
        self.rightLowerStack.addWidget(self.illustGallery)

        self.manifestPreview = QTextEdit()
        self.manifestPreview.setReadOnly(True)
        self.manifestPreview.setStyleSheet(
            f'font-family: "{app_font_family()}", "Microsoft YaHei UI", "Segoe UI"; font-size: 12.5px;'
        )
        self.rightLowerStack.addWidget(self.manifestPreview)
        s_lay.addWidget(self.rightLowerStack, 1)

        splitter.addWidget(editor_card)
        splitter.addWidget(side_card)
        splitter.setSizes([720, 400])
        lay.addWidget(splitter, 1)
        return page

    def _build_illust_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(12)
        self.chkIllust = QCheckBox("导出立绘")
        self.chkIllust.setChecked(True)
        self.chkIllust.toggled.connect(self._refresh_export_preview)
        opt_row.addWidget(self.chkIllust)

        self.chkSquareFit = QCheckBox("适配正方形透明画布（推荐，防拉伸）")
        self.chkSquareFit.setChecked(self.settings.illust_square_fit)
        self.chkSquareFit.toggled.connect(self._on_illust_transform_changed)
        opt_row.addWidget(self.chkSquareFit)

        self.comboIllustSize = QComboBox()
        self.comboIllustSize.addItems(["2048×2048", "1024×1024"])
        if self.settings.illust_size == 1024:
            self.comboIllustSize.setCurrentIndex(1)
        self.comboIllustSize.currentIndexChanged.connect(self._on_illust_transform_changed)
        opt_row.addWidget(self.comboIllustSize)
        opt_row.addStretch(1)

        self.btnExtractAllIllust = QPushButton("导出全部形态")
        self.btnExtractAllIllust.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnExtractAllIllust.setToolTip(
            "一键导出当前干员的精一、精二及全部皮肤原版高清透明立绘 PNG"
        )
        self.btnExtractAllIllust.clicked.connect(self._on_extract_illust_all_forms)
        opt_row.addWidget(self.btnExtractAllIllust)

        self.btnExtractIllustAb = QPushButton("从 .ab 提取…")
        self.btnExtractIllustAb.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnExtractIllustAb.setToolTip("手动指定任意 chararts / skinpack .ab 文件提取高清立绘")
        self.btnExtractIllustAb.clicked.connect(self._on_extract_illust_from_ab)
        opt_row.addWidget(self.btnExtractIllustAb)

        self.btnOpenIllustExtractDir = QPushButton("原图目录")
        self.btnOpenIllustExtractDir.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnOpenIllustExtractDir.setToolTip("打开原版高清立绘导出目录，直接拖入 PS 改图")
        self.btnOpenIllustExtractDir.clicked.connect(self._on_open_illust_extract_dir)
        opt_row.addWidget(self.btnOpenIllustExtractDir)

        lay.addLayout(opt_row)

        self.illustPreview = ImageDropPreview(
            placeholder="将立绘图片拖拽到这里\n（支持 PNG / JPG / WEBP / BMP，或按 Ctrl+V 粘贴）"
        )
        self.illustPreview.fileDropped.connect(self._load_illust_from_path)
        self.illustPreview.clickedEmpty.connect(self._on_choose_illust)
        lay.addWidget(self.illustPreview, 1)

        self.transformBar = QWidget()
        grid = QGridLayout(self.transformBar)
        grid.setContentsMargins(0, 2, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)

        self.sliderScale = QSlider(Qt.Horizontal)
        self.sliderScale.setRange(30, 220)
        self.sliderScale.setValue(100)
        self.sliderScale.valueChanged.connect(self._on_illust_transform_changed)
        self.lblScaleVal = QLabel("100%")

        self.sliderOffsetX = QSlider(Qt.Horizontal)
        self.sliderOffsetX.setRange(-50, 50)
        self.sliderOffsetX.setValue(0)
        self.sliderOffsetX.valueChanged.connect(self._on_illust_transform_changed)
        self.lblOffsetXVal = QLabel("0%")

        self.sliderOffsetY = QSlider(Qt.Horizontal)
        self.sliderOffsetY.setRange(-50, 50)
        self.sliderOffsetY.setValue(0)
        self.sliderOffsetY.valueChanged.connect(self._on_illust_transform_changed)
        self.lblOffsetYVal = QLabel("0%")

        btnResetTrans = QPushButton("重置位置")
        btnResetTrans.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnResetTrans.clicked.connect(self._reset_illust_transform)

        grid.addWidget(QLabel("缩放"), 0, 0)
        grid.addWidget(self.sliderScale, 0, 1)
        grid.addWidget(self.lblScaleVal, 0, 2)
        grid.addWidget(btnResetTrans, 0, 3, 2, 1)
        grid.addWidget(QLabel("左右偏移"), 1, 0)
        grid.addWidget(self.sliderOffsetX, 1, 1)
        grid.addWidget(self.lblOffsetXVal, 1, 2)
        grid.addWidget(QLabel("上下偏移"), 2, 0)
        grid.addWidget(self.sliderOffsetY, 2, 1)
        grid.addWidget(self.lblOffsetYVal, 2, 2)

        lay.addWidget(self.transformBar)
        return tab

    def _build_portrait_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        opt = QHBoxLayout()
        opt.setSpacing(8)
        self.chkPortrait = QCheckBox("导出编队半身像")
        self.chkPortrait.setChecked(True)
        self.chkPortrait.toggled.connect(self._refresh_export_preview)
        opt.addWidget(self.chkPortrait)

        self.comboPortraitSize = QComboBox()
        self.comboPortraitSize.addItems(["180×360 (标准)", "360×720 (高清)"])
        if self.settings.portrait_width == 360:
            self.comboPortraitSize.setCurrentIndex(1)
        self.comboPortraitSize.currentIndexChanged.connect(self._refresh_portrait_thumb)
        opt.addWidget(self.comboPortraitSize)

        btnCustomP = QPushButton("单独选图…")
        btnCustomP.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnCustomP.clicked.connect(self._on_choose_custom_portrait)
        opt.addWidget(btnCustomP)

        self.btnResetPCustom = QPushButton("复用立绘")
        self.btnResetPCustom.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnResetPCustom.clicked.connect(self._on_reset_portrait_source)
        self.btnResetPCustom.setEnabled(False)
        opt.addWidget(self.btnResetPCustom)

        btnResetPCrop = QPushButton("智能重置框")
        btnResetPCrop.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnResetPCrop.clicked.connect(self._reset_portrait_crop)
        opt.addWidget(btnResetPCrop)
        opt.addStretch(1)
        lay.addLayout(opt)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.portraitCropper = InteractiveCropWidget(aspect_ratio=0.5)
        self.portraitCropper.cropChanged.connect(self._on_portrait_crop_changed)
        self.portraitCropper.fileDropped.connect(self._load_custom_portrait_from_path)
        body.addWidget(self.portraitCropper, 3)

        right_col = QVBoxLayout()
        right_col.addWidget(QLabel("实时效果 (1:2)"))
        self.portraitThumb = ImageDropPreview(placeholder="半身像预览")
        self.portraitThumb.setMinimumSize(170, 320)
        self.portraitThumb.setMaximumWidth(220)
        right_col.addWidget(self.portraitThumb, 1)
        tip = QLabel("拖动方框移动位置\n拖四角或滚轮调整大小")
        tip.setObjectName("Muted")
        tip.setAlignment(Qt.AlignCenter)
        right_col.addWidget(tip)
        body.addLayout(right_col, 1)

        lay.addLayout(body, 1)
        return tab

    def _build_avatar_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        opt = QHBoxLayout()
        opt.setSpacing(8)
        self.chkAvatar = QCheckBox("导出干员头像")
        self.chkAvatar.setChecked(True)
        self.chkAvatar.toggled.connect(self._refresh_export_preview)
        opt.addWidget(self.chkAvatar)

        self.comboAvatarSize = QComboBox()
        self.comboAvatarSize.addItems(["180×180 (标准)", "256×256 (高清)"])
        if self.settings.avatar_size == 256:
            self.comboAvatarSize.setCurrentIndex(1)
        self.comboAvatarSize.currentIndexChanged.connect(self._refresh_avatar_thumb)
        opt.addWidget(self.comboAvatarSize)

        btnCustomA = QPushButton("单独选图…")
        btnCustomA.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnCustomA.clicked.connect(self._on_choose_custom_avatar)
        opt.addWidget(btnCustomA)

        self.btnResetACustom = QPushButton("复用立绘")
        self.btnResetACustom.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnResetACustom.clicked.connect(self._on_reset_avatar_source)
        self.btnResetACustom.setEnabled(False)
        opt.addWidget(self.btnResetACustom)

        btnResetACrop = QPushButton("智能重置框")
        btnResetACrop.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnResetACrop.clicked.connect(self._reset_avatar_crop)
        opt.addWidget(btnResetACrop)
        opt.addStretch(1)
        lay.addLayout(opt)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.avatarCropper = InteractiveCropWidget(aspect_ratio=1.0)
        self.avatarCropper.cropChanged.connect(self._on_avatar_crop_changed)
        self.avatarCropper.fileDropped.connect(self._load_custom_avatar_from_path)
        body.addWidget(self.avatarCropper, 3)

        right_col = QVBoxLayout()
        right_col.addWidget(QLabel("实时效果 (1:1)"))
        self.avatarThumb = ImageDropPreview(placeholder="头像预览")
        self.avatarThumb.setMinimumSize(180, 180)
        self.avatarThumb.setMaximumSize(220, 220)
        right_col.addWidget(self.avatarThumb)
        right_col.addStretch(1)
        tip = QLabel("拖动方框移动位置\n拖四角或滚轮调整大小")
        tip.setObjectName("Muted")
        tip.setAlignment(Qt.AlignCenter)
        right_col.addWidget(tip)
        body.addLayout(right_col, 1)

        lay.addLayout(body, 1)
        return tab

    def _build_footer_bar(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("FooterBar")
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(10)

        lay.addWidget(QLabel("Mod 名称"))
        self.modNameInput = QLineEdit()
        self.modNameInput.setPlaceholderText("自动命名")
        self.modNameInput.setMinimumWidth(140)
        self.modNameInput.setMaximumWidth(210)
        self.modNameInput.textEdited.connect(self._on_mod_name_edited)
        lay.addWidget(self.modNameInput)

        btnAutoName = QPushButton("自动")
        btnAutoName.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnAutoName.clicked.connect(self._reset_mod_name)
        lay.addWidget(btnAutoName)

        lay.addSpacing(4)
        lay.addWidget(QLabel("输出目录"))
        self.outDirInput = QLineEdit(self.settings.output_dir)
        self.outDirInput.setMinimumWidth(180)
        self.outDirInput.textChanged.connect(self._on_out_dir_changed)
        lay.addWidget(self.outDirInput, 1)

        btnBrowseOut = QPushButton("浏览…")
        btnBrowseOut.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnBrowseOut.clicked.connect(self._on_browse_output)
        lay.addWidget(btnBrowseOut)

        btnOpenOut = QPushButton("打开")
        btnOpenOut.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        btnOpenOut.clicked.connect(self._on_open_output_dir)
        lay.addWidget(btnOpenOut)

        self.chkExportZip = QCheckBox("ZIP")
        self.chkExportZip.setChecked(self.settings.export_zip)
        self.chkExportZip.toggled.connect(self._save_export_prefs)
        lay.addWidget(self.chkExportZip)

        self.chkExportFolder = QCheckBox("文件夹")
        self.chkExportFolder.setChecked(self.settings.export_folder)
        self.chkExportFolder.toggled.connect(self._save_export_prefs)
        lay.addWidget(self.chkExportFolder)

        self.chkInstallLib = QCheckBox("直装模组库")
        self.chkInstallLib.setToolTip("导出时自动装入「模组管理」的当前分类目录，进游戏按 F10 即可热刷新生效")
        self.chkInstallLib.setChecked(self.settings.install_to_library)
        self.chkInstallLib.toggled.connect(self._save_export_prefs)
        lay.addWidget(self.chkInstallLib)

        self.btnAddQueue = FoilButton("+ 加入队列", variant="ring", lamp=self.lamp)
        self.btnAddQueue.setToolTip("把当前形态加入多形态合并打包队列（例如将精一+精二合并到一个 ZIP）")
        self.btnAddQueue.clicked.connect(self._on_add_to_queue)
        lay.addWidget(self.btnAddQueue)

        self.btnManageQueue = QPushButton("队列 (0)")
        self.btnManageQueue.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btnManageQueue.clicked.connect(self._on_open_queue_dialog)
        lay.addWidget(self.btnManageQueue)

        self.btnExport = FoilButton("一键打包导出 Mod  →", variant="light", lamp=self.lamp)
        self.btnExport.clicked.connect(self._on_export_clicked)
        lay.addWidget(self.btnExport)

        return footer

    def _bind_shortcuts(self) -> None:
        paste_sc = QShortcut(QKeySequence.Paste, self)
        paste_sc.activated.connect(self._on_paste_clipboard)

    def _setup_global_hotkey(self) -> None:
        self._global_hotkey: Optional[GlobalHotkeyManager] = None
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            return
        app = QApplication.instance()
        if app is None:
            return
        self._global_hotkey = GlobalHotkeyManager(app, parent=self)
        self._global_hotkey.triggered.connect(self._on_global_panic_hotkey)
        self._apply_global_hotkey()

    def _apply_global_hotkey(self) -> None:
        if self._global_hotkey is None:
            return
        ok, msg = self._global_hotkey.register(
            self.settings.panic_hotkey, enabled=self.settings.panic_hotkey_enabled
        )
        if not ok and hasattr(self, "modManagerPanel"):
            self.modManagerPanel.summaryLabel.setText(f"热键提示：{msg}")

    def _on_global_panic_hotkey(self) -> None:
        if hasattr(self, "modManagerPanel"):
            self.modManagerPanel.toggle_privacy_shield()

    def _on_panic_state_changed(self, hidden: bool, _count: int) -> None:
        if not hasattr(self, "statusBadge"):
            return
        if hidden:
            self.statusBadge.setText(f"隐私遮罩已开启 · 按 {self.settings.panic_hotkey} 恢复")
        else:
            c = len(self.store.characters)
            if c > 0:
                skin_note = f" · 皮肤 {self.store.skin_count} 套" if self.store.skin_count > 0 else ""
                self.statusBadge.setText(f"干员 {c}{skin_note}")
            else:
                self.statusBadge.setText("未加载干员表")

    def _on_open_settings(self) -> None:
        dlg = SettingsDialog(
            settings=self.settings,
            apply_callback=self.apply_appearance_settings,
            lamp=self.lamp,
            parent=self,
        )
        dlg.exec_()

    def apply_appearance_settings(self) -> None:
        """Apply font, font size, UI palette, optical foil color/intensity, and motion live."""
        s = self.settings
        set_active_ui_palette(s.ui_theme)
        set_foil_style(
            preset=s.foil_preset,
            custom_hex=s.foil_custom_color,
            intensity_pct=s.foil_intensity,
            show_crop_marks=s.show_crop_marks,
        )
        app = QApplication.instance()
        fam = activate_font(
            font_key=s.font_key,
            custom_font_path=s.custom_font_path,
            font_size_px=s.font_size,
            app=app,
        )
        if app is not None:
            app.setStyleSheet(
                build_diffraction_qss(
                    font_family=fam,
                    font_size_px=s.font_size,
                    theme_key=s.ui_theme,
                )
            )
        self.lamp.set_animation_options(fps=s.animation_fps, ambient_orbit=s.ambient_orbit)
        if hasattr(self, "brandTitle"):
            self.brandTitle.refresh_metrics()
        if hasattr(self, "manifestPreview"):
            safe_fam = fam.replace('"', "")
            self.manifestPreview.setStyleSheet(
                f'font-family: "{safe_fam}", "Microsoft YaHei UI", "Segoe UI"; '
                f'font-size: {max(11, s.font_size - 1)}px;'
            )
        # Trigger geometry/paint refresh on all foil buttons & custom canvas views
        for btn in self.findChildren(FoilButton):
            btn.updateGeometry()
            btn.update()
        for w in (
            getattr(self, "illustPreview", None),
            getattr(self, "portraitCropper", None),
            getattr(self, "avatarCropper", None),
            getattr(self, "portraitThumb", None),
            getattr(self, "avatarThumb", None),
            getattr(self, "miniIllust", None),
            getattr(self, "miniPortrait", None),
            getattr(self, "miniAvatar", None),
        ):
            if w is not None:
                w.update()
        if hasattr(self, "spinePanel"):
            self.spinePanel.assembledView.update()
            self.spinePanel.atlasView.update()
        if hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.assembledView.update()
            self.dynIllustPanel.atlasView.update()
        if hasattr(self, "modManagerPanel"):
            self.modManagerPanel.refresh_theme_colors()
        self.lamp.refresh_all()
        self.update()

    def _switch_illust_subtab(self, idx: int) -> None:
        self.illustTabs.setCurrentIndex(idx)
        for i, btn in enumerate(self._illust_sub_btns):
            btn.blockSignals(True)
            btn.setChecked(i == idx)
            btn.blockSignals(False)

    def _switch_right_lower_tab(self, idx: int) -> None:
        self.rightLowerStack.setCurrentIndex(idx)
        self.btnRightGallery.blockSignals(True)
        self.btnRightManifest.blockSignals(True)
        self.btnRightGallery.setChecked(idx == 0)
        self.btnRightManifest.setChecked(idx == 1)
        self.btnRightGallery.blockSignals(False)
        self.btnRightManifest.blockSignals(False)

    def _on_gallery_image_selected(self, path: str, auto_search: bool) -> None:
        """Load clicked gallery image into the center editor and optionally auto-search operator."""
        self._load_illust_from_path(path)
        if auto_search:
            self._auto_search_operator_by_filename(path)

    def _auto_search_operator_by_filename(self, path_or_name: str) -> None:
        """Fill left operator search bar from image filename and auto-select the best match."""
        query, matched = self.store.infer_operator_query_from_filename(path_or_name)
        if not query:
            return

        # If matched operator would be hidden by an active rarity filter, reset filter to "全部"
        if matched is not None and self.rarityFilter.currentIndex() != 0:
            r_idx = self.rarityFilter.currentIndex()
            hidden = (
                (r_idx == 1 and matched.rarity != 6)
                or (r_idx == 2 and matched.rarity != 5)
                or (r_idx == 3 and matched.rarity != 4)
                or (r_idx == 4 and matched.rarity > 3)
            )
            if hidden:
                self.rarityFilter.blockSignals(True)
                self.rarityFilter.setCurrentIndex(0)
                self.rarityFilter.blockSignals(False)

        # Update left search input (triggers _refresh_char_list)
        if self.searchInput.text() != query:
            self.searchInput.setText(query)
        else:
            self._refresh_char_list()

        # Select the exact matched operator row (or first matching item in filtered list)
        if self.charList.count() > 0:
            target_row = 0
            if matched is not None:
                for row in range(self.charList.count()):
                    it = self.charList.item(row)
                    if it and it.data(Qt.UserRole) == matched.char_id:
                        target_row = row
                        break
            self.charList.setCurrentRow(target_row)

    def closeEvent(self, event) -> None:
        if getattr(self, "_global_hotkey", None) is not None:
            self._global_hotkey.unregister()
        if hasattr(self, "modManagerPanel"):
            self.modManagerPanel.shutdown_privacy_shield()
        if hasattr(self, "illustGallery"):
            self.illustGallery.shutdown()
        if hasattr(self, "voiceArchivePanel"):
            self.voiceArchivePanel.shutdown()
        if hasattr(self, "homeUiPanel"):
            self.homeUiPanel.shutdown()
        if hasattr(self, "operatorKitPanel"):
            self.operatorKitPanel.shutdown()
        if hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.shutdown()
        if hasattr(self, "assetHubPanel"):
            self.assetHubPanel.shutdown()
        super().closeEvent(event)

    def _open_studio_dropdown(self) -> None:
        # Keep checked visual state synced with active workspace
        cur = self.workspaceStack.currentIndex()
        self.btnStudioMenu.setChecked(cur in (0, 1, 2, 3, 4, 5))
        for s_idx, act in self._studio_actions.items():
            act.setChecked(s_idx == cur)
        pos = self.btnStudioMenu.mapToGlobal(self.btnStudioMenu.rect().bottomLeft())
        self.studioMenu.exec_(pos)

    def _switch_workspace(self, idx: int) -> None:
        self.workspaceStack.setCurrentIndex(idx)
        self.topActionsStack.setCurrentIndex(idx)

        in_studio = idx in (0, 1, 2, 3, 4, 5)
        if in_studio:
            self._active_studio_idx = idx
            for s_idx, short_name, _menu_title in self._studio_entries:
                if s_idx == idx:
                    self.btnStudioMenu.setText(f"{short_name} ▼")
                    break
        self.btnStudioMenu.setChecked(in_studio)
        self.btnModeAssetHub.setChecked(idx == 6)
        self.btnModeMods.setChecked(idx == 7)

        # Show left Operator Sidebar only on operator-scoped studios (0, 1, 2, 4, 5)
        if hasattr(self, "operatorSidebar"):
            self.operatorSidebar.setVisible(idx in (0, 1, 2, 4, 5))
        # Show bottom Export Footer Bar on all 6 creation studios (0..5)
        if hasattr(self, "footerBar"):
            self.footerBar.setVisible(in_studio)
        # Queue controls apply to operator form bundling (pages 0, 1, 2)
        show_queue = idx in (0, 1, 2)
        if hasattr(self, "btnAddQueue"):
            self.btnAddQueue.setVisible(show_queue)
        if hasattr(self, "btnManageQueue"):
            self.btnManageQueue.setVisible(show_queue)

        if idx == 7 and hasattr(self, "modManagerPanel"):
            self.modManagerPanel.refresh_library()
        elif idx == 6 and hasattr(self, "assetHubPanel"):
            self.assetHubPanel.ensure_loaded()
        elif idx == 5 and hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.refresh_target_labels()
            self._update_auto_mod_name()
        elif idx == 4 and hasattr(self, "operatorKitPanel"):
            self.operatorKitPanel.refresh_target_operator()
            self._update_auto_mod_name()
        elif idx == 3 and hasattr(self, "homeUiPanel"):
            self.homeUiPanel.ensure_loaded()
            self._update_auto_mod_name()
        elif in_studio:
            self._update_auto_mod_name()

    def _on_home_ui_changed(self) -> None:
        if self.workspaceStack.currentIndex() == 3:
            self._update_auto_mod_name()

    def _on_operator_kit_changed(self) -> None:
        if self.workspaceStack.currentIndex() == 4:
            self._update_auto_mod_name()

    def _on_dyn_illust_changed(self) -> None:
        if self.workspaceStack.currentIndex() == 5:
            self._update_auto_mod_name()

    def _on_dyn_extract_busy(self, busy: bool) -> None:
        self.btnTopExtractDyn.setEnabled(not busy)
        self.btnTopExtractDynAb.setEnabled(not busy)
        self.btnTopExtractDyn.setText("提取中…" if busy else "提取动态立绘")

    def _on_voice_archive_changed(self) -> None:
        self._update_auto_mod_name()
        self._refresh_export_preview()

    def _on_spine_extract_busy(self, busy: bool) -> None:
        self.btnTopExtractGame.setEnabled(not busy)
        self.btnTopExtractAb.setEnabled(not busy)
        self.btnTopExtractGame.setText("正在提取…" if busy else "提取原版小人")

    def _on_voice_extract_busy(self, busy: bool, status_text: str) -> None:
        self.btnTopExtractText.setEnabled(not busy)
        self.btnTopExtractVoice.setEnabled(not busy)
        if busy and status_text:
            self.btnTopExtractText.setText("提取中…")
        else:
            self.btnTopExtractText.setText("提取档案/文案")

    # ------------------------------------------------------------------
    # Data Loading & Operator / Skin Selection
    # ------------------------------------------------------------------

    def _load_initial_data(self) -> None:
        count, _msg = self.store.load_characters(self.settings.characters_json_path)
        skin_count = self.store.load_skins_cache()
        if count > 0:
            skin_note = f" · 皮肤 {skin_count} 套" if skin_count > 0 else " · 未同步皮肤"
            self.statusBadge.setText(f"干员 {count}{skin_note}")
        else:
            self.statusBadge.setText("未加载干员表")

        self._refresh_char_list()
        if self.charList.count() > 0:
            self.charList.setCurrentRow(0)
        self._refresh_export_preview()

    def _refresh_char_list(self) -> None:
        query = self.searchInput.text().strip()
        rarity_idx = self.rarityFilter.currentIndex()
        prev_id = self._current_char.char_id if self._current_char else ""

        self.charList.blockSignals(True)
        self.charList.clear()
        select_row = -1

        for ch in self.store.characters:
            if rarity_idx == 1 and ch.rarity != 6:
                continue
            elif rarity_idx == 2 and ch.rarity != 5:
                continue
            elif rarity_idx == 3 and ch.rarity != 4:
                continue
            elif rarity_idx == 4 and ch.rarity > 3:
                continue
            if not ch.matches(query):
                continue

            label = f"{ch.rarity_stars} {ch.name} · {ch.profession_cn}  ({ch.char_id})"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, ch.char_id)
            self.charList.addItem(item)
            if ch.char_id == prev_id:
                select_row = self.charList.count() - 1

        self.charList.blockSignals(False)
        if select_row >= 0:
            self.charList.setCurrentRow(select_row)
        elif self.charList.count() > 0 and self._current_char is None:
            self.charList.setCurrentRow(0)

    def _on_char_selected(self, current: Optional[QListWidgetItem], _prev) -> None:
        if current is None:
            return
        cid = current.data(Qt.UserRole)
        ch = self.store.get_by_id(cid)
        if ch is None:
            return
        self._current_char = ch
        self._populate_skin_combo(ch)
        self._update_auto_mod_name()
        self.spinePanel.refresh_target_labels()
        self.voiceArchivePanel.refresh_target_labels()
        if hasattr(self, "operatorKitPanel"):
            self.operatorKitPanel.refresh_target_operator()
        if hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.refresh_target_labels()
        self._refresh_export_preview()

    def _populate_skin_combo(self, ch: CharacterInfo) -> None:
        self._updating_ui = True
        self.skinCombo.clear()
        if ch.skins:
            for sk in ch.skins:
                self.skinCombo.addItem(sk.display_text, (sk.skin_key, sk.skin_name))
            self.skinCombo.addItem("— 手动输入其他皮肤 ID —", ("", ""))
            first_key, _ = self.skinCombo.itemData(0)
            self.skinIdInput.setText(first_key)
        else:
            self.skinCombo.addItem("（尚未同步皮肤表，可点上方同步或手填）", ("", ""))
            self.skinIdInput.clear()
        self._updating_ui = False

    def _on_variant_changed(self) -> None:
        self.skinBox.setVisible(self.rbSkin.isChecked())
        self._update_auto_mod_name()
        self.spinePanel.refresh_target_labels()
        self.voiceArchivePanel.refresh_target_labels()
        if hasattr(self, "operatorKitPanel"):
            self.operatorKitPanel.refresh_target_operator()
        if hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.refresh_target_labels()
        self._refresh_export_preview()

    def _on_skin_combo_changed(self, idx: int) -> None:
        if self._updating_ui or idx < 0:
            return
        data = self.skinCombo.itemData(idx)
        if data and data[0]:
            self._updating_ui = True
            self.skinIdInput.setText(data[0])
            self._updating_ui = False
        self._update_auto_mod_name()
        self.spinePanel.refresh_target_labels()
        self.voiceArchivePanel.refresh_target_labels()
        if hasattr(self, "operatorKitPanel"):
            self.operatorKitPanel.refresh_target_operator()
        if hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.refresh_target_labels()
        self._refresh_export_preview()

    def _on_skin_input_changed(self) -> None:
        if self._updating_ui:
            return
        self._update_auto_mod_name()
        self.spinePanel.refresh_target_labels()
        self.voiceArchivePanel.refresh_target_labels()
        if hasattr(self, "operatorKitPanel"):
            self.operatorKitPanel.refresh_target_operator()
        if hasattr(self, "dynIllustPanel"):
            self.dynIllustPanel.refresh_target_labels()
        self._refresh_export_preview()

    def _on_pick_characters_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 MODLAB 的 characters.json",
            self.settings.characters_json_path or "",
            "JSON 文件 (*.json)",
        )
        if not path:
            return
        self.settings.characters_json_path = path
        self.settings.save()
        count, msg = self.store.load_characters(path)
        self._refresh_char_list()
        if self.charList.count() > 0:
            self.charList.setCurrentRow(0)
        self.statusBadge.setText(f"干员 {count} · 皮肤 {self.store.skin_count} 套")
        QMessageBox.information(self, "名册已加载", msg)

    def _on_sync_online(self) -> None:
        if self._sync_worker is not None and self._sync_worker.isRunning():
            return
        self.btnSyncSkins.setEnabled(False)
        self.btnSyncSkins.setText("同步中…")
        self._sync_worker = OnlineSyncWorker(
            self.store, include_chars=True
        )
        self._sync_worker.finishedSignal.connect(self._on_sync_done)
        self._sync_worker.start()

    def _on_sync_done(self, ok: bool, msg: str) -> None:
        self.btnSyncSkins.setEnabled(True)
        self.btnSyncSkins.setText("同步干员/皮肤")
        if ok:
            from app.gamedata import CHAR_TABLE_LOCAL

            if CHAR_TABLE_LOCAL.is_file():
                self.settings.characters_json_path = str(CHAR_TABLE_LOCAL)
                self.settings.save()
            self.statusBadge.setText(
                f"干员 {len(self.store.characters)} · 皮肤 {self.store.skin_count} 套"
            )
            self._refresh_char_list()
            if self._current_char:
                self._populate_skin_combo(self._current_char)
            self._update_auto_mod_name()
            self.spinePanel.refresh_target_labels()
            self._refresh_export_preview()
            QMessageBox.information(self, "同步完成", msg)
        else:
            QMessageBox.warning(self, "同步失败", msg)

    # ------------------------------------------------------------------
    # Image Loading, Transform & Cropping
    # ------------------------------------------------------------------

    def _on_choose_illust(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择立绘图片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self._load_illust_from_path(path)

    # ------------------------------------------------------------------
    # Original HD Illustration Extraction (from local Arknights .ab)
    # ------------------------------------------------------------------

    def _build_skin_name_map_for_current(self) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        if self._current_char is not None:
            for sk in self._current_char.skins:
                if sk.skin_key and sk.skin_name:
                    mapping[sk.skin_key.lower()] = sk.skin_name
        return mapping

    def _ensure_game_root_for_illust(self) -> Optional[str]:
        groot = (self.settings.game_root or "").strip()
        if groot and (Path(groot) / "Arknights_Data").is_dir():
            return groot
        folder = QFileDialog.getExistingDirectory(
            self,
            "请选择明日方舟 PC 游戏目录（包含 Arknights_Data 文件夹）",
            groot or "",
        )
        if not folder:
            return None
        if not (Path(folder) / "Arknights_Data").is_dir():
            QMessageBox.warning(
                self,
                "目录不正确",
                "所选目录内未找到 Arknights_Data 文件夹，请选择明日方舟主程序所在目录。",
            )
            return None
        self.settings.game_root = folder
        self.settings.save()
        if hasattr(self, "spinePanel"):
            self.spinePanel.gameRootInput.setText(folder)
        return folder

    def _set_illust_extract_busy(self, busy: bool, label: str = "") -> None:
        self.btnTopExtractIllust.setEnabled(not busy)
        self.btnExtractAllIllust.setEnabled(not busy)
        self.btnExtractIllustAb.setEnabled(not busy)
        self.btnTopExtractIllust.setText(label if (busy and label) else "提取原版立绘")

    def _start_illust_extract(
        self,
        *,
        all_forms: bool = False,
        custom_ab_path: Optional[str] = None,
    ) -> None:
        if self._illust_extract_worker is not None and self._illust_extract_worker.isRunning():
            return
        ok, dep_msg = check_ab_dependencies()
        if not ok:
            QMessageBox.warning(self, "缺少依赖", dep_msg)
            return

        spec = self._build_current_spec()
        if spec is None:
            QMessageBox.warning(self, "未选择干员", "请先在左侧选择目标干员。")
            return
        if not all_forms and not custom_ab_path and spec.variant == "skin" and not spec.resolved_skin_key:
            QMessageBox.warning(self, "未选择皮肤", "请先在左侧选择要提取的皮肤或填写皮肤 ID。")
            return

        game_root = ""
        if not custom_ab_path:
            resolved_root = self._ensure_game_root_for_illust()
            if not resolved_root:
                return
            game_root = resolved_root

        save_root = self.settings.illust_extract_dir
        Path(save_root).mkdir(parents=True, exist_ok=True)
        self._set_illust_extract_busy(True, "正在提取…")
        self.imgInfoLabel.setText(
            f"正在提取「{spec.char_name}」原版高清立绘…"
            if all_forms
            else f"正在提取「{spec.display_label}」原版高清立绘…"
        )

        self._illust_extract_worker = IllustExtractWorker(
            game_root=game_root,
            spec=spec,
            save_root=save_root,
            all_forms=all_forms,
            custom_ab_path=custom_ab_path,
            skin_name_map=self._build_skin_name_map_for_current(),
        )
        self._illust_extract_worker.finishedSignal.connect(self._on_illust_extract_done)
        self._illust_extract_worker.start()

    def _on_extract_illust_single(self) -> None:
        self._start_illust_extract(all_forms=False, custom_ab_path=None)

    def _on_extract_illust_all_forms(self) -> None:
        self._start_illust_extract(all_forms=True, custom_ab_path=None)

    def _on_extract_illust_from_ab(self) -> None:
        start_dir = ""
        if self.settings.game_root:
            cand = Path(self.settings.game_root) / "Arknights_Data" / "StreamingAssets" / "AB" / "Windows" / "chararts"
            if cand.is_dir():
                start_dir = str(cand)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择立绘 .ab 文件（chararts 或 skinpack）",
            start_dir,
            "AssetBundle (*.ab);;所有文件 (*.*)",
        )
        if path:
            self._start_illust_extract(all_forms=False, custom_ab_path=path)

    def _on_illust_extract_done(self, result: Optional[ExtractedIllustResult], err: str) -> None:
        self._set_illust_extract_busy(False)
        if err or result is None:
            self.imgInfoLabel.setText("原版立绘提取失败")
            QMessageBox.warning(self, "提取失败", err or "未知错误")
            return

        self._last_extracted_illust_dir = result.saved_dir
        self._last_extracted_illust_file = result.saved_files[0] if result.saved_files else None

        # Load primary extracted HD PNG right into the canvas for instant inspection
        if result.primary_asset is not None:
            lbl = (
                self._last_extracted_illust_file.name
                if self._last_extracted_illust_file is not None
                else f"原版_{result.primary_asset.key}.png"
            )
            self._set_illust_image(result.primary_asset.image, lbl)

        # If the user's right-panel gallery is watching this folder, refresh thumbnails
        if (
            hasattr(self, "illustGallery")
            and self.settings.illust_library_dir
            and result.saved_dir is not None
        ):
            try:
                lib_p = Path(self.settings.illust_library_dir).resolve()
                saved_p = result.saved_dir.resolve()
                if lib_p == saved_p or lib_p in saved_p.parents:
                    self.illustGallery.refresh_gallery()
            except Exception:
                pass

        lines = []
        for asset, fp in zip(result.assets, result.saved_files):
            w, h = asset.image.size
            alpha_tag = "（已自动合并透明通道）" if asset.merged_alpha else "（原生透明通道）"
            lines.append(f"• {fp.name}  [{w}×{h}] {alpha_tag}")
        shown_lines = "\n".join(lines[:10])
        if len(lines) > 10:
            shown_lines += f"\n…等共 {len(lines)} 张高清立绘"

        box = QMessageBox(self)
        box.setWindowTitle("原版高清立绘导出成功")
        box.setIcon(QMessageBox.Information)
        box.setText(
            f"已导出 {len(result.saved_files)} 张原版无损高清透明立绘 PNG（未做缩放或裁切，可直接进 PS 改图）：\n\n"
            f"{shown_lines}\n\n"
            f"保存目录：{result.saved_dir}"
        )
        btn_open = box.addButton("打开并定位文件", QMessageBox.AcceptRole)
        box.addButton("留在这里", QMessageBox.RejectRole)
        box.exec_()
        if box.clickedButton() == btn_open:
            self._on_open_illust_extract_dir()

    def _on_open_illust_extract_dir(self) -> None:
        if (
            self._last_extracted_illust_file is not None
            and self._last_extracted_illust_file.is_file()
            and os.name == "nt"
        ):
            try:
                subprocess.Popen(
                    ["explorer", f"/select,{str(self._last_extracted_illust_file)}"]
                )
                return
            except Exception:
                pass
        target = self._last_extracted_illust_dir or Path(self.settings.illust_extract_dir)
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))

    def _load_illust_from_path(self, path: str) -> None:
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.critical(self, "读取图片失败", f"无法打开图片：\n{exc}")
            return
        self._set_illust_image(img, Path(path).name)

    def _on_paste_clipboard(self) -> None:
        cb = QApplication.clipboard()
        if cb is None:
            return
        mime = cb.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    p = Path(url.toLocalFile())
                    if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                        self._load_illust_from_path(str(p))
                        return
        qimg = cb.image()
        if qimg.isNull():
            QMessageBox.information(self, "剪贴板为空", "剪贴板里没有图片或图片文件路径。")
            return
        qimg = qimg.convertToFormat(qimg.Format_RGBA8888)
        ptr = qimg.bits()
        ptr.setsize(qimg.byteCount())
        pil_img = Image.frombuffer(
            "RGBA", (qimg.width(), qimg.height()), bytes(ptr), "raw", "RGBA", 0, 1
        ).copy()
        self._set_illust_image(pil_img, "剪贴板图片")

    def _set_illust_image(self, img: Image.Image, label: str) -> None:
        self._illust_img = img
        self._illust_label = label
        self.imgInfoLabel.setText(f"{label}  ({img.width}×{img.height})")

        self._reset_illust_transform(refresh=False)

        if self._portrait_custom_img is None:
            self._portrait_crop = smart_crop_for_subject(img, 0.5, mode="portrait")
            self.portraitCropper.set_image(img, self._portrait_crop)
        if self._avatar_custom_img is None:
            self._avatar_crop = smart_crop_for_subject(img, 1.0, mode="avatar")
            self.avatarCropper.set_image(img, self._avatar_crop)

        self._refresh_illust_preview()
        self._refresh_portrait_thumb()
        self._refresh_avatar_thumb()
        self._refresh_export_preview()

    def _on_clear_images(self) -> None:
        self._illust_img = None
        self._illust_label = ""
        self._portrait_custom_img = None
        self._avatar_custom_img = None
        self.btnResetPCustom.setEnabled(False)
        self.btnResetACustom.setEnabled(False)
        self.imgInfoLabel.setText("尚未导入立绘")
        self.illustPreview.set_pil_image(None)
        self.portraitCropper.set_image(None)
        self.avatarCropper.set_image(None)
        self.portraitThumb.set_pil_image(None)
        self.avatarThumb.set_pil_image(None)
        self.miniIllust.set_pil_image(None)
        self.miniPortrait.set_pil_image(None)
        self.miniAvatar.set_pil_image(None)
        self._refresh_export_preview()

    def _current_illust_transform(self, preview: bool = False) -> IllustTransform:
        canvas_size = 1024 if self.comboIllustSize.currentIndex() == 1 else 2048
        if preview:
            canvas_size = 768
        return IllustTransform(
            square_fit=self.chkSquareFit.isChecked(),
            canvas_size=canvas_size,
            scale=self.sliderScale.value() / 100.0,
            offset_x=self.sliderOffsetX.value() / 100.0,
            offset_y=self.sliderOffsetY.value() / 100.0,
        )

    def _reset_illust_transform(self, refresh: bool = True) -> None:
        for slider, val in (
            (self.sliderScale, 100),
            (self.sliderOffsetX, 0),
            (self.sliderOffsetY, 0),
        ):
            slider.blockSignals(True)
            slider.setValue(val)
            slider.blockSignals(False)
        self.lblScaleVal.setText("100%")
        self.lblOffsetXVal.setText("0%")
        self.lblOffsetYVal.setText("0%")
        if refresh:
            self._refresh_illust_preview()

    def _on_illust_transform_changed(self) -> None:
        self.lblScaleVal.setText(f"{self.sliderScale.value()}%")
        self.lblOffsetXVal.setText(f"{self.sliderOffsetX.value()}%")
        self.lblOffsetYVal.setText(f"{self.sliderOffsetY.value()}%")
        self.transformBar.setEnabled(self.chkSquareFit.isChecked())
        self.comboIllustSize.setEnabled(self.chkSquareFit.isChecked())
        self.settings.illust_square_fit = self.chkSquareFit.isChecked()
        self.settings.illust_size = 1024 if self.comboIllustSize.currentIndex() == 1 else 2048
        self.settings.save()
        self._refresh_illust_preview()

    def _refresh_illust_preview(self) -> None:
        if self._illust_img is None:
            self.illustPreview.set_pil_image(None)
            self.miniIllust.set_pil_image(None)
            return
        trans = self._current_illust_transform(preview=True)
        rendered = render_illustration(self._illust_img, trans)
        self.illustPreview.set_pil_image(rendered, show_square_frame=trans.square_fit)
        self.miniIllust.set_pil_image(
            rendered if self.chkIllust.isChecked() else None,
            show_square_frame=trans.square_fit,
        )

    # Portrait crop handlers
    def _on_choose_custom_portrait(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择自定义半身像图片", "", "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self._load_custom_portrait_from_path(path)

    def _load_custom_portrait_from_path(self, path: str) -> None:
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.critical(self, "读取图片失败", str(exc))
            return
        self._portrait_custom_img = img
        self.btnResetPCustom.setEnabled(True)
        self._portrait_crop = default_crop_for_aspect(
            img.width, img.height, 0.5, vertical_bias=0.0, fill_ratio=1.0
        )
        self.portraitCropper.set_image(img, self._portrait_crop)
        self._refresh_portrait_thumb()
        self._refresh_export_preview()

    def _on_reset_portrait_source(self) -> None:
        self._portrait_custom_img = None
        self.btnResetPCustom.setEnabled(False)
        if self._illust_img is not None:
            self._reset_portrait_crop()
        else:
            self.portraitCropper.set_image(None)
            self.portraitThumb.set_pil_image(None)
            self.miniPortrait.set_pil_image(None)
        self._refresh_export_preview()

    def _reset_portrait_crop(self) -> None:
        src = self._portrait_custom_img or self._illust_img
        if src is None:
            return
        if self._portrait_custom_img is not None:
            self._portrait_crop = default_crop_for_aspect(
                src.width, src.height, 0.5, vertical_bias=0.0, fill_ratio=1.0
            )
        else:
            self._portrait_crop = smart_crop_for_subject(src, 0.5, mode="portrait")
        self.portraitCropper.set_image(src, self._portrait_crop)
        self._refresh_portrait_thumb()

    def _on_portrait_crop_changed(self, crop: NormCropRect) -> None:
        self._portrait_crop = crop
        self._refresh_portrait_thumb()

    def _portrait_target_size(self) -> tuple[int, int]:
        return (360, 720) if self.comboPortraitSize.currentIndex() == 1 else (180, 360)

    def _refresh_portrait_thumb(self) -> None:
        pw, ph = self._portrait_target_size()
        self.settings.portrait_width, self.settings.portrait_height = pw, ph
        src = self._portrait_custom_img or self._illust_img
        if src is None:
            self.portraitThumb.set_pil_image(None)
            self.miniPortrait.set_pil_image(None)
            return
        preview = render_cropped_asset(src, self._portrait_crop, 180, 360)
        self.portraitThumb.set_pil_image(preview)
        self.miniPortrait.set_pil_image(preview if self.chkPortrait.isChecked() else None)

    # Avatar crop handlers
    def _on_choose_custom_avatar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择自定义头像图片", "", "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self._load_custom_avatar_from_path(path)

    def _load_custom_avatar_from_path(self, path: str) -> None:
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.critical(self, "读取图片失败", str(exc))
            return
        self._avatar_custom_img = img
        self.btnResetACustom.setEnabled(True)
        self._avatar_crop = default_crop_for_aspect(
            img.width, img.height, 1.0, vertical_bias=0.0, fill_ratio=1.0
        )
        self.avatarCropper.set_image(img, self._avatar_crop)
        self._refresh_avatar_thumb()
        self._refresh_export_preview()

    def _on_reset_avatar_source(self) -> None:
        self._avatar_custom_img = None
        self.btnResetACustom.setEnabled(False)
        if self._illust_img is not None:
            self._reset_avatar_crop()
        else:
            self.avatarCropper.set_image(None)
            self.avatarThumb.set_pil_image(None)
            self.miniAvatar.set_pil_image(None)
        self._refresh_export_preview()

    def _reset_avatar_crop(self) -> None:
        src = self._avatar_custom_img or self._illust_img
        if src is None:
            return
        if self._avatar_custom_img is not None:
            self._avatar_crop = default_crop_for_aspect(
                src.width, src.height, 1.0, vertical_bias=0.0, fill_ratio=1.0
            )
        else:
            self._avatar_crop = smart_crop_for_subject(src, 1.0, mode="avatar")
        self.avatarCropper.set_image(src, self._avatar_crop)
        self._refresh_avatar_thumb()

    def _on_avatar_crop_changed(self, crop: NormCropRect) -> None:
        self._avatar_crop = crop
        self._refresh_avatar_thumb()

    def _avatar_target_size(self) -> tuple[int, int]:
        sz = 256 if self.comboAvatarSize.currentIndex() == 1 else 180
        return (sz, sz)

    def _refresh_avatar_thumb(self) -> None:
        aw, _ = self._avatar_target_size()
        self.settings.avatar_size = aw
        src = self._avatar_custom_img or self._illust_img
        if src is None:
            self.avatarThumb.set_pil_image(None)
            self.miniAvatar.set_pil_image(None)
            return
        preview = render_cropped_asset(src, self._avatar_crop, 180, 180)
        self.avatarThumb.set_pil_image(preview)
        self.miniAvatar.set_pil_image(preview if self.chkAvatar.isChecked() else None)

    def _on_quick_chk_illust(self, checked: bool) -> None:
        self.chkIllust.blockSignals(True)
        self.chkIllust.setChecked(checked)
        self.chkIllust.blockSignals(False)
        self._refresh_illust_preview()
        self._refresh_export_preview()

    def _on_quick_chk_portrait(self, checked: bool) -> None:
        self.chkPortrait.blockSignals(True)
        self.chkPortrait.setChecked(checked)
        self.chkPortrait.blockSignals(False)
        self._refresh_portrait_thumb()
        self._refresh_export_preview()

    def _on_quick_chk_avatar(self, checked: bool) -> None:
        self.chkAvatar.blockSignals(True)
        self.chkAvatar.setChecked(checked)
        self.chkAvatar.blockSignals(False)
        self._refresh_avatar_thumb()
        self._refresh_export_preview()

    def _sync_quick_checks(self) -> None:
        for quick, tab_chk in (
            (self.quickChkIllust, self.chkIllust),
            (self.quickChkPortrait, self.chkPortrait),
            (self.quickChkAvatar, self.chkAvatar),
        ):
            quick.blockSignals(True)
            quick.setChecked(tab_chk.isChecked())
            quick.blockSignals(False)
        self._refresh_illust_preview()
        self._refresh_portrait_thumb()
        self._refresh_avatar_thumb()

    # ------------------------------------------------------------------
    # Spec, Queue & Export
    # ------------------------------------------------------------------

    def _current_variant(self) -> VariantKind:
        if self.rbE1.isChecked():
            return "base_e1"
        if self.rbSkin.isChecked():
            return "skin"
        return "base_e2"

    def _build_current_spec(self) -> Optional[ModTargetSpec]:
        if self._current_char is None:
            return None
        variant = self._current_variant()
        skin_key = ""
        skin_name = ""
        if variant == "skin":
            skin_key = self.skinIdInput.text().strip()
            combo_data = self.skinCombo.currentData()
            if combo_data and combo_data[0] and combo_data[0] == skin_key:
                skin_name = combo_data[1]
        return ModTargetSpec(
            char_id=self._current_char.char_id,
            char_name=self._current_char.name,
            variant=variant,
            skin_key=skin_key,
            skin_name=skin_name,
        )

    def _build_current_slot(self) -> Optional[ModSlotItem]:
        spec = self._build_current_spec()
        if spec is None:
            return None
        has_any_img = any(
            x is not None
            for x in (self._illust_img, self._portrait_custom_img, self._avatar_custom_img)
        )
        spine_slots = self.spinePanel.get_slots_copy()
        has_any_spine = any(s.enabled and s.has_content() for s in spine_slots.values())
        voice_archive = self.voiceArchivePanel.get_bundle_copy()
        has_any_va = voice_archive.has_any_content()
        if not has_any_img and not has_any_spine and not has_any_va:
            return None
        return ModSlotItem(
            spec=spec,
            illust_image=self._illust_img.copy() if self._illust_img else None,
            illust_source_label=self._illust_label,
            include_illust=self.chkIllust.isChecked(),
            illust_transform=copy.deepcopy(self._current_illust_transform(preview=False)),
            include_portrait=self.chkPortrait.isChecked(),
            portrait_crop=copy.deepcopy(self._portrait_crop),
            portrait_custom_image=(
                self._portrait_custom_img.copy() if self._portrait_custom_img else None
            ),
            portrait_size=self._portrait_target_size(),
            include_avatar=self.chkAvatar.isChecked(),
            avatar_crop=copy.deepcopy(self._avatar_crop),
            avatar_custom_image=(
                self._avatar_custom_img.copy() if self._avatar_custom_img else None
            ),
            avatar_size=self._avatar_target_size(),
            spine_slots=spine_slots,
            voice_archive=voice_archive if has_any_va else None,
        )

    def _on_add_to_queue(self) -> None:
        slot = self._build_current_slot()
        if slot is None:
            QMessageBox.warning(self, "无法加入队列", "请先选择干员并导入至少一张图片或小人资源。")
            return
        try:
            planned = slot.planned_files()
        except ValueError as exc:
            QMessageBox.warning(self, "配置不完整", str(exc))
            return
        if not planned:
            QMessageBox.warning(self, "无输出文件", "请至少勾选一项要导出的资源。")
            return

        replaced = False
        for i, existing in enumerate(self._queued_slots):
            if (
                existing.spec.char_id == slot.spec.char_id
                and existing.spec.variant == slot.spec.variant
                and existing.spec.resolved_skin_key == slot.spec.resolved_skin_key
            ):
                self._queued_slots[i] = slot
                replaced = True
                break
        if not replaced:
            self._queued_slots.append(slot)

        self._refresh_queue_badge()
        self._refresh_export_preview()
        QMessageBox.information(
            self,
            "已加入队列",
            f"已将「{slot.spec.display_label}」（{len(planned)} 个文件）加入合并队列。\n当前队列共 {len(self._queued_slots)} 项。",
        )

    def _on_open_queue_dialog(self) -> None:
        dlg = QueueDialog(self._queued_slots, parent=self)
        dlg.exec_()
        self._refresh_queue_badge()
        self._refresh_export_preview()

    def _refresh_queue_badge(self) -> None:
        self.btnManageQueue.setText(f"队列 ({len(self._queued_slots)})")

    def _update_auto_mod_name(self) -> None:
        if self._mod_name_edited:
            return
        ws_idx = self.workspaceStack.currentIndex() if hasattr(self, "workspaceStack") else 0
        if ws_idx == 3 and hasattr(self, "homeUiPanel"):
            name = self.homeUiPanel.suggested_mod_name()
            self.modNameInput.blockSignals(True)
            self.modNameInput.setText(name)
            self.modNameInput.blockSignals(False)
            return

        spec = self._build_current_spec()
        if not spec:
            return

        if ws_idx == 4:
            name = f"{spec.char_name}_角色工坊"
            self.modNameInput.blockSignals(True)
            self.modNameInput.setText(name)
            self.modNameInput.blockSignals(False)
            return
        if ws_idx == 5:
            suffix = spec.skin_name if (spec.variant == "skin" and spec.skin_name) else "精二"
            name = f"{spec.char_name}_{suffix}_动态立绘"
            self.modNameInput.blockSignals(True)
            self.modNameInput.setText(name)
            self.modNameInput.blockSignals(False)
            return

        has_img = any(
            x is not None
            for x in (self._illust_img, self._portrait_custom_img, self._avatar_custom_img)
        )
        has_spine = hasattr(self, "spinePanel") and self.spinePanel.has_any_enabled_content()
        va_bundle = self.voiceArchivePanel.get_bundle_copy() if hasattr(self, "voiceArchivePanel") else None
        has_va = va_bundle is not None and va_bundle.has_any_content()
        in_voice_tab = ws_idx == 2

        if (in_voice_tab or has_va) and not has_img and not has_spine:
            # Voice & Archive are shared across E1/E2; omit _精一/_精二 unless skin-exclusive voice is targeted
            has_arch = va_bundle is not None and va_bundle.has_archive()
            has_voice = va_bundle is not None and (va_bundle.has_voice_audio() or va_bundle.has_voice_text())
            if has_arch and not has_voice:
                suffix = "档案"
            elif has_voice and not has_arch:
                suffix = "语音"
            else:
                suffix = "语音档案"
            if spec.variant == "skin" and va_bundle is not None and va_bundle.use_skin_voice_key:
                skin_part = spec.skin_name or spec.resolved_skin_key or "皮肤"
                name = f"{spec.char_name}_{skin_part}_{suffix}"
            else:
                name = f"{spec.char_name}_{suffix}"
        else:
            name = spec.default_mod_name()

        self.modNameInput.blockSignals(True)
        self.modNameInput.setText(name)
        self.modNameInput.blockSignals(False)

    def _on_mod_name_edited(self) -> None:
        self._mod_name_edited = bool(self.modNameInput.text().strip())

    def _reset_mod_name(self) -> None:
        self._mod_name_edited = False
        self._update_auto_mod_name()

    def _on_out_dir_changed(self, text: str) -> None:
        self.settings.output_dir = text.strip()
        self.settings.save()

    def _save_export_prefs(self) -> None:
        self.settings.export_zip = self.chkExportZip.isChecked()
        self.settings.export_folder = self.chkExportFolder.isChecked()
        if hasattr(self, "chkInstallLib"):
            self.settings.install_to_library = self.chkInstallLib.isChecked()
        self.settings.save()

    def _on_browse_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "选择导出保存目录", self.outDirInput.text().strip()
        )
        if folder:
            self.outDirInput.setText(folder)

    def _on_open_output_dir(self) -> None:
        out_dir = Path(self.outDirInput.text().strip() or self.settings.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(out_dir))

    def _effective_export_slots(self) -> List[ModSlotItem]:
        if self._queued_slots:
            return list(self._queued_slots)
        cur = self._build_current_slot()
        return [cur] if cur is not None else []

    def _refresh_export_preview(self) -> None:
        slots = self._effective_export_slots()
        if not slots:
            if hasattr(self, "btnRightManifest"):
                self.btnRightManifest.setText("导出清单")
            spec = self._build_current_spec()
            if spec is None:
                self.manifestPreview.setPlainText("请先在左侧选择一位干员。")
                return
            try:
                paths = spec.relative_paths()
                lines = [
                    f"目标：{spec.display_label}",
                    "（导入立绘或小人后将生成对应文件）",
                    "",
                    "  modinfo.ini",
                ]
                if self.chkIllust.isChecked():
                    lines.append(f"  {paths['illust']}")
                if self.chkPortrait.isChecked():
                    lines.append(f"  {paths['portrait']}")
                if self.chkAvatar.isChecked():
                    lines.append(f"  {paths['avatar']}")
                self.manifestPreview.setPlainText("\n".join(lines))
            except ValueError as exc:
                self.manifestPreview.setPlainText(f"⚠ {exc}")
            return

        mode_text = f"多形态队列（共 {len(slots)} 项）" if self._queued_slots else "当前编辑项"
        lines = [f"打包模式：{mode_text}", "", "  modinfo.ini"]
        seen = set()
        errors: List[str] = []
        for s in slots:
            try:
                for p in s.planned_files():
                    if p not in seen:
                        seen.add(p)
                        lines.append(f"  {p}")
            except ValueError as exc:
                errors.append(f"⚠ {s.spec.display_label}: {exc}")
        if errors:
            lines.append("")
            lines.extend(errors)
        self.manifestPreview.setPlainText("\n".join(lines))
        if hasattr(self, "btnRightManifest"):
            self.btnRightManifest.setText(f"导出清单 ({len(seen) + 1})")

    def _on_export_clicked(self) -> None:
        ws_idx = self.workspaceStack.currentIndex() if hasattr(self, "workspaceStack") else 0
        out_dir = self.outDirInput.text().strip()
        want_zip = self.chkExportZip.isChecked()
        want_folder = self.chkExportFolder.isChecked()
        want_install = hasattr(self, "chkInstallLib") and self.chkInstallLib.isChecked()

        if not want_zip and not want_folder and not want_install:
            QMessageBox.warning(self, "未选择输出方式", "请至少勾选 ZIP、文件夹 或 直装模组库 其中一项。")
            return
        if (want_zip or want_folder) and not out_dir:
            QMessageBox.warning(self, "未设置输出目录", "请选择导出保存目录。")
            return

        if ws_idx == 3:
            self._export_home_ui_workspace(out_dir, want_zip, want_folder, want_install)
            return
        if ws_idx == 4:
            self._export_operator_kit_workspace(out_dir, want_zip, want_folder, want_install)
            return
        if ws_idx == 5:
            self._export_dyn_illust_workspace(out_dir, want_zip, want_folder, want_install)
            return

        slots = self._effective_export_slots()
        if not slots:
            QMessageBox.warning(self, "无法导出", "请先选择干员并导入立绘图片或小人资源。")
            return

        mod_name = self.modNameInput.text().strip() or slots[0].spec.default_mod_name()

        QApplication.setOverrideCursor(Qt.WaitCursor)
        result = None
        installed_path: Optional[Path] = None
        try:
            if want_zip or want_folder:
                result = export_mod_package(
                    slots=slots,
                    mod_name=mod_name,
                    output_dir=out_dir,
                    export_zip=want_zip,
                    export_folder=want_folder,
                )
            if want_install:
                cat = self.modManagerPanel.current_target_category()
                cat_dir = create_category(self.settings.mod_library_dir, cat)
                inst_res = export_mod_package(
                    slots=slots,
                    mod_name=mod_name,
                    output_dir=cat_dir,
                    export_zip=False,
                    export_folder=True,
                )
                installed_path = inst_res.folder_path
                if result is None:
                    result = inst_res
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "打包失败", str(exc))
            return
        QApplication.restoreOverrideCursor()

        self.settings.save()
        if installed_path is not None and hasattr(self, "modManagerPanel"):
            self.modManagerPanel.refresh_library()

        self._show_export_success_dialog(result, installed_path)

    def _export_home_ui_workspace(
        self, out_dir: str, want_zip: bool, want_folder: bool, want_install: bool
    ) -> None:
        replacements = self.homeUiPanel.get_replacements_copy()
        if not replacements:
            QMessageBox.warning(self, "无法导出", "请先在「主界面工坊」导入或切分至少一张替换图。")
            return
        mod_name = self.modNameInput.text().strip() or self.homeUiPanel.suggested_mod_name()

        QApplication.setOverrideCursor(Qt.WaitCursor)
        result = None
        installed_path: Optional[Path] = None
        try:
            if want_zip or want_folder:
                result = export_home_ui_mod(
                    replacements=replacements,
                    mod_name=mod_name,
                    output_dir=out_dir,
                    export_zip=want_zip,
                    export_folder=want_folder,
                )
            if want_install:
                cat = self.modManagerPanel.current_target_category()
                cat_dir = create_category(self.settings.mod_library_dir, cat)
                inst_res = export_home_ui_mod(
                    replacements=replacements,
                    mod_name=mod_name,
                    output_dir=cat_dir,
                    export_zip=False,
                    export_folder=True,
                )
                installed_path = inst_res.folder_path
                if result is None:
                    result = inst_res
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.settings.save()
        if installed_path is not None and hasattr(self, "modManagerPanel"):
            self.modManagerPanel.refresh_library()
        self._show_export_success_dialog(result, installed_path)

    def _export_operator_kit_workspace(
        self, out_dir: str, want_zip: bool, want_folder: bool, want_install: bool
    ) -> None:
        rules = self.operatorKitPanel.collect_direct_match_rules()
        icons = self.operatorKitPanel.get_icon_replacements()
        if not rules and not icons:
            QMessageBox.warning(
                self, "无法导出", "请先在「角色工坊」替换至少一个技能图标，或修改任意技能/信物/模组文案。"
            )
            return
        spec = self._build_current_spec()
        cid = spec.char_id if spec else ""
        default_name = f"{spec.char_name}_角色工坊" if spec else "角色工坊_Mod"
        mod_name = self.modNameInput.text().strip() or default_name

        QApplication.setOverrideCursor(Qt.WaitCursor)
        result = None
        installed_path: Optional[Path] = None
        try:
            if want_zip or want_folder:
                result = export_operator_kit_mod(
                    char_id=cid,
                    mod_name=mod_name,
                    output_dir=out_dir,
                    game_root=self.settings.game_root,
                    text_rules=rules,
                    skill_icon_replacements=icons,
                    skill_icon_index=self.operatorKitPanel.icon_index,
                    export_zip=want_zip,
                    export_folder=want_folder,
                )
            if want_install:
                cat = self.modManagerPanel.current_target_category()
                cat_dir = create_category(self.settings.mod_library_dir, cat)
                inst_res = export_operator_kit_mod(
                    char_id=cid,
                    mod_name=mod_name,
                    output_dir=cat_dir,
                    game_root=self.settings.game_root,
                    text_rules=rules,
                    skill_icon_replacements=icons,
                    skill_icon_index=self.operatorKitPanel.icon_index,
                    export_zip=False,
                    export_folder=True,
                )
                installed_path = inst_res.folder_path
                if result is None:
                    result = inst_res
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.settings.save()
        if installed_path is not None and hasattr(self, "modManagerPanel"):
            self.modManagerPanel.refresh_library()
        self._show_export_success_dialog(result, installed_path)

    def _export_dyn_illust_workspace(
        self, out_dir: str, want_zip: bool, want_folder: bool, want_install: bool
    ) -> None:
        proj = self.dynIllustPanel.get_project()
        if not proj.has_any_content():
            QMessageBox.warning(
                self, "无法导出", "请先在「动态立绘工坊」提取、导入或生成动态立绘。"
            )
            return
        spec = self._build_current_spec()
        if spec is None:
            QMessageBox.warning(self, "未选择干员", "请先在左侧选择目标干员与形态。")
            return
        mod_name = self.modNameInput.text().strip() or f"{spec.char_name}_动态立绘"
        only_tex = self.dynIllustPanel.only_textures_mode()

        QApplication.setOverrideCursor(Qt.WaitCursor)
        result = None
        installed_path: Optional[Path] = None
        try:
            if want_zip or want_folder:
                result = export_dyn_illust_mod(
                    project=proj,
                    spec=spec,
                    mod_name=mod_name,
                    output_dir=out_dir,
                    only_textures=only_tex,
                    export_zip=want_zip,
                    export_folder=want_folder,
                )
            if want_install:
                cat = self.modManagerPanel.current_target_category()
                cat_dir = create_category(self.settings.mod_library_dir, cat)
                inst_res = export_dyn_illust_mod(
                    project=proj,
                    spec=spec,
                    mod_name=mod_name,
                    output_dir=cat_dir,
                    only_textures=only_tex,
                    export_zip=False,
                    export_folder=True,
                )
                installed_path = inst_res.folder_path
                if result is None:
                    result = inst_res
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QApplication.restoreOverrideCursor()
        self.settings.save()
        if installed_path is not None and hasattr(self, "modManagerPanel"):
            self.modManagerPanel.refresh_library()
        self._show_export_success_dialog(result, installed_path)

    def _show_export_success_dialog(self, result, installed_path: Optional[Path]) -> None:
        artifacts = []
        if result and result.zip_path:
            artifacts.append(f"ZIP 包：{result.zip_path}")
        if result and result.folder_path and result.folder_path != installed_path:
            artifacts.append(f"文件夹：{result.folder_path}")
        if installed_path is not None:
            artifacts.append(f"已直装到模组库：{installed_path}")

        tip_tail = (
            "\n\n已直接安装进模组库！可进游戏按 F10 热刷新，或在顶部「模组管理」中随时开关与启动游戏。"
            if installed_path is not None
            else "\n\n使用方法：将生成的 ZIP 拖入「模组管理」或 MODLAB 安装，进游戏按 F10 即可生效。"
        )
        msg = (
            f"打包成功！共生成 {len(result.file_list) if result else 0} 个文件。\n\n"
            + "\n".join(artifacts)
            + tip_tail
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("导出成功")
        box.setText(msg)
        open_btn = box.addButton("打开输出目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            self._on_open_output_dir()
