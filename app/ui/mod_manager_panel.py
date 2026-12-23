"""Categorized Mod Library Manager & Safe Local M4A Launcher Page."""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QDragEnterEvent, QDropEvent, QKeyEvent, QMouseEvent
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import APP_ROOT, AppSettings
from app.hotkey import (
    HOTKEY_PRESETS,
    is_running_as_admin,
    parse_hotkey_string,
    qt_key_event_to_hotkey_string,
    qt_mouse_event_to_hotkey_string,
    relaunch_as_admin,
)
from app.mod_manager import (
    ROOT_CATEGORY_LABEL,
    ManagedModItem,
    create_category,
    delete_category_if_empty,
    delete_mod_folder,
    detect_zip_smart_category,
    discover_zip_mods_in_dir,
    import_mod_into_library,
    is_panic_mode_active,
    launch_game_via_m4a,
    move_mod_to_category,
    panic_restore_mods,
    panic_state_count,
    rename_category,
    scan_mod_library,
    set_mod_enabled,
    sync_m4a_config_paths,
)
from app.privacy_shield import PrivacyShieldController
from app.ui.conflict_resolver_dialog import ConflictResolverDialog
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController, get_ui_palette


_FILTER_ALL = "__ALL__"
_FILTER_ENABLED = "__ENABLED__"
_FILTER_DISABLED = "__DISABLED__"
_FILTER_CONFLICTS = "__CONFLICTS__"


class _BatchZipImportWorker(QThread):
    progressSignal = pyqtSignal(int, int, str)
    finishedSignal = pyqtSignal(int, list)

    def __init__(
        self,
        zip_paths: List[Path],
        library_root: str,
        auto_categorize: bool,
        fixed_category: str,
        enabled: bool = True,
    ) -> None:
        super().__init__()
        self._zips = zip_paths
        self._lib = library_root
        self._auto = auto_categorize
        self._cat = fixed_category
        self._enabled = enabled

    def run(self) -> None:
        ok_count = 0
        errors: List[str] = []
        total = len(self._zips)
        for idx, zp in enumerate(self._zips, start=1):
            self.progressSignal.emit(idx, total, zp.name)
            try:
                cat = detect_zip_smart_category(zp) if self._auto else self._cat
                import_mod_into_library(zp, self._lib, category=cat, enabled=self._enabled)
                ok_count += 1
            except Exception as exc:
                errors.append(f"{zp.name}: {exc}")
        self.finishedSignal.emit(ok_count, errors)


