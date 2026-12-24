"""Operator Kit Studio panel (PLATE 06): Skill Icons (.ab spritepack) + Token/Skill/Module Display Text."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import AppSettings
from app.exporter import sanitize_filename
from app.image_ops import load_rgba_image
from app.naming import ModTargetSpec
from app.operator_kit_ops import (
    DirectMatchRule,
    OperatorKitData,
    OperatorKitStore,
    OperatorSkillInfo,
    SkillIconIndex,
    render_skill_description,
    render_skill_description_variants,
    skill_rank_label,
)
from app.ui.crop_canvas import ImageDropPreview
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController


class _SkillIconExtractWorker(QThread):
    finishedSignal = pyqtSignal(str, object, str)

    def __init__(
        self,
        game_root: str,
        index: SkillIconIndex,
        char_id: str,
        tex_names: List[str],
    ) -> None:
        super().__init__()
        self._game_root = game_root
        self._index = index
        self._char_id = char_id
        self._tex_names = tex_names

    def run(self) -> None:
        try:
            out: Dict[str, Image.Image] = {}
            for tn in self._tex_names:
                img = self._index.extract_icon(self._game_root, tn)
                if img is not None:
                    out[tn.lower()] = img
            self.finishedSignal.emit(self._char_id, out, "")
        except Exception as exc:
            self.finishedSignal.emit(self._char_id, {}, str(exc))


class _SkillIconCard(QFrame):
    """One skill icon card displaying original 128x128 icon + drop/pick replacement."""

    replacedSignal = pyqtSignal(str, object, str)  # texture_name, Image, label
    revertedSignal = pyqtSignal(str)
    exportOrigSignal = pyqtSignal(str, object)

    def __init__(
        self,
        skill: OperatorSkillInfo,
        skill_idx: int,
        *,
        lamp: Optional[FoilLampController] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SubCard")
        self.skill = skill
        self.tex_name = skill.texture_name
        self._orig_img: Optional[Image.Image] = None
        self._rep_img: Optional[Image.Image] = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        title = QLabel(f"技能 {skill_idx + 1} · {skill.name}")
        title.setObjectName("SectionTitle")
        lay.addWidget(title)

        id_lbl = QLabel(f"图标 ID：{self.tex_name}")
        id_lbl.setObjectName("Muted")
        lay.addWidget(id_lbl)

        prev_row = QHBoxLayout()
        prev_row.setSpacing(10)

        self.origPreview = ImageDropPreview(placeholder="原版图标\n(点提取加载)")
        self.origPreview.setAcceptDrops(False)
        self.origPreview.setFixedSize(124, 124)
        prev_row.addWidget(self.origPreview)

        arrow = QLabel("→")
        arrow.setObjectName("SectionTitle")
        arrow.setAlignment(Qt.AlignCenter)
        prev_row.addWidget(arrow)

        self.repPreview = ImageDropPreview(placeholder="拖入 PNG\n替换图标")
        self.repPreview.setFixedSize(124, 124)
        self.repPreview.fileDropped.connect(self._on_file_dropped)
        prev_row.addWidget(self.repPreview)
        prev_row.addStretch(1)
        lay.addLayout(prev_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btnPick = FoilButton("选择替换 PNG", variant="light", lamp=lamp)
        btnPick.clicked.connect(self._on_pick_file)
        btnExport = FoilButton("导出原图", variant="ring", lamp=lamp)
        btnExport.clicked.connect(self._on_export_orig)
        btnRevert = FoilButton("还原", variant="ring", lamp=lamp)
        btnRevert.clicked.connect(self._on_revert)
        btn_row.addWidget(btnPick)
        btn_row.addWidget(btnExport)
        btn_row.addWidget(btnRevert)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

    def set_original_image(self, img: Optional[Image.Image]) -> None:
        self._orig_img = img
        self.origPreview.set_pil_image(img)

    def set_replacement_image(self, img: Optional[Image.Image]) -> None:
        self._rep_img = img
        self.repPreview.set_pil_image(img)

    def _on_pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            f"选择技能图标替换图 → {self.skill.name}",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self._on_file_dropped(path)

    def _on_file_dropped(self, path: str) -> None:
        try:
            img = load_rgba_image(path)
        except Exception as exc:
            QMessageBox.warning(self, "读取图片失败", str(exc))
            return
        self._rep_img = img
        self.repPreview.set_pil_image(img)
        self.replacedSignal.emit(self.tex_name, img, f"{self.skill.name} ({self.tex_name})")

    def _on_revert(self) -> None:
        self._rep_img = None
        self.repPreview.set_pil_image(None)
        self.revertedSignal.emit(self.tex_name)

    def _on_export_orig(self) -> None:
        if self._orig_img is None:
            QMessageBox.information(self, "尚未提取", "请先点击上方「提取当前干员技能图标」。")
            return
        self.exportOrigSignal.emit(self.tex_name, self._orig_img)


class OperatorKitPanelWidget(QWidget):
    """Full-page Operator Kit Studio synced with the left Operator Sidebar."""

    contentChanged = pyqtSignal()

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

        self.kit_store = OperatorKitStore()
        self.icon_index = SkillIconIndex()

        self._current_kit: Optional[OperatorKitData] = None
        self._icon_cards: List[_SkillIconCard] = []
        self._orig_icons_cache: Dict[str, Image.Image] = {}
        # Persistent icon replacements (supports multi-operator batching into skill_icons_N.ab!)
        self._icon_replacements: Dict[str, Image.Image] = {}
        self._icon_replacement_labels: Dict[str, str] = {}
        # Persistent text edits keyed by (char_id, field_key) -> (label, src_list, new_text, mode)
        self._text_edits: Dict[Tuple[str, str], Tuple[str, List[str], str, str]] = {}
        self._worker: Optional[_SkillIconExtractWorker] = None
        self._updating_ui: bool = False

        self._build_ui()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        # Top sub-navigation bar
        top_card = FoilCard(self.lamp, show_crop_marks=True)
        t_lay = QHBoxLayout(top_card)
        t_lay.setContentsMargins(14, 10, 14, 10)
        t_lay.setSpacing(8)

        eyebrow = QLabel("PLATE 06 · OPERATOR KIT STUDIO")
        eyebrow.setObjectName("ChapterEyebrow")
        t_lay.addWidget(eyebrow)

        self.btnSubIcons = FoilButton("技能图标", variant="mode", lamp=self.lamp)
        self.btnSubSkillText = FoilButton("技能描述", variant="mode", lamp=self.lamp)
        self.btnSubToken = FoilButton("干员信物", variant="mode", lamp=self.lamp)
        self.btnSubModule = FoilButton("干员模组", variant="mode", lamp=self.lamp)
        self._sub_btns = [self.btnSubIcons, self.btnSubSkillText, self.btnSubToken, self.btnSubModule]
        for idx, b in enumerate(self._sub_btns):
            b.setCheckable(True)
            b.setChecked(idx == 0)
            b.clicked.connect(lambda _=False, i=idx: self._switch_subtab(i))
            t_lay.addWidget(b)

        t_lay.addStretch(1)

        self.summaryBadge = QLabel("待导出：0 图标 · 0 条文案")
        self.summaryBadge.setObjectName("Badge")
        t_lay.addWidget(self.summaryBadge)

        outer.addWidget(top_card)

        # Stacked sub-pages
        self.subStack = QStackedWidget()
        self.subStack.addWidget(self._build_skill_icons_page())
        self.subStack.addWidget(self._build_skill_text_page())
        self.subStack.addWidget(self._build_token_page())
        self.subStack.addWidget(self._build_module_page())
        outer.addWidget(self.subStack, 1)

    def _build_skill_icons_page(self) -> QWidget:
        card = FoilCard(self.lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        self.iconTargetTitle = QLabel("当前干员技能图标")
        self.iconTargetTitle.setObjectName("SectionTitle")
        head.addWidget(self.iconTargetTitle)
        head.addStretch(1)
        self.iconStatusLabel = QLabel("点击「提取技能图标」按需从本地 skill_icons_*.ab 读取")
        self.iconStatusLabel.setObjectName("Muted")
        head.addWidget(self.iconStatusLabel)
        lay.addLayout(head)

        tip = QLabel(
            "安全说明：技能图标导出为独立副本 skill_icons_N.ab（M4A 原生 ui_kind=spritepack），绝不修改游戏本体文件；"
            "支持一次替换多位干员的技能图标并合并打包进同一个 Mod，避免同包冲突。"
        )
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("background: transparent;")
        self.iconCardsHost = QWidget()
        self.iconCardsHost.setStyleSheet("background: transparent;")
        self.iconCardsLayout = QVBoxLayout(self.iconCardsHost)
        self.iconCardsLayout.setContentsMargins(0, 0, 4, 0)
        self.iconCardsLayout.setSpacing(10)
        self.iconCardsLayout.addStretch(1)
        scroll.setWidget(self.iconCardsHost)
        lay.addWidget(scroll, 1)

        return card

    def _build_skill_text_page(self) -> QWidget:
        card = FoilCard(self.lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        tip = QLabel(
            "仅替换游戏界面显示文案（M4A direct_match），不触碰任何战斗数值与逻辑，100% 安全无风险。"
        )
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        sel_row.addWidget(QLabel("选择技能"))
        self.skillCombo = QComboBox()
        self.skillCombo.setMinimumWidth(220)
        self.skillCombo.currentIndexChanged.connect(self._on_skill_selection_changed)
        sel_row.addWidget(self.skillCombo)

        sel_row.addWidget(QLabel("预览等级"))
        self.skillRankCombo = QComboBox()
        self.skillRankCombo.setMinimumWidth(110)
        self.skillRankCombo.currentIndexChanged.connect(self._on_skill_rank_changed)
        sel_row.addWidget(self.skillRankCombo)

        self.chkAllRanks = QCheckBox("同步覆盖全部等级 (Lv.1~专三)")
        self.chkAllRanks.setChecked(True)
        self.chkAllRanks.toggled.connect(self._on_skill_text_edited)
        sel_row.addWidget(self.chkAllRanks)

        self.chkRichCompat = QCheckBox("兼容富文本高亮")
        self.chkRichCompat.setChecked(True)
        self.chkRichCompat.setToolTip("同时生成带游戏颜色标签与纯文本两条严格匹配规则，确保游戏内稳定命中")
        self.chkRichCompat.toggled.connect(self._on_skill_text_edited)
        sel_row.addWidget(self.chkRichCompat)

        sel_row.addStretch(1)
        lay.addLayout(sel_row)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_row.addWidget(QLabel("技能名称"))
        self.skillNameOrig = QLineEdit()
        self.skillNameOrig.setReadOnly(True)
        self.skillNameOrig.setPlaceholderText("原版技能名称")
        name_row.addWidget(self.skillNameOrig, 1)
        name_row.addWidget(QLabel("→ 改为"))
        self.skillNameEdit = QLineEdit()
        self.skillNameEdit.setPlaceholderText("输入新技能名（留空或与原文相同则不替换）")
        self.skillNameEdit.textChanged.connect(self._on_skill_name_edited)
        name_row.addWidget(self.skillNameEdit, 1)
        lay.addLayout(name_row)

        desc_row = QHBoxLayout()
        desc_row.setSpacing(10)

        left_box = QVBoxLayout()
        left_box.addWidget(QLabel("原版技能描述（已自动填入当前等级数值）"))
        self.skillDescOrig = QTextEdit()
        self.skillDescOrig.setReadOnly(True)
        left_box.addWidget(self.skillDescOrig, 1)
        desc_row.addLayout(left_box, 1)

        right_box = QVBoxLayout()
        r_head = QHBoxLayout()
        r_head.addWidget(QLabel("替换后显示描述"))
        r_head.addStretch(1)
        btnRestoreSkill = FoilButton("还原原版", variant="ring", lamp=self.lamp)
        btnRestoreSkill.clicked.connect(self._on_restore_current_skill_text)
        r_head.addWidget(btnRestoreSkill)
        right_box.addLayout(r_head)
        self.skillDescEdit = QTextEdit()
        self.skillDescEdit.setPlaceholderText("在这里改写技能的界面显示文本…")
        self.skillDescEdit.textChanged.connect(self._on_skill_text_edited)
        right_box.addWidget(self.skillDescEdit, 1)
        desc_row.addLayout(right_box, 1)

        lay.addLayout(desc_row, 1)
        return card

    def _build_token_page(self) -> QWidget:
        card = FoilCard(self.lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("干员信物与简述显示文案（M4A direct_match）")
        t.setObjectName("SectionTitle")
        head.addWidget(t)
        head.addStretch(1)
        btnRestore = FoilButton("还原当前干员信物", variant="ring", lamp=self.lamp)
        btnRestore.clicked.connect(self._on_restore_token_text)
        head.addWidget(btnRestore)
        lay.addLayout(head)

        # Token Name
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("信物名称"))
        self.tokenNameOrig = QLineEdit()
        self.tokenNameOrig.setReadOnly(True)
        row1.addWidget(self.tokenNameOrig, 1)
        row1.addWidget(QLabel("→"))
        self.tokenNameEdit = QLineEdit()
        self.tokenNameEdit.textChanged.connect(self._on_token_edited)
        row1.addWidget(self.tokenNameEdit, 1)
        lay.addLayout(row1)

        # Token Description
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        l2 = QVBoxLayout()
        l2.addWidget(QLabel("原版信物描述"))
        self.tokenDescOrig = QTextEdit()
        self.tokenDescOrig.setReadOnly(True)
        l2.addWidget(self.tokenDescOrig, 1)
        row2.addLayout(l2, 1)

        r2 = QVBoxLayout()
        r2.addWidget(QLabel("替换后信物描述"))
        self.tokenDescEdit = QTextEdit()
        self.tokenDescEdit.textChanged.connect(self._on_token_edited)
        r2.addWidget(self.tokenDescEdit, 1)
        row2.addLayout(r2, 1)
        lay.addLayout(row2, 2)

        # Token Usage + Operator itemDesc
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("信物用途"))
        self.tokenUsageOrig = QLineEdit()
        self.tokenUsageOrig.setReadOnly(True)
        row3.addWidget(self.tokenUsageOrig, 1)
        row3.addWidget(QLabel("→"))
        self.tokenUsageEdit = QLineEdit()
        self.tokenUsageEdit.textChanged.connect(self._on_token_edited)
        row3.addWidget(self.tokenUsageEdit, 1)
        lay.addLayout(row3)

        row4 = QHBoxLayout()
        row4.addWidget(QLabel("干员印象"))
        self.itemDescOrig = QLineEdit()
        self.itemDescOrig.setReadOnly(True)
        row4.addWidget(self.itemDescOrig, 1)
        row4.addWidget(QLabel("→"))
        self.itemDescEdit = QLineEdit()
        self.itemDescEdit.textChanged.connect(self._on_token_edited)
        row4.addWidget(self.itemDescEdit, 1)
        lay.addLayout(row4)

        return card

    def _build_module_page(self) -> QWidget:
        card = FoilCard(self.lamp, show_crop_marks=True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        sel_row = QHBoxLayout()
        sel_row.setSpacing(8)
        sel_row.addWidget(QLabel("选择模组"))
        self.moduleCombo = QComboBox()
        self.moduleCombo.setMinimumWidth(260)
        self.moduleCombo.currentIndexChanged.connect(self._on_module_selected)
        sel_row.addWidget(self.moduleCombo)
        sel_row.addStretch(1)
        btnRestoreMod = FoilButton("还原此模组文案", variant="ring", lamp=self.lamp)
        btnRestoreMod.clicked.connect(self._on_restore_module_text)
        sel_row.addWidget(btnRestoreMod)
        lay.addLayout(sel_row)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("模组名称"))
        self.modNameOrig = QLineEdit()
        self.modNameOrig.setReadOnly(True)
        name_row.addWidget(self.modNameOrig, 1)
        name_row.addWidget(QLabel("→"))
        self.modNameEdit = QLineEdit()
        self.modNameEdit.textChanged.connect(self._on_module_edited)
        name_row.addWidget(self.modNameEdit, 1)
        lay.addLayout(name_row)

        desc_row = QHBoxLayout()
        desc_row.setSpacing(10)
        lm = QVBoxLayout()
        lm.addWidget(QLabel("原版模组故事 / 描述"))
        self.modDescOrig = QTextEdit()
        self.modDescOrig.setReadOnly(True)
        lm.addWidget(self.modDescOrig, 1)
        desc_row.addLayout(lm, 1)

        rm = QVBoxLayout()
        rm.addWidget(QLabel("替换后模组故事 / 描述"))
        self.modDescEdit = QTextEdit()
        self.modDescEdit.textChanged.connect(self._on_module_edited)
        rm.addWidget(self.modDescEdit, 1)
        desc_row.addLayout(rm, 1)
        lay.addLayout(desc_row, 1)

        return card

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def refresh_target_operator(self) -> None:
        spec = self._spec_provider()
        if spec is None:
            self._current_kit = None
            return
        kit = self.kit_store.get(spec.char_id)
        self._current_kit = kit
        self._populate_for_kit(kit, spec)

    def has_any_changes(self) -> bool:
        return bool(self._icon_replacements) or bool(self.collect_direct_match_rules())

    def get_icon_replacements(self) -> Dict[str, Image.Image]:
        return {k: v.copy() for k, v in self._icon_replacements.items()}

    def collect_direct_match_rules(self) -> List[DirectMatchRule]:
        rules: List[DirectMatchRule] = []
        for (_cid, field_key), (label, src_list, new_text, mode) in self._text_edits.items():
            for src in src_list:
                if src and new_text != src:
                    rules.append(
                        DirectMatchRule(
                            category=field_key.split(":", 1)[0],
                            label=label,
                            src=src,
                            text=new_text,
                            match_mode="contains" if mode == "contains" else "strict",
                        )
                    )
        return rules

    def trigger_extract_skill_icons(self) -> None:
        if self._current_kit is None or not self._current_kit.skills:
            QMessageBox.information(self, "暂无技能", "当前干员没有可提取的技能图标。")
            return
        groot = (self.settings.game_root or "").strip()
        if not groot or not (Path(groot) / "Arknights_Data").is_dir():
            QMessageBox.warning(self, "未配置游戏目录", "请先在设置或小人工坊中配置正确的明日方舟 PC 游戏目录。")
            return

        tex_names = [sk.texture_name for sk in self._current_kit.skills if sk.texture_name]
        if not tex_names:
            return
        self.iconStatusLabel.setText("正在按需索引并读取 skill_icons_*.ab…")
        if self._worker is not None and self._worker.isRunning():
            try:
                self._worker.finishedSignal.disconnect()
            except Exception:
                pass
        self._worker = _SkillIconExtractWorker(
            groot, self.icon_index, self._current_kit.char_id, tex_names
        )
        self._worker.finishedSignal.connect(self._on_icons_extracted)
        self._worker.start()

    def trigger_clear_all(self) -> None:
        self._icon_replacements.clear()
        self._icon_replacement_labels.clear()
        self._text_edits.clear()
        self.refresh_target_operator()
        self._update_summary_badge()
        self.contentChanged.emit()

    def trigger_open_extract_dir(self) -> None:
        out_dir = Path(self.settings.asset_extract_dir) / "skill_icons"
        out_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(out_dir))

    def shutdown(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(1500)

    # ------------------------------------------------------------------
    # Internal Population & Sync
    # ------------------------------------------------------------------

    def _switch_subtab(self, idx: int) -> None:
        self.subStack.setCurrentIndex(idx)
        for i, b in enumerate(self._sub_btns):
            b.blockSignals(True)
            b.setChecked(i == idx)
            b.blockSignals(False)

    def _populate_for_kit(self, kit: Optional[OperatorKitData], spec: ModTargetSpec) -> None:
        prev_upd = self._updating_ui
        self._updating_ui = True
        try:
            self.iconTargetTitle.setText(f"{spec.char_name} ({spec.char_id}) · 技能图标")

            # 1. Rebuild Skill Icon Cards
            while self.iconCardsLayout.count() > 1:
                it = self.iconCardsLayout.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.deleteLater()
            self._icon_cards.clear()

            if kit is None or not kit.skills:
                empty_lbl = QLabel("该干员无主动技能（如 1★/2★ 干员或数据表未收录）。")
                empty_lbl.setObjectName("Muted")
                self.iconCardsLayout.insertWidget(0, empty_lbl)
            else:
                for i, sk in enumerate(kit.skills):
                    card = _SkillIconCard(sk, i, lamp=self.lamp)
                    orig = self._orig_icons_cache.get(sk.texture_name.lower())
                    if orig is not None:
                        card.set_original_image(orig)
                    rep = self._icon_replacements.get(sk.texture_name.lower())
                    if rep is not None:
                        card.set_replacement_image(rep)
                    card.replacedSignal.connect(self._on_icon_replaced)
                    card.revertedSignal.connect(self._on_icon_reverted)
                    card.exportOrigSignal.connect(self._on_export_single_icon)
                    self.iconCardsLayout.insertWidget(self.iconCardsLayout.count() - 1, card)
                    self._icon_cards.append(card)

            # 2. Populate Skill Text Combos
            self.skillCombo.clear()
            if kit and kit.skills:
                for idx, sk in enumerate(kit.skills):
                    self.skillCombo.addItem(f"技能 {idx + 1} · {sk.name}", idx)
            else:
                self.skillCombo.addItem("（无技能）", -1)

            # 3. Populate Token & Profile Fields
            cid = spec.char_id
            tok = kit.token if kit else None
            self.tokenNameOrig.setText(tok.name if tok else "")
            self.tokenDescOrig.setPlainText(tok.description if tok else "")
            self.tokenUsageOrig.setText(tok.usage if tok else "")
            self.itemDescOrig.setText(kit.item_desc if kit else "")

            self.tokenNameEdit.setText(self._saved_edit_or_default(cid, "token:name", tok.name if tok else ""))
            self.tokenDescEdit.setPlainText(self._saved_edit_or_default(cid, "token:desc", tok.description if tok else ""))
            self.tokenUsageEdit.setText(self._saved_edit_or_default(cid, "token:usage", tok.usage if tok else ""))
            self.itemDescEdit.setText(self._saved_edit_or_default(cid, "profile:item_desc", kit.item_desc if kit else ""))

            # 4. Populate Modules Combo
            self.moduleCombo.clear()
            if kit and kit.modules:
                for idx, m in enumerate(kit.modules):
                    self.moduleCombo.addItem(f"[{m.type_name}] {m.name}", idx)
            else:
                self.moduleCombo.addItem("（该干员暂无模组）", -1)
        finally:
            self._updating_ui = prev_upd

        self._on_skill_selection_changed(0)
        self._on_module_selected(0)
        self._update_summary_badge()

    def _saved_edit_or_default(self, cid: str, key: str, default_val: str) -> str:
        rec = self._text_edits.get((cid, key))
        return rec[2] if rec is not None else default_val

    def _set_text_edit(
        self,
        cid: str,
        key: str,
        label: str,
        src_list: List[str],
        new_text: str,
        mode: str = "strict",
    ) -> None:
        clean_srcs = [s for s in dict.fromkeys(src_list) if s]
        if not clean_srcs or all(new_text == s for s in clean_srcs):
            self._text_edits.pop((cid, key), None)
        else:
            self._text_edits[(cid, key)] = (label, clean_srcs, new_text, mode)
        self._update_summary_badge()
        self.contentChanged.emit()

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _on_icons_extracted(self, char_id: str, icon_map: dict, err: str) -> None:
        if err:
            self.iconStatusLabel.setText(f"提取失败：{err}")
            return
        self._orig_icons_cache.update(icon_map)
        if self._current_kit and self._current_kit.char_id == char_id:
            hit = 0
            for card in self._icon_cards:
                im = self._orig_icons_cache.get(card.tex_name.lower())
                if im is not None:
                    card.set_original_image(im)
                    hit += 1
            self.iconStatusLabel.setText(f"已加载 {hit}/{len(self._icon_cards)} 个原版技能图标（零硬盘占用）")

    def _on_icon_replaced(self, tex_name: str, img: Image.Image, label: str) -> None:
        self._icon_replacements[tex_name.lower()] = img
        self._icon_replacement_labels[tex_name.lower()] = label
        self._update_summary_badge()
        self.contentChanged.emit()

    def _on_icon_reverted(self, tex_name: str) -> None:
        self._icon_replacements.pop(tex_name.lower(), None)
        self._icon_replacement_labels.pop(tex_name.lower(), None)
        self._update_summary_badge()
        self.contentChanged.emit()

    def _on_export_single_icon(self, tex_name: str, img: Image.Image) -> None:
        out_dir = Path(self.settings.asset_extract_dir) / "skill_icons"
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / f"{sanitize_filename(tex_name)}.png"
        img.convert("RGBA").save(fp, format="PNG")
        QMessageBox.information(self, "导出成功", f"已导出原版 128×128 技能图标：\n{fp}")

    def _current_skill(self) -> Optional[OperatorSkillInfo]:
        if self._current_kit is None:
            return None
        idx = self.skillCombo.currentData()
        if isinstance(idx, int) and 0 <= idx < len(self._current_kit.skills):
            return self._current_kit.skills[idx]
        return None

    def _on_skill_selection_changed(self, _idx: int) -> None:
        sk = self._current_skill()
        prev_upd = self._updating_ui
        self._updating_ui = True
        try:
            self.skillRankCombo.clear()
            if sk is None or not sk.levels:
                self.skillNameOrig.clear()
                self.skillNameEdit.clear()
                self.skillDescOrig.clear()
                self.skillDescEdit.clear()
                return
            for i in range(len(sk.levels)):
                self.skillRankCombo.addItem(skill_rank_label(i), i)
            # Default to max level (专精 3 or Lv.7)
            self.skillRankCombo.setCurrentIndex(len(sk.levels) - 1)
            cid = self._current_kit.char_id
            self.skillNameOrig.setText(sk.name)
            self.skillNameEdit.setText(
                self._saved_edit_or_default(cid, f"skill_name:{sk.skill_id}", sk.name)
            )
        finally:
            self._updating_ui = prev_upd
        self._on_skill_rank_changed(self.skillRankCombo.currentIndex())

    def _on_skill_rank_changed(self, _idx: int) -> None:
        sk = self._current_skill()
        if sk is None or not sk.levels or self._current_kit is None:
            return
        r_idx = self.skillRankCombo.currentData()
        if not isinstance(r_idx, int) or r_idx < 0 or r_idx >= len(sk.levels):
            r_idx = len(sk.levels) - 1
        lv = sk.levels[r_idx]
        plain = render_skill_description(
            lv.description, lv.blackboard, rich_text=False, duration=lv.duration
        )
        cid = self._current_kit.char_id

        prev_upd = self._updating_ui
        self._updating_ui = True
        try:
            self.skillDescOrig.setPlainText(plain)
            saved = self._saved_edit_or_default(cid, f"skill_desc:{sk.skill_id}", plain)
            self.skillDescEdit.setPlainText(saved)
        finally:
            self._updating_ui = prev_upd

    def _on_skill_name_edited(self) -> None:
        if self._updating_ui or self._current_kit is None:
            return
        sk = self._current_skill()
        if sk is None:
            return
        new_name = self.skillNameEdit.text()
        self._set_text_edit(
            self._current_kit.char_id,
            f"skill_name:{sk.skill_id}",
            f"{self._current_kit.name} · 技能名 ({sk.name})",
            [sk.name],
            new_name,
        )

    def _on_skill_text_edited(self) -> None:
        if self._updating_ui or self._current_kit is None:
            return
        sk = self._current_skill()
        if sk is None or not sk.levels:
            return
        new_desc = self.skillDescEdit.toPlainText()
        r_idx = self.skillRankCombo.currentData()
        if not isinstance(r_idx, int) or r_idx < 0 or r_idx >= len(sk.levels):
            r_idx = len(sk.levels) - 1

        target_levels = sk.levels if self.chkAllRanks.isChecked() else [sk.levels[r_idx]]
        srcs: List[str] = []
        for lv in target_levels:
            srcs.extend(
                render_skill_description_variants(
                    lv.description,
                    lv.blackboard,
                    include_rich=self.chkRichCompat.isChecked(),
                    duration=lv.duration,
                )
            )

        self._set_text_edit(
            self._current_kit.char_id,
            f"skill_desc:{sk.skill_id}",
            f"{self._current_kit.name} · 技能描述 ({sk.name})",
            srcs,
            new_desc,
        )

    def _on_restore_current_skill_text(self) -> None:
        sk = self._current_skill()
        if sk is None or self._current_kit is None:
            return
        cid = self._current_kit.char_id
        self._text_edits.pop((cid, f"skill_name:{sk.skill_id}"), None)
        self._text_edits.pop((cid, f"skill_desc:{sk.skill_id}"), None)
        self._on_skill_selection_changed(self.skillCombo.currentIndex())
        self._update_summary_badge()
        self.contentChanged.emit()

    def _on_token_edited(self) -> None:
        if self._updating_ui or self._current_kit is None:
            return
        cid = self._current_kit.char_id
        cname = self._current_kit.name
        tok = self._current_kit.token
        if tok:
            self._set_text_edit(cid, "token:name", f"{cname} · 信物名称", [tok.name], self.tokenNameEdit.text())
            self._set_text_edit(
                cid, "token:desc", f"{cname} · 信物描述", [tok.description], self.tokenDescEdit.toPlainText()
            )
            self._set_text_edit(cid, "token:usage", f"{cname} · 信物用途", [tok.usage], self.tokenUsageEdit.text())
        if self._current_kit.item_desc:
            self._set_text_edit(
                cid, "profile:item_desc", f"{cname} · 干员印象", [self._current_kit.item_desc], self.itemDescEdit.text()
            )

    def _on_restore_token_text(self) -> None:
        if self._current_kit is None:
            return
        cid = self._current_kit.char_id
        for k in ("token:name", "token:desc", "token:usage", "profile:item_desc"):
            self._text_edits.pop((cid, k), None)
        self.refresh_target_operator()
        self.contentChanged.emit()

    def _on_module_selected(self, _idx: int) -> None:
        if self._current_kit is None:
            return
        m_idx = self.moduleCombo.currentData()
        prev_upd = self._updating_ui
        self._updating_ui = True
        try:
            if not isinstance(m_idx, int) or m_idx < 0 or m_idx >= len(self._current_kit.modules):
                self.modNameOrig.clear()
                self.modNameEdit.clear()
                self.modDescOrig.clear()
                self.modDescEdit.clear()
                return
            mod = self._current_kit.modules[m_idx]
            cid = self._current_kit.char_id
            self.modNameOrig.setText(mod.name)
            self.modDescOrig.setPlainText(mod.desc)
            self.modNameEdit.setText(
                self._saved_edit_or_default(cid, f"module:name:{mod.uni_equip_id}", mod.name)
            )
            self.modDescEdit.setPlainText(
                self._saved_edit_or_default(cid, f"module:desc:{mod.uni_equip_id}", mod.desc)
            )
        finally:
            self._updating_ui = prev_upd

    def _on_module_edited(self) -> None:
        if self._updating_ui or self._current_kit is None:
            return
        m_idx = self.moduleCombo.currentData()
        if not isinstance(m_idx, int) or m_idx < 0 or m_idx >= len(self._current_kit.modules):
            return
        mod = self._current_kit.modules[m_idx]
        cid = self._current_kit.char_id
        cname = self._current_kit.name
        self._set_text_edit(
            cid, f"module:name:{mod.uni_equip_id}", f"{cname} · 模组名 ({mod.type_name})", [mod.name], self.modNameEdit.text()
        )
        self._set_text_edit(
            cid,
            f"module:desc:{mod.uni_equip_id}",
            f"{cname} · 模组描述 ({mod.name})",
            [mod.desc],
            self.modDescEdit.toPlainText(),
        )

    def _on_restore_module_text(self) -> None:
        if self._current_kit is None:
            return
        m_idx = self.moduleCombo.currentData()
        if not isinstance(m_idx, int) or m_idx < 0 or m_idx >= len(self._current_kit.modules):
            return
        mod = self._current_kit.modules[m_idx]
        cid = self._current_kit.char_id
        self._text_edits.pop((cid, f"module:name:{mod.uni_equip_id}"), None)
        self._text_edits.pop((cid, f"module:desc:{mod.uni_equip_id}"), None)
        self._on_module_selected(self.moduleCombo.currentIndex())
        self._update_summary_badge()
        self.contentChanged.emit()

    def _update_summary_badge(self) -> None:
        n_icons = len(self._icon_replacements)
        n_rules = len(self.collect_direct_match_rules())
        self.summaryBadge.setText(f"待导出：{n_icons} 图标 · {n_rules} 条文案")
