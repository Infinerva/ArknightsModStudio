"""Full-page Voice & Archive Studio: in-app Archive editor, external WAV integrator & Voice subtitle editor."""

from __future__ import annotations

import copy
import os
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QDragEnterEvent, QDropEvent
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import AppSettings
from app.gamedata import CharacterInfo, GameDataStore
from app.naming import ModTargetSpec
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController
from app.voice_archive_ops import (
    STANDARD_VOICE_SLOTS,
    VOICE_GROUPS,
    VOICE_ORDER_INDEX,
    ArchiveEntry,
    VoiceArchiveBundle,
    VoiceAudioClip,
    VoiceLineEntry,
    create_default_archive_template,
    create_default_voice_lines_template,
    import_voice_and_archive_from_paths,
    serialize_archive_dump,
    serialize_voice_text_dump,
    voice_title_for_id,
)
from app.voice_extractor import (
    ExtractedTextResult,
    ExtractedVoiceResult,
    extract_operator_text_data,
    extract_operator_voice_from_game,
)


def _play_wav_async(path_or_bytes: str | bytes, temp_holder: List[Optional[Path]]) -> None:
    """Play a WAV file asynchronously on Windows via standard-library winsound."""
    try:
        import winsound

        winsound.PlaySound(None, winsound.SND_PURGE)
        if isinstance(path_or_bytes, bytes):
            tmp = Path(tempfile.gettempdir()) / "ak_mod_packer_preview.wav"
            tmp.write_bytes(path_or_bytes)
            temp_holder[0] = tmp
            target = str(tmp)
        else:
            target = str(path_or_bytes)
        winsound.PlaySound(target, winsound.SND_FILENAME | winsound.SND_ASYNC)
    except Exception:
        pass


def _stop_wav() -> None:
    try:
        import winsound

        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


class _VoiceAbExtractWorker(QThread):
    finishedSignal = pyqtSignal(object, str)

    def __init__(
        self,
        game_root: str,
        char_id: str,
        save_root: str,
        voice_group: str,
        skin_key: str = "",
        custom_ab_path: Optional[str] = None,
    ) -> None:
        super().__init__()
        self._game_root = game_root
        self._char_id = char_id
        self._save_root = save_root
        self._voice_group = voice_group
        self._skin_key = skin_key
        self._custom_ab_path = custom_ab_path

    def run(self) -> None:
        try:
            res = extract_operator_voice_from_game(
                game_root=self._game_root,
                char_id=self._char_id,
                save_root=self._save_root,
                voice_group=self._voice_group,
                skin_key=self._skin_key,
                custom_ab_path=self._custom_ab_path,
            )
            self.finishedSignal.emit(res, "")
        except Exception as exc:
            self.finishedSignal.emit(None, str(exc))


class _TextExtractWorker(QThread):
    finishedSignal = pyqtSignal(object, str)

    def __init__(
        self,
        char_id: str,
        save_root: str,
        force_online: bool = False,
    ) -> None:
        super().__init__()
        self._char_id = char_id
        self._save_root = save_root
        self._force_online = force_online

    def run(self) -> None:
        try:
            res = extract_operator_text_data(
                char_id=self._char_id,
                save_root=self._save_root,
                sync_online_if_missing=True,
                force_online=self._force_online,
            )
            self.finishedSignal.emit(res, "")
        except Exception as exc:
            self.finishedSignal.emit(None, str(exc))