class _BatchZipImportDialog(QDialog):
    """Discover and batch-unpack existing MODLAB / M4A .zip mods into categorized folders."""

    def __init__(
        self,
        default_source_dir: str,
        library_root: str,
        existing_categories: List[str],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量导入现有 .zip 模组到模组库")
        self.resize(680, 560)
        self._lib = library_root
        self._worker: Optional[_BatchZipImportWorker] = None
        self.imported_count: int = 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hint = QLabel(
            "选择存放 .zip 模组的文件夹（默认指向 M4A\\mods，可自动扫描 MODLAB 现有的全部 .zip）。\n"
            "导入后会一次性解压成文件夹并整理进模组库，以后启动游戏无需每次临时解压，也支持热刷新！"
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        src_row.addWidget(QLabel("ZIP 来源目录"))
        self.srcInput = QLineEdit(default_source_dir)
        self.srcInput.editingFinished.connect(self._scan)
        src_row.addWidget(self.srcInput, 1)
        btnBrowse = QPushButton("浏览…")
        btnBrowse.clicked.connect(self._on_browse)
        src_row.addWidget(btnBrowse)
        btnRescan = QPushButton("扫描")
        btnRescan.clicked.connect(self._scan)
        src_row.addWidget(btnRescan)
        lay.addLayout(src_row)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(10)
        self.chkAutoCat = QCheckBox("按内容自动分类（静态立绘 / 小人动态 / 语音档案 / 全套合集）")
        self.chkAutoCat.setChecked(True)
        self.chkAutoCat.toggled.connect(lambda c: self.catCombo.setEnabled(not c))
        opt_row.addWidget(self.chkAutoCat)

        self.catCombo = QComboBox()
        self.catCombo.setEditable(True)
        for c in existing_categories or ["默认分类"]:
            if c != ROOT_CATEGORY_LABEL:
                self.catCombo.addItem(c)
        self.catCombo.setEnabled(False)
        opt_row.addWidget(self.catCombo)
        lay.addLayout(opt_row)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        self.countLabel = QLabel("已发现 0 个 .zip")
        self.countLabel.setObjectName("Muted")
        sel_row.addWidget(self.countLabel, 1)
        btnAll = QPushButton("全选")
        btnAll.clicked.connect(lambda: self._set_all_checked(True))
        btnNone = QPushButton("全不选")
        btnNone.clicked.connect(lambda: self._set_all_checked(False))
        sel_row.addWidget(btnAll)
        sel_row.addWidget(btnNone)
        lay.addLayout(sel_row)

        self.zipList = QListWidget()
        lay.addWidget(self.zipList, 1)

        self.progressBar = QProgressBar()
        self.progressBar.setVisible(False)
        lay.addWidget(self.progressBar)

        self.statusLabel = QLabel("")
        self.statusLabel.setObjectName("Muted")
        lay.addWidget(self.statusLabel)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btnCancel = QPushButton("关闭")
        self.btnCancel.clicked.connect(self.reject)
        self.btnStart = QPushButton("开始批量解压导入")
        self.btnStart.setObjectName("PrimaryBtn")
        self.btnStart.clicked.connect(self._on_start)
        btn_row.addWidget(self.btnCancel)
        btn_row.addWidget(self.btnStart)
        lay.addLayout(btn_row)

        self._scan()

    def _on_browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择包含 .zip 模组的文件夹", self.srcInput.text().strip())
        if folder:
            self.srcInput.setText(folder)
            self._scan()

    def _scan(self) -> None:
        self.zipList.clear()
        zips = discover_zip_mods_in_dir(self.srcInput.text().strip())
        for zp in zips:
            mb = zp.stat().st_size / (1024.0 * 1024.0)
            item = QListWidgetItem(f"{zp.name}   ({mb:.1f} MB)")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            item.setData(Qt.UserRole, zp)
            self.zipList.addItem(item)
        self.countLabel.setText(f"已发现 {len(zips)} 个 .zip 模组")

    def _set_all_checked(self, checked: bool) -> None:
        st = Qt.Checked if checked else Qt.Unchecked
        for i in range(self.zipList.count()):
            self.zipList.item(i).setCheckState(st)

    def _on_start(self) -> None:
        selected: List[Path] = []
        for i in range(self.zipList.count()):
            it = self.zipList.item(i)
            if it.checkState() == Qt.Checked:
                selected.append(it.data(Qt.UserRole))
        if not selected:
            QMessageBox.information(self, "未勾选", "请至少勾选一个 .zip 模组。")
            return

        # Warn if source dir == destination library root (still safe because ZIPs stay intact and folders are created in categories)
        self.btnStart.setEnabled(False)
        self.btnCancel.setEnabled(False)
        self.progressBar.setVisible(True)
        self.progressBar.setRange(0, len(selected))
        self.progressBar.setValue(0)

        self._worker = _BatchZipImportWorker(
            zip_paths=selected,
            library_root=self._lib,
            auto_categorize=self.chkAutoCat.isChecked(),
            fixed_category=self.catCombo.currentText().strip() or "默认分类",
            enabled=True,
        )
        self._worker.progressSignal.connect(self._on_progress)
        self._worker.finishedSignal.connect(self._on_done)
        self._worker.start()

    def _on_progress(self, cur: int, total: int, name: str) -> None:
        self.progressBar.setValue(cur)
        self.statusLabel.setText(f"正在解压 ({cur}/{total})：{name}")

    def _on_done(self, ok_count: int, errors: List[str]) -> None:
        self.imported_count = ok_count
        self.btnStart.setEnabled(True)
        self.btnCancel.setEnabled(True)
        if errors:
            QMessageBox.warning(
                self,
                "批量导入完成（部分失败）",
                f"成功导入 {ok_count} 个模组，以下失败：\n" + "\n".join(errors[:12]),
            )
        else:
            QMessageBox.information(
                self,
                "批量导入成功",
                f"已成功解压并分类整理 {ok_count} 个模组到模组库！\n现在无需 MODLAB 临时解压，直接「通过 M4A 启动游戏」即可生效。",
            )
        self.accept()


class _HotkeyCaptureDialog(QDialog):
    """Minimalist popup that captures any single key or Ctrl/Alt/Shift combo pressed by the user."""

    def __init__(self, current_hotkey: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("自定义隐私遮罩快捷键")
        self.resize(420, 170)
        self.captured_hotkey: str = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lbl = QLabel(
            "请直接按下想要绑定的键盘键或鼠标中键 / 侧键\n"
            "（支持单键如 F11 / 鼠标中键 / Pause，或组合键如 Alt+鼠标中键 / Ctrl+Shift+H）"
        )
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        self.previewLbl = QLabel(f"当前：{current_hotkey or 'F11'}   ·   等待按键/中键（按 Esc 取消）…")
        self.previewLbl.setObjectName("Badge")
        self.previewLbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.previewLbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btnCancel = QPushButton("取消")
        btnCancel.clicked.connect(self.reject)
        btn_row.addWidget(btnCancel)
        lay.addLayout(btn_row)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        hk = qt_key_event_to_hotkey_string(event.key(), int(event.modifiers()))
        if hk and parse_hotkey_string(hk) is not None:
            self.captured_hotkey = hk
            self.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        hk = qt_mouse_event_to_hotkey_string(int(event.button()), int(event.modifiers()))
        if hk and parse_hotkey_string(hk) is not None:
            self.captured_hotkey = hk
            self.accept()
            return
        super().mousePressEvent(event)


class ModManagerPanelWidget(QWidget):
    """Full-page categorized Mod Library with native M4A DISABLE_ toggles, Privacy Shield & M4A launcher."""

    libraryChanged = pyqtSignal()
    hotkeyConfigChanged = pyqtSignal()
    panicStateChanged = pyqtSignal(bool, int)  # (shield_active, 0)

    def __init__(
        self,
        settings: AppSettings,
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._lamp = lamp
        self._categories: List[str] = []
        self._mods: List[ManagedModItem] = []
        self._current_filter: str = _FILTER_ALL

        self._shield = PrivacyShieldController(target_exe="Arknights.exe", parent=self)
        self._shield.stateChanged.connect(self._on_shield_state_changed)

        self.setAcceptDrops(True)
        self._build_ui()
        self._sync_shield_config()
        self.refresh_library()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # Top Config Card (Custom Mod Library Path + Local M4A Dir)
        top_card = FoilCard(self._lamp, show_crop_marks=True)
        tc = QVBoxLayout(top_card)
        tc.setContentsMargins(14, 10, 14, 10)
        tc.setSpacing(8)

        r1 = QHBoxLayout()
        r1.setSpacing(8)
        eyebrow = QLabel("PLATE 04 · MOD LIBRARY & M4A LAUNCHER")
        eyebrow.setObjectName("ChapterEyebrow")
        r1.addWidget(eyebrow)
        r1.addSpacing(8)

        r1.addWidget(QLabel("模组库目录"))
        self.libDirInput = QLineEdit(self.settings.mod_library_dir)
        self.libDirInput.setPlaceholderText("自定义分类模组库文件夹路径…")
        self.libDirInput.editingFinished.connect(self._on_lib_dir_edited)
        r1.addWidget(self.libDirInput, 2)

        btnBrowseLib = QPushButton("选择目录…")
        btnBrowseLib.clicked.connect(self._on_browse_lib_dir)
        r1.addWidget(btnBrowseLib)

        r1.addSpacing(6)
        r1.addWidget(QLabel("M4A 目录"))
        self.m4aDirInput = QLineEdit(self.settings.m4a_dir)
        self.m4aDirInput.setPlaceholderText("含 M4ALauncher.exe 的目录…")
        self.m4aDirInput.editingFinished.connect(self._on_m4a_dir_edited)
        r1.addWidget(self.m4aDirInput, 1)

        btnBrowseM4A = QPushButton("指定 M4A…")
        btnBrowseM4A.clicked.connect(self._on_browse_m4a_dir)
        r1.addWidget(btnBrowseM4A)
        tc.addLayout(r1)

        # Row 2: Zero-injection Privacy Shield (Custom Hotkey + Per-Process Game Mute + Custom Image Overlay)
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        self.btnShieldToggle = FoilButton("开启遮罩（静音+插图）", variant="ring", lamp=self._lamp)
        self.btnShieldToggle.setToolTip(
            "安全隐私遮罩（0 改动游戏文件 · 不触发 M4A 热刷）：\n"
            "瞬间通过 Windows 音量合成器单独静音 Arknights.exe，并用你的自定义插图像素级覆盖游戏窗口；再按一次恢复。"
        )
        self.btnShieldToggle.clicked.connect(self.toggle_privacy_shield)
        r2.addWidget(self.btnShieldToggle)

        self.chkGlobalHotkey = QCheckBox("全局快捷键")
        self.chkGlobalHotkey.setChecked(bool(self.settings.panic_hotkey_enabled))
        self.chkGlobalHotkey.toggled.connect(self._on_hotkey_ui_changed)
        r2.addWidget(self.chkGlobalHotkey)

        self.hotkeyCombo = QComboBox()
        self._populate_hotkey_combo()
        self.hotkeyCombo.currentIndexChanged.connect(self._on_hotkey_ui_changed)
        r2.addWidget(self.hotkeyCombo)

        btnCustomKey = QPushButton("自定义按键…")
        btnCustomKey.setToolTip("录制任意单键或 Ctrl / Alt / Shift 组合键作为隐私遮罩快捷键")
        btnCustomKey.clicked.connect(self._on_record_custom_hotkey)
        r2.addWidget(btnCustomKey)

        self.chkMuteGame = QCheckBox("静音游戏")
        self.chkMuteGame.setChecked(bool(self.settings.privacy_mute_game))
        self.chkMuteGame.setToolTip("触发遮罩时通过系统音量合成器单独静音 Arknights.exe（不影响浏览器/音乐等其他软件）")
        self.chkMuteGame.toggled.connect(self._on_shield_options_changed)
        r2.addWidget(self.chkMuteGame)

        self.btnPickCover = QPushButton("选择遮罩插图…")
        self.btnPickCover.clicked.connect(self._on_pick_cover_image)
        r2.addWidget(self.btnPickCover)

        self.coverFitCombo = QComboBox()
        self.coverFitCombo.addItem("铺满裁剪", "cover")
        self.coverFitCombo.addItem("完整居中", "contain")
        fit_idx = self.coverFitCombo.findData(self.settings.privacy_cover_fit)
        self.coverFitCombo.setCurrentIndex(fit_idx if fit_idx >= 0 else 0)
        self.coverFitCombo.currentIndexChanged.connect(self._on_shield_options_changed)
        r2.addWidget(self.coverFitCombo)

        self.btnClearCover = QPushButton("清除插图")
        self.btnClearCover.clicked.connect(self._on_clear_cover_image)
        r2.addWidget(self.btnClearCover)

        if is_running_as_admin():
            adm_lbl = QLabel("管理员模式 · 游戏内热键直通")
            adm_lbl.setObjectName("Muted")
            r2.addWidget(adm_lbl)
        else:
            btnAdmin = QPushButton("以管理员重启（游戏内热键生效）")
            btnAdmin.setObjectName("ConflictBadgeBtn")
            btnAdmin.setToolTip(
                "Windows 11 安全机制会拦截普通权限程序读取管理员游戏窗口里的按键。\n"
                "点此以管理员身份重启工坊（或双击「启动打包工具(管理员).bat」），即可在游戏内直接按快捷键触发遮罩！"
            )
            btnAdmin.clicked.connect(self._on_relaunch_as_admin)
            r2.addWidget(btnAdmin)

        r2.addStretch(1)
        tc.addLayout(r2)

        # Row 3: Library tools, legacy recovery (if any), conflict badge & count badge
        r3 = QHBoxLayout()
        r3.setSpacing(8)
        btnBatchModlab = FoilButton("批量导入现有 .zip", variant="ring", lamp=self._lamp)
        btnBatchModlab.setToolTip("一键扫描并批量解压导入 MODLAB / M4A 目录里的现有 .zip 模组")
        btnBatchModlab.clicked.connect(self.trigger_batch_import_zips)
        r3.addWidget(btnBatchModlab)

        btnSyncCfg = QPushButton("同步路径到 M4A")
        btnSyncCfg.setToolTip("将当前自定义模组库路径写入 M4A/config.ini（首次修改自动生成 .bak 备份）")
        btnSyncCfg.clicked.connect(self._on_sync_config_clicked)
        r3.addWidget(btnSyncCfg)

        self.btnRecoverLegacyPanic = QPushButton("恢复旧版暂停的模组")
        self.btnRecoverLegacyPanic.setObjectName("ConflictBadgeBtn")
        self.btnRecoverLegacyPanic.setToolTip("检测到旧版隐身留下的暂停备份，点击一键全部恢复启用并清理备份文件")
        self.btnRecoverLegacyPanic.clicked.connect(self._on_recover_legacy_panic)
        self.btnRecoverLegacyPanic.setVisible(False)
        r3.addWidget(self.btnRecoverLegacyPanic)

        r3.addStretch(1)

        self.conflictBadgeBtn = QPushButton("⚠ 0 处冲突")
        self.conflictBadgeBtn.setObjectName("ConflictBadgeBtn")
        self.conflictBadgeBtn.setCursor(Qt.PointingHandCursor)
        self.conflictBadgeBtn.setToolTip("点击打开可视化冲突仲裁面板：左右对比预览图，一键决定谁开谁关")
        self.conflictBadgeBtn.clicked.connect(lambda: self.open_conflict_resolver(None))
        self.conflictBadgeBtn.setVisible(False)
        r3.addWidget(self.conflictBadgeBtn)

        self.activeCountBadge = QLabel("已启用 0 / 0")
        self.activeCountBadge.setObjectName("StatusPositiveBadge")
        self.activeCountBadge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        r3.addWidget(self.activeCountBadge)
        tc.addLayout(r3)

        self._update_cover_button_label()

        self.summaryLabel = QLabel("正在扫描模组库…")
        self.summaryLabel.setObjectName("Muted")
        tc.addWidget(self.summaryLabel)
        lay.addWidget(top_card)

        # Split View: Left Categories Sidebar | Right Mod Table
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left Card: Custom Categories
        left_card = FoilCard(self._lamp, show_crop_marks=True)
        left_card.setMinimumWidth(230)
        left_card.setMaximumWidth(320)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 10, 12, 10)
        l_lay.setSpacing(8)

        lt = QLabel("模组分类整理")
        lt.setObjectName("SectionTitle")
        l_lay.addWidget(lt)

        self.catList = QListWidget()
        self.catList.currentItemChanged.connect(self._on_category_selected)
        l_lay.addWidget(self.catList, 1)

        cb1 = QHBoxLayout()
        cb1.setSpacing(6)
        btnNewCat = QPushButton("+ 新建分类")
        btnNewCat.clicked.connect(self._on_create_category)
        btnRenCat = QPushButton("重命名")
        btnRenCat.clicked.connect(self._on_rename_category)
        btnDelCat = QPushButton("删空分类")
        btnDelCat.clicked.connect(self._on_delete_category)
        cb1.addWidget(btnNewCat)
        cb1.addWidget(btnRenCat)
        cb1.addWidget(btnDelCat)
        l_lay.addLayout(cb1)

        # Right Card: Mod List & Controls
        right_card = FoilCard(self._lamp, show_crop_marks=True)
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(14, 10, 14, 12)
        r_lay.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.searchInput = QLineEdit()
        self.searchInput.setPlaceholderText("搜索模组名称 / 类型标签（立绘、小人、语音、档案）…")
        self.searchInput.setClearButtonEnabled(True)
        self.searchInput.textChanged.connect(self._rebuild_mod_table)
        toolbar.addWidget(self.searchInput, 1)

        btnEnableAll = QPushButton("本组全启")
        btnEnableAll.clicked.connect(lambda: self._batch_toggle_visible(True))
        toolbar.addWidget(btnEnableAll)

        btnDisableAll = QPushButton("本组全停")
        btnDisableAll.clicked.connect(lambda: self._batch_toggle_visible(False))
        toolbar.addWidget(btnDisableAll)

        btnImportZip = FoilButton("导入 ZIP / 文件夹", variant="ring", lamp=self._lamp)
        btnImportZip.clicked.connect(self.trigger_import_mod)
        toolbar.addWidget(btnImportZip)
        r_lay.addLayout(toolbar)

        # Inline conflict banner (shown when conflicts exist so user can jump into 1-click visual resolution)
        self.conflictBanner = QFrame()
        self.conflictBanner.setObjectName("SubCard")
        cb_lay = QHBoxLayout(self.conflictBanner)
        cb_lay.setContentsMargins(10, 6, 10, 6)
        cb_lay.setSpacing(8)
        self.conflictBannerLabel = QLabel("检测到冲突模组 · 点右侧按钮或行内「仲裁」即可左右对比预览图，一键决定谁开谁关")
        self.conflictBannerLabel.setObjectName("Muted")
        self.conflictBannerLabel.setWordWrap(True)
        cb_lay.addWidget(self.conflictBannerLabel, 1)
        self.btnOpenResolver = FoilButton("可视化对比 · 决定谁开谁关 →", variant="light", lamp=self._lamp)
        self.btnOpenResolver.clicked.connect(lambda: self.open_conflict_resolver(None))
        cb_lay.addWidget(self.btnOpenResolver)
        self.conflictBanner.setVisible(False)
        r_lay.addWidget(self.conflictBanner)

        self.modTable = QTableWidget(0, 7)
        self.modTable.setHorizontalHeaderLabels(["启用", "模组名称", "状态", "分类", "类型标签", "体积 / 文件", "操作"])
        self.modTable.verticalHeader().setVisible(False)
        self.modTable.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.modTable.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.modTable.cellDoubleClicked.connect(self._on_table_cell_double_clicked)
        hdr = self.modTable.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        r_lay.addWidget(self.modTable, 1)

        tip = QLabel("提示：启用/停用使用 M4A 原生 DISABLE_ 前缀，0 空间占用且不改动游戏本体文件；勾选完进游戏按 F10 即可热刷新。也可直接把 .zip / 模组文件夹拖进此页面导入当前分类。")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        r_lay.addWidget(tip)

        splitter.addWidget(left_card)
        splitter.addWidget(right_card)
        splitter.setSizes([250, 880])
        lay.addWidget(splitter, 1)

    # ------------------------------------------------------------------
    # Public API (Called by MainWindow Top Bar & Direct-Install Export)
    # ------------------------------------------------------------------

    def available_categories(self) -> List[str]:
        cats = [c for c in self._categories if c != ROOT_CATEGORY_LABEL]
        if not cats:
            cats = ["默认分类"]
        return cats

    def current_target_category(self) -> str:
        if self._current_filter not in (
            _FILTER_ALL,
            _FILTER_ENABLED,
            _FILTER_DISABLED,
            _FILTER_CONFLICTS,
            ROOT_CATEGORY_LABEL,
        ):
            return self._current_filter
        return self.settings.install_category or "默认分类"

    def trigger_launch_m4a(self) -> None:
        ok, msg = launch_game_via_m4a(
            m4a_dir=self.settings.m4a_dir,
            mod_library_dir=self.settings.mod_library_dir,
            game_root=self.settings.game_root,
        )
        if ok:
            QMessageBox.information(self, "正在启动游戏", msg)
        else:
            QMessageBox.warning(self, "启动失败", msg)

    def trigger_open_library_dir(self) -> None:
        target = Path(self.settings.mod_library_dir)
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))

    def trigger_import_mod(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择要导入模组库的 .zip 压缩包（也可直接拖入文件夹）",
            self.settings.output_dir,
            "Mod 压缩包 (*.zip);;所有文件 (*.*)",
        )
        if files:
            self._import_paths(files)

    def trigger_batch_import_zips(self) -> None:
        default_src = ""
        if self.settings.m4a_dir and (Path(self.settings.m4a_dir) / "mods").is_dir():
            default_src = str(Path(self.settings.m4a_dir) / "mods")
        else:
            default_src = self.settings.output_dir
        dlg = _BatchZipImportDialog(
            default_source_dir=default_src,
            library_root=self.settings.mod_library_dir,
            existing_categories=self.available_categories(),
            parent=self,
        )
        if dlg.exec_() == QDialog.Accepted and dlg.imported_count > 0:
            self.refresh_library()

    # ------------------------------------------------------------------
    # Privacy Shield (Per-Process Game Mute + Custom Image Overlay)
    # ------------------------------------------------------------------

    def _populate_hotkey_combo(self) -> None:
        self.hotkeyCombo.blockSignals(True)
        self.hotkeyCombo.clear()
        for kname, (_vk, _mods, klabel) in HOTKEY_PRESETS.items():
            self.hotkeyCombo.addItem(klabel, kname)
        cur = (self.settings.panic_hotkey or "F11").strip()
        idx = self.hotkeyCombo.findData(cur)
        if idx < 0 and cur:
            self.hotkeyCombo.insertItem(0, f"自定义：{cur}", cur)
            idx = 0
        self.hotkeyCombo.setCurrentIndex(idx if idx >= 0 else 0)
        self.hotkeyCombo.blockSignals(False)

    def _sync_shield_config(self) -> None:
        self._shield.configure(
            cover_image=self.settings.privacy_cover_image,
            fit_mode=self.settings.privacy_cover_fit,
            mute_enabled=bool(self.settings.privacy_mute_game),
            cover_enabled=bool(self.settings.privacy_cover_game),
            hotkey_label=self.settings.panic_hotkey or "F11",
        )

    def _update_cover_button_label(self) -> None:
        img = (self.settings.privacy_cover_image or "").strip()
        if img and Path(img).is_file():
            name = Path(img).name
            short = name if len(name) <= 14 else name[:12] + "…"
            self.btnPickCover.setText(f"遮罩图：{short}")
            self.btnPickCover.setToolTip(f"当前遮罩插图：{img}\n点击更换其他图片")
            self.btnClearCover.setVisible(True)
        else:
            self.btnPickCover.setText("选择遮罩插图…")
            self.btnPickCover.setToolTip("选择一张用于覆盖游戏窗口的自定义插图（PNG / JPG / WEBP）")
            self.btnClearCover.setVisible(False)

    def toggle_privacy_shield(self) -> bool:
        """Toggle per-process game mute + custom image cover (0 game file edits, 0 M4A hot reload)."""
        self._sync_shield_config()
        return self._shield.toggle()

    def shutdown_privacy_shield(self) -> None:
        self._shield.shutdown()

    def _on_shield_state_changed(self, active: bool, msg: str) -> None:
        if active:
            self.btnShieldToggle.setText(f"解除遮罩 ({self.settings.panic_hotkey})")
        else:
            self.btnShieldToggle.setText("开启遮罩（静音+插图）")
        self.summaryLabel.setText(msg)
        self.panicStateChanged.emit(active, 0)

    def _on_hotkey_ui_changed(self) -> None:
        self.settings.panic_hotkey_enabled = self.chkGlobalHotkey.isChecked()
        key = str(self.hotkeyCombo.currentData() or "F11")
        self.settings.panic_hotkey = key
        self.settings.save()
        self._sync_shield_config()
        self.hotkeyConfigChanged.emit()

    def _on_record_custom_hotkey(self) -> None:
        dlg = _HotkeyCaptureDialog(self.settings.panic_hotkey or "F11", parent=self)
        if dlg.exec_() == QDialog.Accepted and dlg.captured_hotkey:
            self.settings.panic_hotkey = dlg.captured_hotkey
            self.settings.panic_hotkey_enabled = True
            self.settings.save()
            self.chkGlobalHotkey.blockSignals(True)
            self.chkGlobalHotkey.setChecked(True)
            self.chkGlobalHotkey.blockSignals(False)
            self._populate_hotkey_combo()
            self._sync_shield_config()
            self.hotkeyConfigChanged.emit()
            self.summaryLabel.setText(f"已绑定自定义隐私遮罩快捷键：「{dlg.captured_hotkey}」")

    def _on_pick_cover_image(self) -> None:
        start_dir = ""
        if self.settings.privacy_cover_image and Path(self.settings.privacy_cover_image).parent.is_dir():
            start_dir = str(Path(self.settings.privacy_cover_image).parent)
        elif self.settings.illust_library_dir and Path(self.settings.illust_library_dir).is_dir():
            start_dir = self.settings.illust_library_dir
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择用于覆盖游戏窗口的自定义插图",
            start_dir,
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp);;所有文件 (*.*)",
        )
        if not path:
            return
        self.settings.privacy_cover_image = path
        self.settings.save()
        self._update_cover_button_label()
        self._sync_shield_config()
        self.summaryLabel.setText(f"已设置自定义遮罩插图：{Path(path).name}（按「{self.settings.panic_hotkey}」即可静音并覆盖游戏）")

    def _on_clear_cover_image(self) -> None:
        self.settings.privacy_cover_image = ""
        self.settings.save()
        self._update_cover_button_label()
        self._sync_shield_config()
        self.summaryLabel.setText("已清除自定义遮罩插图（将使用默认极简深色遮罩）")

    def _on_shield_options_changed(self) -> None:
        self.settings.privacy_mute_game = self.chkMuteGame.isChecked()
        self.settings.privacy_cover_fit = str(self.coverFitCombo.currentData() or "cover")
        self.settings.save()
        self._sync_shield_config()

    def _on_recover_legacy_panic(self) -> None:
        cnt, errs = panic_restore_mods(self.settings.mod_library_dir)
        self.refresh_library()
        if errs:
            QMessageBox.warning(self, "部分模组恢复失败", f"已恢复 {cnt} 个模组，以下失败：\n" + "\n".join(errs[:10]))
        else:
            self.summaryLabel.setText(f"已恢复旧版隐身暂停的全部 {cnt} 个模组并清理旧备份！")

    def _on_relaunch_as_admin(self) -> None:
        main_py = APP_ROOT / "main.py"
        if relaunch_as_admin(str(main_py)):
            from PyQt5.QtWidgets import QApplication

            QApplication.quit()
        else:
            QMessageBox.warning(
                self,
                "提权取消",
                "未能以管理员身份重启，你也可以直接双击目录里的「启动打包工具(管理员).bat」。",
            )

    # ------------------------------------------------------------------
    # Drag & Drop Import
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
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self._import_paths(paths)

    def _import_paths(self, paths: List[str]) -> None:
        target_cat = self.current_target_category()
        imported = 0
        errors: List[str] = []
        for p in paths:
            try:
                import_mod_into_library(p, self.settings.mod_library_dir, category=target_cat, enabled=True)
                imported += 1
            except Exception as exc:
                errors.append(f"{Path(p).name}: {exc}")

        self.refresh_library()
        if errors:
            QMessageBox.warning(
                self,
                "部分导入失败",
                f"成功导入 {imported} 个模组到「{target_cat}」，以下失败：\n" + "\n".join(errors),
            )
        elif imported > 0:
            self.summaryLabel.setText(f"已导入 {imported} 个模组到分类「{target_cat}」")

    # ------------------------------------------------------------------
    # Path Configuration
    # ------------------------------------------------------------------

    def _on_browse_lib_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "选择自定义模组库目录", self.libDirInput.text().strip()
        )
        if folder:
            self.libDirInput.setText(folder)
            self._on_lib_dir_edited()

    def _on_lib_dir_edited(self) -> None:
        new_dir = self.libDirInput.text().strip()
        if not new_dir:
            return
        self.settings.mod_library_dir = new_dir
        self.settings.save()
        Path(new_dir).mkdir(parents=True, exist_ok=True)
        self.refresh_library()

    def _on_browse_m4a_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "选择 M4A 目录（含 M4ALauncher.exe）", self.m4aDirInput.text().strip()
        )
        if folder:
            self.m4aDirInput.setText(folder)
            self._on_m4a_dir_edited()

    def _on_m4a_dir_edited(self) -> None:
        self.settings.m4a_dir = self.m4aDirInput.text().strip()
        self.settings.save()

    def _on_sync_config_clicked(self) -> None:
        ok, msg = sync_m4a_config_paths(
            self.settings.m4a_dir,
            self.settings.mod_library_dir,
            game_root=self.settings.game_root,
        )
        if ok:
            QMessageBox.information(self, "同步成功", msg)
        else:
            QMessageBox.warning(self, "同步失败", msg)

    # ------------------------------------------------------------------
    # Library Scan, Categories & Table Rendering
    # ------------------------------------------------------------------

    def refresh_library(self) -> None:
        self._categories, self._mods = scan_mod_library(self.settings.mod_library_dir)
        self._rebuild_category_list()
        self._rebuild_mod_table()
        self.libraryChanged.emit()

    def refresh_theme_colors(self) -> None:
        """Re-apply theme-aware row and badge tints without rescanning disk."""
        self._rebuild_category_list()
        self._rebuild_mod_table()

    def _rebuild_category_list(self) -> None:
        total = len(self._mods)
        enabled_n = sum(1 for m in self._mods if m.enabled)
        disabled_n = total - enabled_n
        conflict_n = sum(1 for m in self._mods if m.conflict and m.conflict.has_conflict)
        overridden_n = sum(1 for m in self._mods if m.conflict and m.conflict.is_overridden)

        pal = get_ui_palette(self.settings.ui_theme)
        rose_fg = QColor("#b42342") if pal.is_light else QColor("#f48fa2")

        self.catList.blockSignals(True)
        self.catList.clear()

        entries = [
            (_FILTER_ALL, f"全部模组  ({total})"),
            (_FILTER_ENABLED, f"已启用  ({enabled_n})"),
            (_FILTER_DISABLED, f"已停用  ({disabled_n})"),
        ]
        if conflict_n > 0:
            entries.append((_FILTER_CONFLICTS, f"⚠ 冲突模组  ({conflict_n})"))
        elif self._current_filter == _FILTER_CONFLICTS:
            self._current_filter = _FILTER_ALL

        for cat in self._categories:
            cnt = sum(1 for m in self._mods if m.category == cat)
            entries.append((cat, f"{cat}  ({cnt})"))

        select_row = 0
        for row, (key, label) in enumerate(entries):
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, key)
            if key == _FILTER_CONFLICTS:
                item.setForeground(QBrush(rose_fg))
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self.catList.addItem(item)
            if key == self._current_filter:
                select_row = row

        self.catList.setCurrentRow(select_row)
        self.catList.blockSignals(False)

        if conflict_n > 0:
            self.conflictBadgeBtn.setVisible(True)
            self.conflictBadgeBtn.setText(
                f"⚠ 冲突 {conflict_n}（{overridden_n} 被覆盖）· 去处理" if overridden_n > 0 else f"⚠ 冲突 {conflict_n} · 去处理"
            )
            self.conflictBanner.setVisible(True)
            self.conflictBannerLabel.setText(
                f"检测到 {conflict_n} 个模组存在资源重叠（其中 {overridden_n} 个被覆盖）· 可直接取消勾选，或点右侧按钮对比预览图一键决定谁开谁关"
            )
        else:
            self.conflictBadgeBtn.setVisible(False)
            self.conflictBanner.setVisible(False)

        self.activeCountBadge.setText(f"已启用 {enabled_n} / {total}")

        legacy_hidden = is_panic_mode_active(self.settings.mod_library_dir)
        legacy_count = panic_state_count(self.settings.mod_library_dir)
        if legacy_hidden and legacy_count > 0:
            self.btnRecoverLegacyPanic.setVisible(True)
            self.btnRecoverLegacyPanic.setText(f"恢复旧版暂停的 {legacy_count} 个模组")
        else:
            self.btnRecoverLegacyPanic.setVisible(False)

        if not self._shield.is_active:
            conflict_note = (
                f" · 检测到 {conflict_n} 个模组存在资源冲突（其中 {overridden_n} 个被覆盖）"
                if conflict_n > 0
                else ""
            )
            cover_note = (
                f"已选遮罩图：{Path(self.settings.privacy_cover_image).name}"
                if (self.settings.privacy_cover_image and Path(self.settings.privacy_cover_image).is_file())
                else "未选遮罩图（可点上方选择自定义插图）"
            )
            self.summaryLabel.setText(
                f"模组库共 {total} 个模组（{len(self._categories)} 个分类）· 隐私遮罩键「{self.settings.panic_hotkey}」· {cover_note}{conflict_note}"
            )

    def open_conflict_resolver(self, focus_mod_path: Optional[Path] = None) -> None:
        """Open the interactive side-by-side Conflict Resolver dialog."""
        dlg = ConflictResolverDialog(
            library_root=self.settings.mod_library_dir,
            theme_key=self.settings.ui_theme,
            lamp=self._lamp,
            focus_mod_path=focus_mod_path,
            on_changed=self.refresh_library,
            parent=self,
        )
        dlg.exec_()

    def _on_show_conflicts_clicked(self) -> None:
        self._current_filter = _FILTER_CONFLICTS
        for i in range(self.catList.count()):
            if self.catList.item(i).data(Qt.UserRole) == _FILTER_CONFLICTS:
                self.catList.setCurrentRow(i)
                break
        self._rebuild_mod_table()

    def _on_category_selected(self, current: Optional[QListWidgetItem], _prev) -> None:
        if current is None:
            return
        self._current_filter = str(current.data(Qt.UserRole) or _FILTER_ALL)
        self._rebuild_mod_table()

    def _filtered_mods(self) -> List[ManagedModItem]:
        q = self.searchInput.text().strip().lower()
        res: List[ManagedModItem] = []
        for m in self._mods:
            if self._current_filter == _FILTER_ENABLED and not m.enabled:
                continue
            if self._current_filter == _FILTER_DISABLED and m.enabled:
                continue
            if self._current_filter == _FILTER_CONFLICTS and not (m.conflict and m.conflict.has_conflict):
                continue
            if self._current_filter not in (_FILTER_ALL, _FILTER_ENABLED, _FILTER_DISABLED, _FILTER_CONFLICTS):
                if m.category != self._current_filter:
                    continue
            if q:
                conf_txt = m.conflict.detail_tooltip() if (m.conflict and m.conflict.has_conflict) else ""
                hay = f"{m.name} {m.category} {' '.join(m.tags)} {conf_txt}".lower()
                if not all(part in hay for part in q.split()):
                    continue
            res.append(m)
        return res

    def _rebuild_mod_table(self) -> None:
        items = self._filtered_mods()
        self._table_mods = items
        self.modTable.clearContents()
        self.modTable.setRowCount(0)
        self.modTable.setRowCount(len(items))

        pal = get_ui_palette(self.settings.ui_theme)
        if pal.is_light:
            rose_fg = QColor("#b42342")
            rose_bg = QColor(252, 232, 236, 170)
            amber_fg = QColor("#9a5b13")
            amber_bg = QColor(254, 245, 224, 175)
            muted_fg = QColor("#7b7a8c")
            ok_fg = QColor("#3c6e58")
        else:
            rose_fg = QColor("#f593a6")
            rose_bg = QColor(120, 32, 48, 52)
            amber_fg = QColor("#f2c278")
            amber_bg = QColor(118, 84, 26, 48)
            muted_fg = QColor("#848394")
            ok_fg = QColor("#8ec5a8")

        for row, mod in enumerate(items):
            has_conf = bool(mod.conflict and mod.conflict.has_conflict)
            is_overridden = bool(mod.conflict and mod.conflict.is_overridden)
            tip_text = str(mod.path)
            if has_conf and mod.conflict is not None:
                tip_text = f"{mod.conflict.detail_tooltip()}\n\n路径：{mod.path}"

            row_bg: Optional[QBrush] = None
            if is_overridden:
                row_bg = QBrush(rose_bg)
            elif has_conf:
                row_bg = QBrush(amber_bg)

            # Col 0: Enable checkbox
            chk_wrap = QWidget()
            c_lay = QHBoxLayout(chk_wrap)
            c_lay.setContentsMargins(6, 0, 6, 0)
            c_lay.setAlignment(Qt.AlignCenter)
            chk = QCheckBox()
            chk.setChecked(mod.enabled)
            chk.toggled.connect(lambda state, p=mod.path: self._on_toggle_mod(p, state))
            c_lay.addWidget(chk)
            self.modTable.setCellWidget(row, 0, chk_wrap)

            # Col 1: Mod name
            name_item = QTableWidgetItem(mod.name)
            name_item.setToolTip(tip_text)
            if is_overridden:
                name_item.setForeground(QBrush(rose_fg))
            elif not mod.enabled:
                name_item.setForeground(QBrush(muted_fg))
            self.modTable.setItem(row, 1, name_item)

            # Col 2: Status / Conflict indicator
            if not mod.enabled:
                st_item = QTableWidgetItem("已停用")
                st_item.setForeground(QBrush(muted_fg))
            elif has_conf and mod.conflict is not None:
                st_item = QTableWidgetItem(mod.conflict.short_badge())
                st_item.setForeground(QBrush(rose_fg if is_overridden else amber_fg))
                f = st_item.font()
                f.setBold(True)
                st_item.setFont(f)
            else:
                st_item = QTableWidgetItem("正常")
                st_item.setForeground(QBrush(ok_fg))
            st_item.setTextAlignment(Qt.AlignCenter)
            st_item.setToolTip(tip_text)
            self.modTable.setItem(row, 2, st_item)

            # Col 3: Category
            cat_item = QTableWidgetItem(mod.category)
            cat_item.setToolTip(tip_text)
            self.modTable.setItem(row, 3, cat_item)

            # Col 4: Content tags
            tag_item = QTableWidgetItem(" · ".join(mod.tags))
            tag_item.setToolTip(tip_text)
            self.modTable.setItem(row, 4, tag_item)

            # Col 5: Size & file count
            sz_item = QTableWidgetItem(f"{mod.size_text} ({mod.file_count})")
            sz_item.setToolTip(tip_text)
            self.modTable.setItem(row, 5, sz_item)

            if row_bg is not None:
                for col in (1, 2, 3, 4, 5):
                    cell = self.modTable.item(row, col)
                    if cell is not None:
                        cell.setBackground(row_bg)

            # Col 6: Actions (Resolve / Move / Open / Delete)
            act = QWidget()
            a_lay = QHBoxLayout(act)
            a_lay.setContentsMargins(4, 2, 4, 2)
            a_lay.setSpacing(4)

            if has_conf:
                btnResolve = QPushButton("仲裁")
                btnResolve.setObjectName("ConflictBadgeBtn")
                btnResolve.setStyleSheet("padding: 2px 9px; min-height: 18px;")
                btnResolve.setToolTip("对比冲突双方预览图，一键决定谁开谁关")
                btnResolve.clicked.connect(lambda _c=False, p=mod.path: self.open_conflict_resolver(p))
                a_lay.addWidget(btnResolve)

            btnMove = QPushButton("移动分类")
            btnMove.setStyleSheet("padding: 2px 8px;")
            btnMove.clicked.connect(lambda _c=False, m=mod: self._on_move_mod(m))
            a_lay.addWidget(btnMove)

            btnOpen = QPushButton("目录")
            btnOpen.setStyleSheet("padding: 2px 8px;")
            btnOpen.clicked.connect(lambda _c=False, p=mod.path: os.startfile(str(p)))
            a_lay.addWidget(btnOpen)

            btnDel = QPushButton("删除")
            btnDel.setObjectName("DangerBtn")
            btnDel.setStyleSheet("padding: 2px 8px;")
            btnDel.clicked.connect(lambda _c=False, m=mod: self._on_delete_mod(m))
            a_lay.addWidget(btnDel)

            self.modTable.setCellWidget(row, 6, act)
            self.modTable.setRowHeight(row, 36)

    def _on_table_cell_double_clicked(self, row: int, _col: int) -> None:
        mods = getattr(self, "_table_mods", [])
        if not (0 <= row < len(mods)):
            return
        mod = mods[row]
        if mod.conflict and mod.conflict.has_conflict:
            self.open_conflict_resolver(mod.path)

    # ------------------------------------------------------------------
    # Category & Mod Actions
    # ------------------------------------------------------------------

    def _on_create_category(self) -> None:
        name, ok = QInputDialog.getText(self, "新建分类", "请输入新分类名称（如：立绘、小人、语音、常驻）：")
        if not ok or not name.strip():
            return
        try:
            create_category(self.settings.mod_library_dir, name.strip())
            self._current_filter = name.strip()
            self.refresh_library()
        except Exception as exc:
            QMessageBox.warning(self, "创建失败", str(exc))

    def _on_rename_category(self) -> None:
        if self._current_filter in (_FILTER_ALL, _FILTER_ENABLED, _FILTER_DISABLED, _FILTER_CONFLICTS, ROOT_CATEGORY_LABEL):
            QMessageBox.information(self, "提示", "请先在左侧选中一个自定义分类再重命名。")
            return
        new_name, ok = QInputDialog.getText(
            self, "重命名分类", f"将分类「{self._current_filter}」重命名为：", text=self._current_filter
        )
        if not ok or not new_name.strip() or new_name.strip() == self._current_filter:
            return
        try:
            rename_category(self.settings.mod_library_dir, self._current_filter, new_name.strip())
            self._current_filter = new_name.strip()
            self.refresh_library()
        except Exception as exc:
            QMessageBox.warning(self, "重命名失败", str(exc))

    def _on_delete_category(self) -> None:
        if self._current_filter in (_FILTER_ALL, _FILTER_ENABLED, _FILTER_DISABLED, _FILTER_CONFLICTS, ROOT_CATEGORY_LABEL):
            QMessageBox.information(self, "提示", "请先在左侧选中一个空的自定义分类。")
            return
        try:
            delete_category_if_empty(self.settings.mod_library_dir, self._current_filter)
            self._current_filter = _FILTER_ALL
            self.refresh_library()
        except Exception as exc:
            QMessageBox.warning(self, "无法删除分类", str(exc))

    def _on_toggle_mod(self, mod_path: Path, enabled: bool) -> None:
        try:
            set_mod_enabled(mod_path, enabled)
        except Exception as exc:
            QMessageBox.warning(self, "切换状态失败", str(exc))
        self.refresh_library()

    def _batch_toggle_visible(self, enabled: bool) -> None:
        mods = self._filtered_mods()
        errors: List[str] = []
        for m in mods:
            if m.enabled != enabled:
                try:
                    set_mod_enabled(m.path, enabled)
                except Exception as exc:
                    errors.append(f"{m.name}: {exc}")
        self.refresh_library()
        if errors:
            QMessageBox.warning(self, "部分切换失败", "\n".join(errors))

    def _on_move_mod(self, mod: ManagedModItem) -> None:
        choices = [c for c in self._categories if c != ROOT_CATEGORY_LABEL]
        if "默认分类" not in choices:
            choices.append("默认分类")
        choices.append(ROOT_CATEGORY_LABEL)
        cur_idx = choices.index(mod.category) if mod.category in choices else 0
        chosen, ok = QInputDialog.getItem(
            self,
            "移动模组到分类",
            f"选择「{mod.name}」的目标分类（也可直接输入新分类名）：",
            choices,
            cur_idx,
            True,
        )
        if not ok or not chosen.strip():
            return
        try:
            move_mod_to_category(self.settings.mod_library_dir, mod.path, chosen.strip())
            self.refresh_library()
        except Exception as exc:
            QMessageBox.warning(self, "移动失败", str(exc))

    def _on_delete_mod(self, mod: ManagedModItem) -> None:
        ans = QMessageBox.question(
            self,
            "确认删除模组",
            f"确定要从硬盘永久删除模组「{mod.name}」吗？\n路径：{mod.path}",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        try:
            delete_mod_folder(mod.path)
            self.refresh_library()
        except Exception as exc:
            QMessageBox.warning(self, "删除失败", str(exc))