class _PickSourceOperatorDialog(QDialog):
    """Searchable dialog to pick ANY operator as the extraction source (e.g. pull another operator's archive/voice)."""

    def __init__(self, characters: List[CharacterInfo], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择提取来源干员")
        self.resize(420, 500)
        self._chars = characters
        self.selected_char: Optional[CharacterInfo] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(8)

        hint = QLabel("选择任意一位干员作为提取源（提取后会载入当前工坊，导出时仍作用于左侧选中的目标干员）。")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.searchInput = QLineEdit()
        self.searchInput.setPlaceholderText("搜索干员名 / ID…")
        self.searchInput.setClearButtonEnabled(True)
        self.searchInput.textChanged.connect(self._refresh)
        lay.addWidget(self.searchInput)

        self.listWidget = QListWidget()
        self.listWidget.itemDoubleClicked.connect(lambda _it: self._confirm())
        lay.addWidget(self.listWidget, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btnCancel = QPushButton("取消")
        btnCancel.clicked.connect(self.reject)
        btnOk = QPushButton("确定选择")
        btnOk.setObjectName("PrimaryBtn")
        btnOk.clicked.connect(self._confirm)
        btn_row.addWidget(btnCancel)
        btn_row.addWidget(btnOk)
        lay.addLayout(btn_row)

        self._refresh()

    def _refresh(self) -> None:
        q = self.searchInput.text().strip()
        self.listWidget.clear()
        for ch in self._chars:
            if not ch.matches(q):
                continue
            item = QListWidgetItem(f"{ch.rarity_stars} {ch.name} · {ch.profession_cn}  ({ch.char_id})")
            item.setData(Qt.UserRole, ch)
            self.listWidget.addItem(item)
        if self.listWidget.count() > 0:
            self.listWidget.setCurrentRow(0)

    def _confirm(self) -> None:
        item = self.listWidget.currentItem()
        if item is not None:
            self.selected_char = item.data(Qt.UserRole)
            self.accept()


class VoiceArchivePanelWidget(QWidget):
    """Full-page Voice & Archive Studio supporting local extraction, in-app archive editing & WAV integration."""

    contentChanged = pyqtSignal()
    extractBusyChanged = pyqtSignal(bool, str)

    def __init__(
        self,
        settings: AppSettings,
        store: GameDataStore,
        spec_provider: Callable[[], Optional[ModTargetSpec]],
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.store = store
        self._spec_provider = spec_provider
        self._lamp = lamp

        self._bundle = VoiceArchiveBundle()
        self._voice_worker: Optional[_VoiceAbExtractWorker] = None
        self._text_worker: Optional[_TextExtractWorker] = None
        self._last_extract_dir: Optional[Path] = None
        self._source_override_char: Optional[CharacterInfo] = None
        self._temp_preview_wav: List[Optional[Path]] = [None]
        self._updating_editor = False

        self.setAcceptDrops(True)
        self._build_ui()
        self._refresh_all_views()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # Top control card
        top_card = FoilCard(self._lamp, show_crop_marks=True)
        tc = QVBoxLayout(top_card)
        tc.setContentsMargins(14, 10, 14, 10)
        tc.setSpacing(8)

        # Row 1: Eyebrow + 3 sub-tab pills + Voice language group + Extract source operator picker
        r1 = QHBoxLayout()
        r1.setSpacing(8)
        eyebrow = QLabel("PLATE 03 · VOICE & ARCHIVE STUDIO")
        eyebrow.setObjectName("ChapterEyebrow")
        r1.addWidget(eyebrow)
        r1.addSpacing(6)

        self._sub_btns: List[FoilButton] = []
        self._sub_group = QButtonGroup(self)
        self._sub_group.setExclusive(True)
        for idx, title in enumerate(("角色档案制作", "语音音频整合 (.wav)", "语音文案编辑")):
            btn = FoilButton(title, variant="slot", lamp=self._lamp)
            btn.setCheckable(True)
            btn.setChecked(idx == 0)
            btn.clicked.connect(lambda _c=False, i=idx: self._switch_subtab(i))
            self._sub_group.addButton(btn)
            self._sub_btns.append(btn)
            r1.addWidget(btn)

        r1.addStretch(1)

        r1.addWidget(QLabel("语音组"))
        self.voiceGroupCombo = QComboBox()
        for gkey, glabel, _gdir in VOICE_GROUPS:
            self.voiceGroupCombo.addItem(glabel, gkey)
        self.voiceGroupCombo.currentIndexChanged.connect(self._on_voice_group_changed)
        r1.addWidget(self.voiceGroupCombo)

        self.btnPickSourceChar = QPushButton("提取源：当前干员")
        self.btnPickSourceChar.setToolTip("可指定其他干员作为提取源，把别的干员的档案/语音快速提取过来修改")
        self.btnPickSourceChar.clicked.connect(self._on_pick_source_operator)
        r1.addWidget(self.btnPickSourceChar)

        self.btnResetSourceChar = QPushButton("重置源")
        self.btnResetSourceChar.setVisible(False)
        self.btnResetSourceChar.clicked.connect(self._on_reset_source_operator)
        r1.addWidget(self.btnResetSourceChar)
        tc.addLayout(r1)

        # Row 2: Export toggles + summary + clear
        r2 = QHBoxLayout()
        r2.setSpacing(10)

        self.chkExportArchive = QCheckBox("导出角色档案")
        self.chkExportArchive.setChecked(True)
        self.chkExportArchive.toggled.connect(self._on_export_flags_changed)
        r2.addWidget(self.chkExportArchive)

        self.chkExportAudio = QCheckBox("导出语音音频")
        self.chkExportAudio.setChecked(True)
        self.chkExportAudio.toggled.connect(self._on_export_flags_changed)
        r2.addWidget(self.chkExportAudio)

        self.chkExportVoiceText = QCheckBox("导出语音文案")
        self.chkExportVoiceText.setChecked(True)
        self.chkExportVoiceText.toggled.connect(self._on_export_flags_changed)
        r2.addWidget(self.chkExportVoiceText)

        self.chkSkinExclusiveVoice = QCheckBox("仅替换皮肤专属语音")
        self.chkSkinExclusiveVoice.setToolTip(
            "仅限 24 源石动态皮等自带独立语音包的皮肤勾选；普通皮肤和精一/精二共用干员原版语音，无需勾选。"
        )
        self.chkSkinExclusiveVoice.setVisible(False)
        self.chkSkinExclusiveVoice.toggled.connect(self._on_export_flags_changed)
        r2.addWidget(self.chkSkinExclusiveVoice)

        self.summaryLabel = QLabel("精一/精二共用同一套语音与档案 · 可点顶部提取或拖入 .wav / .txt / .zip")
        self.summaryLabel.setObjectName("Muted")
        r2.addWidget(self.summaryLabel, 1)

        btnClearAll = QPushButton("清空工坊")
        btnClearAll.setObjectName("DangerBtn")
        btnClearAll.clicked.connect(self.clear_all)
        r2.addWidget(btnClearAll)
        tc.addLayout(r2)
        lay.addWidget(top_card)

        # Sub-pages stack
        self.subStack = QStackedWidget()
        self.subStack.addWidget(self._build_archive_page())
        self.subStack.addWidget(self._build_audio_page())
        self.subStack.addWidget(self._build_voice_text_page())
        lay.addWidget(self.subStack, 1)

    def _build_archive_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # Left card: Archive chapters list
        left_card = FoilCard(self._lamp, show_crop_marks=True)
        left_card.setMinimumWidth(250)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 10, 12, 10)
        l_lay.setSpacing(8)

        lhdr = QHBoxLayout()
        lt = QLabel("档案章节列表")
        lt.setObjectName("SectionTitle")
        lhdr.addWidget(lt)
        lhdr.addStretch(1)
        self.archiveCountBadge = QLabel("0 节")
        self.archiveCountBadge.setObjectName("Badge")
        lhdr.addWidget(self.archiveCountBadge)
        l_lay.addLayout(lhdr)

        self.archiveList = QListWidget()
        self.archiveList.currentRowChanged.connect(self._on_archive_row_changed)
        l_lay.addWidget(self.archiveList, 1)

        btn_row1 = QHBoxLayout()
        btn_row1.setSpacing(6)
        btnNewSec = QPushButton("+ 新增章节")
        btnNewSec.clicked.connect(self._on_add_archive_entry)
        btnDelSec = QPushButton("删除章节")
        btnDelSec.clicked.connect(self._on_delete_archive_entry)
        btn_row1.addWidget(btnNewSec)
        btn_row1.addWidget(btnDelSec)
        l_lay.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        btn_row2.setSpacing(6)
        btnTemplate = QPushButton("标准模板")
        btnTemplate.setToolTip("一键生成 9 节标准明日方舟干员档案模板")
        btnTemplate.clicked.connect(self._on_create_archive_template)
        btnImportTxt = QPushButton("导入 .txt")
        btnImportTxt.clicked.connect(self.trigger_import_files)
        btnSaveTxt = QPushButton("另存 .txt")
        btnSaveTxt.clicked.connect(self._on_save_archive_txt)
        btn_row2.addWidget(btnTemplate)
        btn_row2.addWidget(btnImportTxt)
        btn_row2.addWidget(btnSaveTxt)
        l_lay.addLayout(btn_row2)

        # Right card: Dual src / text editor
        right_card = FoilCard(self._lamp, show_crop_marks=True)
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(14, 10, 14, 12)
        r_lay.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(QLabel("原版标题"))
        self.archTitleSrc = QLineEdit()
        self.archTitleSrc.setReadOnly(True)
        title_row.addWidget(self.archTitleSrc, 1)

        title_row.addWidget(QLabel("修改后标题"))
        self.archTitleText = QLineEdit()
        self.archTitleText.setPlaceholderText("可自定义此章节在游戏内显示的标题…")
        self.archTitleText.textEdited.connect(self._on_archive_editor_changed)
        title_row.addWidget(self.archTitleText, 1)

        btnCopySrc = QPushButton("复制原文到编辑区")
        btnCopySrc.clicked.connect(self._on_copy_archive_src)
        title_row.addWidget(btnCopySrc)
        r_lay.addLayout(title_row)

        vsplit = QSplitter(Qt.Vertical)
        vsplit.setChildrenCollapsible(False)

        src_wrap = QWidget()
        sw_lay = QVBoxLayout(src_wrap)
        sw_lay.setContentsMargins(0, 0, 0, 0)
        sw_lay.setSpacing(4)
        src_lbl = QLabel("原版档案参考 (src)")
        src_lbl.setObjectName("Muted")
        sw_lay.addWidget(src_lbl)
        self.archDetailSrc = QTextEdit()
        self.archDetailSrc.setReadOnly(True)
        self.archDetailSrc.setPlaceholderText("点击顶部「提取原版档案/文案」载入官方原文，或直接点击左侧「生成标准9节模板」开始编写。")
        sw_lay.addWidget(self.archDetailSrc, 1)
        vsplit.addWidget(src_wrap)

        edit_wrap = QWidget()
        ew_lay = QVBoxLayout(edit_wrap)
        ew_lay.setContentsMargins(0, 0, 0, 0)
        ew_lay.setSpacing(4)
        edit_lbl = QLabel("修改后档案正文 (text · 将写入导出 Mod)")
        edit_lbl.setObjectName("SectionTitle")
        ew_lay.addWidget(edit_lbl)
        self.archDetailText = QTextEdit()
        self.archDetailText.setPlaceholderText("在此直接编辑角色档案内容，支持多段落换行；修改后自动标记为已修改。")
        self.archDetailText.textChanged.connect(self._on_archive_editor_changed)
        ew_lay.addWidget(self.archDetailText, 1)
        vsplit.addWidget(edit_wrap)
        vsplit.setSizes([180, 340])

        r_lay.addWidget(vsplit, 1)

        splitter.addWidget(left_card)
        splitter.addWidget(right_card)
        splitter.setSizes([310, 810])
        lay.addWidget(splitter, 1)
        return page

    def _build_audio_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        card = FoilCard(self._lamp, show_crop_marks=True)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(14, 10, 14, 12)
        c_lay.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        tip = QLabel("把外面做好的 .wav 文件（如 任命助理.wav / CN_001.wav）或整个语音文件夹直接拖进来，自动按名称匹配到对应语音槽位！")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        bar.addWidget(tip, 1)

        btnImportFolder = FoilButton("导入语音文件夹…", variant="ring", lamp=self._lamp)
        btnImportFolder.clicked.connect(self._on_import_voice_folder)
        bar.addWidget(btnImportFolder)

        btnImportWavs = QPushButton("导入 .wav / ZIP…")
        btnImportWavs.clicked.connect(self.trigger_import_files)
        bar.addWidget(btnImportWavs)

        btnStopPlay = QPushButton("■ 停止试听")
        btnStopPlay.clicked.connect(_stop_wav)
        bar.addWidget(btnStopPlay)

        self.audioCountBadge = QLabel("已绑定 0 条")
        self.audioCountBadge.setObjectName("StatusPositiveBadge")
        self.audioCountBadge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        bar.addWidget(self.audioCountBadge)
        c_lay.addLayout(bar)

        self.audioTable = QTableWidget(0, 5)
        self.audioTable.setHorizontalHeaderLabels(["导出", "语音 ID", "触发场景", "当前绑定音频 (.wav)", "操作"])
        self.audioTable.verticalHeader().setVisible(False)
        self.audioTable.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.audioTable.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.audioTable.setAlternatingRowColors(False)
        hdr = self.audioTable.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        c_lay.addWidget(self.audioTable, 1)

        lay.addWidget(card, 1)
        return page

    def _build_voice_text_page(self) -> QWidget:
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        left_card = FoilCard(self._lamp, show_crop_marks=True)
        left_card.setMinimumWidth(260)
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(12, 10, 12, 10)
        l_lay.setSpacing(8)

        lhdr = QHBoxLayout()
        lt = QLabel("语音台词列表")
        lt.setObjectName("SectionTitle")
        lhdr.addWidget(lt)
        lhdr.addStretch(1)
        self.vtextCountBadge = QLabel("0 条")
        self.vtextCountBadge.setObjectName("Badge")
        lhdr.addWidget(self.vtextCountBadge)
        l_lay.addLayout(lhdr)

        self.vtextList = QListWidget()
        self.vtextList.currentRowChanged.connect(self._on_vtext_row_changed)
        l_lay.addWidget(self.vtextList, 1)

        brow = QHBoxLayout()
        brow.setSpacing(6)
        btnGen = QPushButton("标准38槽")
        btnGen.setToolTip("生成全部 38 条标准干员语音文案槽位")
        btnGen.clicked.connect(self._on_create_vtext_template)
        btnImp = QPushButton("导入 .txt")
        btnImp.clicked.connect(self.trigger_import_files)
        btnSave = QPushButton("另存 .txt")
        btnSave.clicked.connect(self._on_save_vtext_txt)
        brow.addWidget(btnGen)
        brow.addWidget(btnImp)
        brow.addWidget(btnSave)
        l_lay.addLayout(brow)

        right_card = FoilCard(self._lamp, show_crop_marks=True)
        r_lay = QVBoxLayout(right_card)
        r_lay.setContentsMargins(14, 10, 14, 12)
        r_lay.setSpacing(8)

        top_r = QHBoxLayout()
        self.vtextSlotLabel = QLabel("请从左侧选择一条语音文案")
        self.vtextSlotLabel.setObjectName("SectionTitle")
        top_r.addWidget(self.vtextSlotLabel, 1)
        btnCopyV = QPushButton("复制原文到编辑区")
        btnCopyV.clicked.connect(self._on_copy_vtext_src)
        top_r.addWidget(btnCopyV)
        r_lay.addLayout(top_r)

        lbl_s = QLabel("原版语音文案 (src)")
        lbl_s.setObjectName("Muted")
        r_lay.addWidget(lbl_s)
        self.vtextSrcEdit = QTextEdit()
        self.vtextSrcEdit.setReadOnly(True)
        self.vtextSrcEdit.setMaximumHeight(160)
        r_lay.addWidget(self.vtextSrcEdit)

        lbl_t = QLabel("修改后语音文案 (text · 游戏内看板/语音字幕显示)")
        lbl_t.setObjectName("SectionTitle")
        r_lay.addWidget(lbl_t)
        self.vtextEdit = QTextEdit()
        self.vtextEdit.textChanged.connect(self._on_vtext_editor_changed)
        r_lay.addWidget(self.vtextEdit, 1)

        splitter.addWidget(left_card)
        splitter.addWidget(right_card)
        splitter.setSizes([310, 810])
        lay.addWidget(splitter, 1)
        return page

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_bundle_copy(self) -> VoiceArchiveBundle:
        return copy.deepcopy(self._bundle)

    def has_any_enabled_content(self) -> bool:
        return self._bundle.has_any_content()

    def clear_all(self) -> None:
        _stop_wav()
        self._bundle = VoiceArchiveBundle(voice_group=self._bundle.voice_group)
        self._refresh_all_views()
        self.contentChanged.emit()

    def refresh_target_labels(self) -> None:
        spec = self._spec_provider()
        if self._source_override_char is None:
            cname = spec.char_name if spec else "未选择"
            self.btnPickSourceChar.setText(f"提取源：{cname}")
        is_skin = spec is not None and spec.variant == "skin"
        self.chkSkinExclusiveVoice.setVisible(is_skin)
        if not is_skin and self._bundle.use_skin_voice_key:
            self._bundle.use_skin_voice_key = False
            self.chkSkinExclusiveVoice.blockSignals(True)
            self.chkSkinExclusiveVoice.setChecked(False)
            self.chkSkinExclusiveVoice.blockSignals(False)
        self._refresh_summary()

    def shutdown(self) -> None:
        _stop_wav()

    def _effective_extract_char_id(self) -> Tuple[str, str]:
        """Return (char_id, display_name) for extraction (uses override source operator if set)."""
        if self._source_override_char is not None:
            return self._source_override_char.char_id, self._source_override_char.name
        spec = self._spec_provider()
        if spec is None:
            return "", ""
        return spec.char_id, spec.char_name

    # ------------------------------------------------------------------
    # Top-bar Triggered Actions
    # ------------------------------------------------------------------

    def trigger_extract_voice_from_game(self) -> None:
        self._start_voice_extract(custom_ab_path=None)

    def trigger_extract_voice_from_ab(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要提取语音的 .ab 文件",
            self.settings.game_root,
            "AssetBundle (*.ab *.bundle);;所有文件 (*.*)",
        )
        if path:
            self._start_voice_extract(custom_ab_path=path)

    def trigger_extract_text(self, force_online: bool = False) -> None:
        if self._text_worker is not None and self._text_worker.isRunning():
            return
        cid, cname = self._effective_extract_char_id()
        if not cid:
            QMessageBox.warning(self, "未选择干员", "请先在左侧选择目标干员，或点击「提取源」指定来源干员。")
            return
        self.extractBusyChanged.emit(True, f"正在提取 {cname} 档案/文案…")
        self._text_worker = _TextExtractWorker(
            char_id=cid,
            save_root=self.settings.voice_extract_dir,
            force_online=force_online,
        )
        self._text_worker.finishedSignal.connect(self._on_text_extract_done)
        self._text_worker.start()

    def trigger_import_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "导入语音 (.wav)、档案/文案 (.txt) 或语音 Mod 压缩包 (.zip)",
            str(self._last_extract_dir or self.settings.voice_extract_dir),
            "语音与文本资源 (*.wav *.txt *.zip *.ab);;所有文件 (*.*)",
        )
        if files:
            self._import_paths(files)

    def trigger_open_extract_dir(self) -> None:
        target = self._last_extract_dir or Path(self.settings.voice_extract_dir)
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))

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
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        if not paths:
            return
        event.acceptProposedAction()
        if len(paths) == 1 and Path(paths[0]).is_file() and Path(paths[0]).suffix.lower() == ".ab":
            self._start_voice_extract(custom_ab_path=paths[0])
            return
        self._import_paths(paths)

    def _on_import_voice_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "选择存放 .wav 语音文件的文件夹",
            str(self._last_extract_dir or self.settings.voice_extract_dir),
        )
        if folder:
            self._import_paths([folder])

    def _import_paths(self, paths: List[str]) -> None:
        try:
            imported, notes = import_voice_and_archive_from_paths(paths)
        except Exception as exc:
            QMessageBox.critical(self, "导入失败", str(exc))
            return

        changed = False
        if imported.archive_entries:
            self._bundle.archive_entries = imported.archive_entries
            self._bundle.archive_enabled = True
            changed = True
        if imported.voice_lines:
            self._bundle.voice_lines = imported.voice_lines
            self._bundle.voice_text_enabled = True
            changed = True
        if imported.voice_clips:
            self._bundle.voice_clips.update(imported.voice_clips)
            self._bundle.voice_audio_enabled = True
            if imported.voice_group:
                self._bundle.voice_group = imported.voice_group
                idx = self.voiceGroupCombo.findData(imported.voice_group)
                if idx >= 0:
                    self.voiceGroupCombo.blockSignals(True)
                    self.voiceGroupCombo.setCurrentIndex(idx)
                    self.voiceGroupCombo.blockSignals(False)
            changed = True

        if not changed:
            QMessageBox.information(
                self,
                "未识别到资源",
                "请导入 .wav 语音文件、M4A 分组文本 .txt（档案或语音文案），或语音/档案 Mod 压缩包 .zip。",
            )
            return

        # Jump to the most relevant sub-tab
        if imported.voice_clips and not imported.archive_entries:
            self._switch_subtab(1)
        elif imported.archive_entries:
            self._switch_subtab(0)
        elif imported.voice_lines:
            self._switch_subtab(2)

        self._refresh_all_views()
        self.contentChanged.emit()
        if notes:
            self.summaryLabel.setText(" · ".join(notes))

    # ------------------------------------------------------------------
    # Extraction Workers
    # ------------------------------------------------------------------

    def _start_voice_extract(self, custom_ab_path: Optional[str]) -> None:
        if self._voice_worker is not None and self._voice_worker.isRunning():
            return
        cid, cname = self._effective_extract_char_id()
        if not cid and not custom_ab_path:
            QMessageBox.warning(self, "未选择干员", "请先在左侧选择目标干员，或点击「提取源」指定来源干员。")
            return
        game_root = self.settings.game_root
        if not custom_ab_path and not (Path(game_root) / "Arknights_Data").is_dir():
            QMessageBox.warning(
                self,
                "未配置游戏目录",
                "请先在「小人 / 动态工坊」配置包含 Arknights_Data 的明日方舟游戏目录，或点击顶部「从 .ab 提取」。",
            )
            return

        spec = self._spec_provider()
        skin_key = ""
        if self._source_override_char is None and spec is not None and spec.variant == "skin":
            skin_key = spec.resolved_skin_key

        vgroup = str(self.voiceGroupCombo.currentData() or "Voice_CN")
        self.extractBusyChanged.emit(True, f"正在解包 {cname or '自定义AB'} 语音…")
        self._voice_worker = _VoiceAbExtractWorker(
            game_root=game_root,
            char_id=cid or "custom",
            save_root=self.settings.voice_extract_dir,
            voice_group=vgroup,
            skin_key=skin_key,
            custom_ab_path=custom_ab_path,
        )
        self._voice_worker.finishedSignal.connect(self._on_voice_extract_done)
        self._voice_worker.start()

    def _on_voice_extract_done(self, res: Optional[ExtractedVoiceResult], err: str) -> None:
        self.extractBusyChanged.emit(False, "")
        if err or res is None:
            QMessageBox.warning(self, "提取原版语音失败", err or "未知错误")
            return

        self._bundle.voice_clips.update(res.clips)
        self._bundle.voice_group = res.voice_group
        self._bundle.voice_audio_enabled = True
        self._last_extract_dir = res.saved_dir
        self._switch_subtab(1)
        self._refresh_all_views()
        self.contentChanged.emit()

        msg = (
            f"已成功解包 {len(res.clips)} 条原版语音 (.wav)！\n"
            f"语种分组：{res.voice_group}\n"
            f"保存目录：{res.saved_dir}\n\n"
            f"你可以在下方列表直接点击「▶ 试听」，或用外部软件改完 .wav 后直接拖回这里替换整合导出！"
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("语音提取成功")
        box.setText(msg)
        open_btn = box.addButton("打开提取目录", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec_()
        if box.clickedButton() == open_btn:
            self.trigger_open_extract_dir()

    def _on_text_extract_done(self, res: Optional[ExtractedTextResult], err: str) -> None:
        self.extractBusyChanged.emit(False, "")
        if err or res is None:
            QMessageBox.warning(self, "提取原版档案/文案失败", err or "未知错误")
            return

        if res.archive_entries:
            self._bundle.archive_entries = res.archive_entries
            self._bundle.archive_enabled = True
        if res.voice_lines:
            self._bundle.voice_lines = res.voice_lines
            self._bundle.voice_text_enabled = True
        if res.saved_dir:
            self._last_extract_dir = res.saved_dir

        self._refresh_all_views()
        self.contentChanged.emit()

        if res.archive_entries or res.voice_lines:
            QMessageBox.information(
                self,
                "提取完成",
                f"已提取并载入：{res.source_note}\n\n"
                f"现在可以直接在「角色档案制作」和「语音文案编辑」里修改内容，然后点底部「一键打包导出 Mod」即可！",
            )
        else:
            QMessageBox.warning(self, "未找到数据", res.source_note)

    # ------------------------------------------------------------------
    # Sub-tab, Source Picker & Export Toggles
    # ------------------------------------------------------------------

    def _switch_subtab(self, idx: int) -> None:
        self.subStack.setCurrentIndex(idx)
        for i, btn in enumerate(self._sub_btns):
            btn.blockSignals(True)
            btn.setChecked(i == idx)
            btn.blockSignals(False)

    def _on_voice_group_changed(self, _idx: int) -> None:
        gkey = self.voiceGroupCombo.currentData()
        if gkey:
            self._bundle.voice_group = str(gkey)
            self.contentChanged.emit()

    def _on_pick_source_operator(self) -> None:
        if not self.store.characters:
            QMessageBox.information(self, "尚未加载干员表", "请先加载干员名册后再选择来源干员。")
            return
        dlg = _PickSourceOperatorDialog(self.store.characters, parent=self)
        if dlg.exec_() == QDialog.Accepted and dlg.selected_char is not None:
            self._source_override_char = dlg.selected_char
            self.btnPickSourceChar.setText(f"提取源：{dlg.selected_char.name}")
            self.btnResetSourceChar.setVisible(True)

    def _on_reset_source_operator(self) -> None:
        self._source_override_char = None
        self.btnResetSourceChar.setVisible(False)
        self.refresh_target_labels()

    def _on_export_flags_changed(self) -> None:
        self._bundle.archive_enabled = self.chkExportArchive.isChecked()
        self._bundle.voice_audio_enabled = self.chkExportAudio.isChecked()
        self._bundle.voice_text_enabled = self.chkExportVoiceText.isChecked()
        self._bundle.use_skin_voice_key = self.chkSkinExclusiveVoice.isChecked()
        self._refresh_summary()
        self.contentChanged.emit()

    # ------------------------------------------------------------------
    # Archive Editor Handlers
    # ------------------------------------------------------------------

    def _refresh_archive_list(self, keep_row: Optional[int] = None) -> None:
        cur = keep_row if keep_row is not None else self.archiveList.currentRow()
        self.archiveList.blockSignals(True)
        self.archiveList.clear()
        for idx, ent in enumerate(self._bundle.archive_entries):
            mark = "● " if ent.is_modified else ""
            title = ent.title_text or ent.entry_title or f"章节 {idx}"
            self.archiveList.addItem(f"{mark}{idx:02d} · {title}")
        self.archiveList.blockSignals(False)
        self.archiveCountBadge.setText(f"{len(self._bundle.archive_entries)} 节")

        if self._bundle.archive_entries:
            target = max(0, min(cur if cur >= 0 else 0, len(self._bundle.archive_entries) - 1))
            self.archiveList.setCurrentRow(target)
            self._load_archive_row_into_editor(target)
        else:
            self._updating_editor = True
            self.archTitleSrc.clear()
            self.archTitleText.clear()
            self.archDetailSrc.clear()
            self.archDetailText.clear()
            self._updating_editor = False

    def _on_archive_row_changed(self, row: int) -> None:
        self._load_archive_row_into_editor(row)

    def _load_archive_row_into_editor(self, row: int) -> None:
        if not (0 <= row < len(self._bundle.archive_entries)):
            return
        ent = self._bundle.archive_entries[row]
        self._updating_editor = True
        self.archTitleSrc.setText(ent.title_src)
        self.archTitleText.setText(ent.title_text)
        self.archDetailSrc.setPlainText(ent.detail_src)
        self.archDetailText.setPlainText(ent.detail_text)
        self._updating_editor = False

    def _on_archive_editor_changed(self) -> None:
        if self._updating_editor:
            return
        row = self.archiveList.currentRow()
        if not (0 <= row < len(self._bundle.archive_entries)):
            return
        ent = self._bundle.archive_entries[row]
        ent.title_text = self.archTitleText.text()
        ent.detail_text = self.archDetailText.toPlainText()
        item = self.archiveList.item(row)
        if item is not None:
            mark = "● " if ent.is_modified else ""
            item.setText(f"{mark}{row:02d} · {ent.title_text or ent.entry_title}")
        self._refresh_summary()
        self.contentChanged.emit()

    def _on_copy_archive_src(self) -> None:
        row = self.archiveList.currentRow()
        if not (0 <= row < len(self._bundle.archive_entries)):
            return
        ent = self._bundle.archive_entries[row]
        self.archTitleText.setText(ent.title_src)
        self.archDetailText.setPlainText(ent.detail_src)
        self._on_archive_editor_changed()

    def _on_add_archive_entry(self) -> None:
        idx = len(self._bundle.archive_entries)
        title = f"自定义档案{idx + 1}"
        self._bundle.archive_entries.append(
            ArchiveEntry(
                bar=0,
                entry=idx,
                entry_title=title,
                title_src=title,
                title_text=title,
                detail_src="",
                detail_text="",
            )
        )
        self._refresh_archive_list(keep_row=idx)
        self._refresh_summary()
        self.contentChanged.emit()

    def _on_delete_archive_entry(self) -> None:
        row = self.archiveList.currentRow()
        if 0 <= row < len(self._bundle.archive_entries):
            self._bundle.archive_entries.pop(row)
            self._refresh_archive_list(keep_row=max(0, row - 1))
            self._refresh_summary()
            self.contentChanged.emit()

    def _on_create_archive_template(self) -> None:
        spec = self._spec_provider()
        cname = spec.char_name if spec else "干员"
        self._bundle.archive_entries = create_default_archive_template(cname)
        self._bundle.archive_enabled = True
        self._refresh_archive_list(keep_row=0)
        self._refresh_summary()
        self.contentChanged.emit()

    def _on_save_archive_txt(self) -> None:
        if not self._bundle.archive_entries:
            QMessageBox.information(self, "档案为空", "当前没有可保存的档案章节。")
            return
        spec = self._spec_provider()
        cid = spec.char_id if spec else "char_custom"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存 M4A 档案文本 (.txt)",
            str(Path(self.settings.output_dir) / f"{cid}.txt"),
            "文本文件 (*.txt)",
        )
        if path:
            Path(path).write_text(
                serialize_archive_dump(cid, self._bundle.archive_entries), encoding="utf-8"
            )
            QMessageBox.information(self, "保存成功", f"已导出 M4A 档案文本：\n{path}")

    # ------------------------------------------------------------------
    # Voice Audio Table Handlers
    # ------------------------------------------------------------------

    def _refresh_audio_table(self) -> None:
        all_ids: List[str] = [vid for vid, _, _ in STANDARD_VOICE_SLOTS]
        for vid in sorted(self._bundle.voice_clips.keys()):
            if vid not in all_ids:
                all_ids.append(vid)

        self.audioTable.clearContents()
        self.audioTable.setRowCount(0)
        self.audioTable.setRowCount(len(all_ids))
        bound_count = 0
        for row, vid in enumerate(all_ids):
            clip = self._bundle.voice_clips.get(vid)
            if clip and clip.enabled:
                bound_count += 1

            # Col 0: Export checkbox
            chk_wrap = QWidget()
            c_lay = QHBoxLayout(chk_wrap)
            c_lay.setContentsMargins(6, 0, 6, 0)
            c_lay.setAlignment(Qt.AlignCenter)
            chk = QCheckBox()
            chk.setEnabled(clip is not None)
            chk.setChecked(bool(clip and clip.enabled))
            chk.toggled.connect(lambda state, v=vid: self._on_audio_slot_toggled(v, state))
            c_lay.addWidget(chk)
            self.audioTable.setCellWidget(row, 0, chk_wrap)

            # Col 1 & 2: ID and scene title
            self.audioTable.setItem(row, 1, QTableWidgetItem(vid))
            self.audioTable.setItem(row, 2, QTableWidgetItem(voice_title_for_id(vid)))

            # Col 3: Bound filename & size
            if clip is not None:
                kb = clip.size_bytes() / 1024.0
                sz = f"{kb / 1024.0:.2f} MB" if kb >= 1024 else f"{kb:.0f} KB"
                self.audioTable.setItem(row, 3, QTableWidgetItem(f"{clip.filename}  ({sz})"))
            else:
                self.audioTable.setItem(row, 3, QTableWidgetItem("— 未绑定（保留原版）—"))

            # Col 4: Play / Pick / Clear buttons
            act = QWidget()
            a_lay = QHBoxLayout(act)
            a_lay.setContentsMargins(4, 2, 4, 2)
            a_lay.setSpacing(4)

            btnPlay = QPushButton("▶")
            btnPlay.setFixedWidth(34)
            btnPlay.setStyleSheet("padding: 2px 4px;")
            btnPlay.setEnabled(clip is not None)
            btnPlay.setToolTip("试听此条语音")
            btnPlay.clicked.connect(lambda _c=False, v=vid: self._on_play_clip(v))
            a_lay.addWidget(btnPlay)

            btnPick = QPushButton("选文件")
            btnPick.setStyleSheet("padding: 2px 8px;")
            btnPick.clicked.connect(lambda _c=False, v=vid: self._on_pick_clip_wav(v))
            a_lay.addWidget(btnPick)

            btnRm = QPushButton("移除")
            btnRm.setStyleSheet("padding: 2px 8px;")
            btnRm.setEnabled(clip is not None)
            btnRm.clicked.connect(lambda _c=False, v=vid: self._on_remove_clip(v))
            a_lay.addWidget(btnRm)

            self.audioTable.setCellWidget(row, 4, act)
            self.audioTable.setRowHeight(row, 34)

        self.audioCountBadge.setText(f"已绑定 {bound_count} 条")

    def _on_audio_slot_toggled(self, vid: str, checked: bool) -> None:
        clip = self._bundle.voice_clips.get(vid)
        if clip is not None:
            clip.enabled = checked
            self._refresh_summary()
            self.contentChanged.emit()

    def _on_play_clip(self, vid: str) -> None:
        clip = self._bundle.voice_clips.get(vid)
        if clip is None:
            return
        if clip.source_path and Path(clip.source_path).is_file():
            _play_wav_async(clip.source_path, self._temp_preview_wav)
        elif clip.wav_bytes:
            _play_wav_async(clip.wav_bytes, self._temp_preview_wav)

    def _on_pick_clip_wav(self, vid: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"为 {vid} ({voice_title_for_id(vid)}) 选择 WAV 音频",
            str(self._last_extract_dir or self.settings.voice_extract_dir),
            "WAV 音频 (*.wav)",
        )
        if not path:
            return
        p = Path(path)
        self._bundle.voice_clips[vid] = VoiceAudioClip(
            voice_id=vid,
            filename=p.name,
            source_path=str(p),
            wav_bytes=None,
            enabled=True,
        )
        self._refresh_audio_table()
        self._refresh_summary()
        self.contentChanged.emit()

    def _on_remove_clip(self, vid: str) -> None:
        if vid in self._bundle.voice_clips:
            del self._bundle.voice_clips[vid]
            self._refresh_audio_table()
            self._refresh_summary()
            self.contentChanged.emit()

    # ------------------------------------------------------------------
    # Voice Subtitle Text Handlers
    # ------------------------------------------------------------------

    def _refresh_vtext_list(self, keep_row: Optional[int] = None) -> None:
        cur = keep_row if keep_row is not None else self.vtextList.currentRow()
        self.vtextList.blockSignals(True)
        self.vtextList.clear()
        for vl in self._bundle.voice_lines:
            mark = "● " if vl.is_modified else ""
            self.vtextList.addItem(f"{mark}{vl.voice_id} · {vl.voice_title}")
        self.vtextList.blockSignals(False)
        self.vtextCountBadge.setText(f"{len(self._bundle.voice_lines)} 条")

        if self._bundle.voice_lines:
            target = max(0, min(cur if cur >= 0 else 0, len(self._bundle.voice_lines) - 1))
            self.vtextList.setCurrentRow(target)
            self._load_vtext_row(target)
        else:
            self._updating_editor = True
            self.vtextSlotLabel.setText("请先点击顶部「提取原版档案/文案」或下方「生成38条标准槽」")
            self.vtextSrcEdit.clear()
            self.vtextEdit.clear()
            self._updating_editor = False

    def _on_vtext_row_changed(self, row: int) -> None:
        self._load_vtext_row(row)

    def _load_vtext_row(self, row: int) -> None:
        if not (0 <= row < len(self._bundle.voice_lines)):
            return
        vl = self._bundle.voice_lines[row]
        self._updating_editor = True
        self.vtextSlotLabel.setText(f"{vl.voice_id} · {vl.voice_title}")
        self.vtextSrcEdit.setPlainText(vl.src)
        self.vtextEdit.setPlainText(vl.text)
        self._updating_editor = False

    def _on_vtext_editor_changed(self) -> None:
        if self._updating_editor:
            return
        row = self.vtextList.currentRow()
        if not (0 <= row < len(self._bundle.voice_lines)):
            return
        vl = self._bundle.voice_lines[row]
        vl.text = self.vtextEdit.toPlainText()
        item = self.vtextList.item(row)
        if item is not None:
            mark = "● " if vl.is_modified else ""
            item.setText(f"{mark}{vl.voice_id} · {vl.voice_title}")
        self._refresh_summary()
        self.contentChanged.emit()

    def _on_copy_vtext_src(self) -> None:
        row = self.vtextList.currentRow()
        if 0 <= row < len(self._bundle.voice_lines):
            self.vtextEdit.setPlainText(self._bundle.voice_lines[row].src)
            self._on_vtext_editor_changed()

    def _on_create_vtext_template(self) -> None:
        spec = self._spec_provider()
        cid = spec.char_id if spec else ""
        self._bundle.voice_lines = create_default_voice_lines_template(cid)
        self._bundle.voice_text_enabled = True
        self._refresh_vtext_list(keep_row=0)
        self._refresh_summary()
        self.contentChanged.emit()

    def _on_save_vtext_txt(self) -> None:
        if not self._bundle.voice_lines:
            QMessageBox.information(self, "文案为空", "当前没有可保存的语音文案。")
            return
        spec = self._spec_provider()
        cid = spec.char_id if spec else "char_custom"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存 M4A 语音文案 (.txt)",
            str(Path(self.settings.output_dir) / f"{cid}_voice.txt"),
            "文本文件 (*.txt)",
        )
        if path:
            Path(path).write_text(
                serialize_voice_text_dump(cid, self._bundle.voice_lines), encoding="utf-8"
            )
            QMessageBox.information(self, "保存成功", f"已导出 M4A 语音文案：\n{path}")

    # ------------------------------------------------------------------
    # Refresh Helpers
    # ------------------------------------------------------------------

    def _refresh_all_views(self) -> None:
        self.chkExportArchive.blockSignals(True)
        self.chkExportAudio.blockSignals(True)
        self.chkExportVoiceText.blockSignals(True)
        self.chkExportArchive.setChecked(self._bundle.archive_enabled)
        self.chkExportAudio.setChecked(self._bundle.voice_audio_enabled)
        self.chkExportVoiceText.setChecked(self._bundle.voice_text_enabled)
        self.chkExportArchive.blockSignals(False)
        self.chkExportAudio.blockSignals(False)
        self.chkExportVoiceText.blockSignals(False)

        self._refresh_archive_list()
        self._refresh_audio_table()
        self._refresh_vtext_list()
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        a_n = len(self._bundle.archive_entries)
        a_mod = sum(1 for e in self._bundle.archive_entries if e.is_modified)
        w_n = sum(1 for c in self._bundle.voice_clips.values() if c.enabled)
        v_n = len(self._bundle.voice_lines)
        v_mod = sum(1 for v in self._bundle.voice_lines if v.is_modified)

        if a_n == 0 and w_n == 0 and v_n == 0:
            self.summaryLabel.setText("精一/精二共用同一套原版语音与档案 · 可点顶部提取或拖入 .wav / .txt / .zip")
            return
        parts = []
        if a_n:
            parts.append(f"档案 {a_n} 节（已改 {a_mod}）")
        if w_n:
            parts.append(f"语音音频 {w_n} 条")
        if v_n:
            parts.append(f"语音文案 {v_n} 条（已改 {v_mod}）")
        self.summaryLabel.setText(" · ".join(parts))
