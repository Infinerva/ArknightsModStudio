"""Interactive Visual Conflict Resolver Dialog for Mod Manager.

Displays colliding Mod pairs (and internal diff subfolder conflicts) side-by-side
with live thumbnail previews so users can decide with one click which version to
keep active and which to disable via M4A's native non-destructive DISABLE_ prefix.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QColor, QImageReader, QPixmap
from PyQt5.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.mod_manager import (
    ROOT_CATEGORY_LABEL,
    ConflictGroup,
    ManagedModItem,
    build_conflict_groups,
    resolve_internal_diff_conflict,
    scan_mod_library,
    set_mod_enabled,
)
from app.ui.diffraction_foil import FoilButton, FoilCard, FoilLampController, get_ui_palette


_THUMB_CACHE: Dict[Tuple[str, float, int], QPixmap] = {}


def _load_preview_pixmap(path: Optional[Path], max_size: int = 148) -> Optional[QPixmap]:
    """Fast scaled PNG thumbnail loader using QImageReader (avoids decoding full 4K images in RAM)."""
    if path is None or not path.is_file():
        return None
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None

    cache_key = (str(path), mtime, max_size)
    cached = _THUMB_CACHE.get(cache_key)
    if cached is not None:
        return cached

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    orig_size = reader.size()
    if orig_size.isValid() and orig_size.width() > 0 and orig_size.height() > 0:
        scaled = orig_size.scaled(QSize(max_size, max_size), Qt.KeepAspectRatio)
        reader.setScaledSize(scaled)
    img = reader.read()
    if img.isNull():
        return None
    pix = QPixmap.fromImage(img)
    if pix.width() > max_size or pix.height() > max_size:
        pix = pix.scaled(max_size, max_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    # Cap cache size gently
    if len(_THUMB_CACHE) > 260:
        _THUMB_CACHE.clear()
    _THUMB_CACHE[cache_key] = pix
    return pix


class _ClickableThumbLabel(QLabel):
    """Rounded thumbnail preview that opens a full-size lightbox popup on click."""

    def __init__(self, img_path: Optional[Path], theme_key: str, parent=None) -> None:
        super().__init__(parent)
        self._img_path = img_path
        self._theme_key = theme_key
        self.setFixedSize(148, 148)
        self.setAlignment(Qt.AlignCenter)

        pal = get_ui_palette(theme_key)
        bg = "rgba(255, 255, 255, 0.72)" if pal.is_light else "rgba(255, 255, 255, 0.04)"
        bd = pal.border_subtle
        self.setStyleSheet(
            f"background-color: {bg}; border: 1px solid {bd}; border-radius: 10px;"
        )

        pix = _load_preview_pixmap(img_path, 140)
        if pix is not None:
            self.setPixmap(pix)
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip(f"点击查看大图\n{img_path.name}")
        else:
            self.setText("非图片资源\n（语音/小人/AB）")
            self.setObjectName("Muted")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._img_path and self._img_path.is_file():
            self._open_full_preview()
        super().mousePressEvent(event)

    def _open_full_preview(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"预览 · {self._img_path.name}")
        dlg.resize(720, 720)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(12, 12, 12, 12)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignCenter)
        pix = _load_preview_pixmap(self._img_path, 660)
        if pix is not None:
            lbl.setPixmap(pix)
        lay.addWidget(lbl, 1)
        path_lbl = QLabel(str(self._img_path))
        path_lbl.setObjectName("Muted")
        path_lbl.setWordWrap(True)
        lay.addWidget(path_lbl)
        dlg.exec_()


class ConflictResolverDialog(QDialog):
    """Side-by-side visual conflict resolver letting users choose which colliding mod stays enabled."""

    def __init__(
        self,
        library_root: str,
        theme_key: str = "obsidian",
        lamp: Optional[FoilLampController] = None,
        focus_mod_path: Optional[Path] = None,
        on_changed: Optional[Callable[[], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("模组冲突仲裁 · 可视化决定谁开谁关")
        self.resize(980, 720)
        self.setMinimumSize(820, 560)

        self._library_root = library_root
        self._theme_key = theme_key
        self._lamp = lamp
        self._focus_path: Optional[Path] = focus_mod_path.resolve() if focus_mod_path else None
        self._on_changed = on_changed
        self._all_groups: List[ConflictGroup] = []
        self._mods: List[ManagedModItem] = []

        self._build_ui()
        self.reload_conflicts()

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        # Header card
        hdr_card = FoilCard(self._lamp, show_crop_marks=True)
        h_lay = QVBoxLayout(hdr_card)
        h_lay.setContentsMargins(14, 10, 14, 10)
        h_lay.setSpacing(8)

        r1 = QHBoxLayout()
        r1.setSpacing(8)
        title = QLabel("模组冲突仲裁面板")
        title.setObjectName("SectionTitle")
        r1.addWidget(title)

        self.countLabel = QLabel("正在扫描冲突…")
        self.countLabel.setObjectName("Muted")
        r1.addWidget(self.countLabel, 1)

        self.btnToggleScope = QPushButton("查看全部冲突")
        self.btnToggleScope.setVisible(self._focus_path is not None)
        self.btnToggleScope.clicked.connect(self._on_show_all_clicked)
        r1.addWidget(self.btnToggleScope)
        h_lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.setSpacing(8)
        tip = QLabel("对比左右预览图后直接点「保留此项」即可停用另一方（使用原生 DISABLE_ 前缀，零删除、随时可恢复）。")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        r2.addWidget(tip, 1)

        self.btnKeepWinners = QPushButton("一键保留全部当前生效项")
        self.btnKeepWinners.setToolTip("停用所有处于「被覆盖」状态的重复模组，保留游戏里当前实际生效的那套")
        self.btnKeepWinners.clicked.connect(self._on_batch_keep_winners)
        r2.addWidget(self.btnKeepWinners)

        self.btnPreferStandalone = QPushButton("一键优先外部单包")
        self.btnPreferStandalone.setToolTip(
            "当合集分类内的子模组与「未分类」外部单包撞车时，仅停用合集内重复的那一个子模组，保留合集内其余干员"
        )
        self.btnPreferStandalone.clicked.connect(self._on_batch_prefer_standalone)
        r2.addWidget(self.btnPreferStandalone)
        h_lay.addLayout(r2)
        lay.addWidget(hdr_card)

        # Scrollable conflict cards container
        self.scrollArea = QScrollArea()
        self.scrollArea.setWidgetResizable(True)
        self.scrollArea.setFrameShape(QFrame.NoFrame)
        self.scrollArea.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self.cardsHost = QWidget()
        self.cardsHost.setStyleSheet("background: transparent;")
        self.cardsLay = QVBoxLayout(self.cardsHost)
        self.cardsLay.setContentsMargins(2, 2, 6, 2)
        self.cardsLay.setSpacing(10)
        self.scrollArea.setWidget(self.cardsHost)
        lay.addWidget(self.scrollArea, 1)

        # Footer
        foot = QHBoxLayout()
        self.statusLabel = QLabel("调整完后进游戏按 F10 热刷新即可看到最新效果。")
        self.statusLabel.setObjectName("Muted")
        foot.addWidget(self.statusLabel, 1)

        btnRefresh = QPushButton("重新扫描")
        btnRefresh.clicked.connect(self.reload_conflicts)
        foot.addWidget(btnRefresh)

        btnClose = FoilButton("完成关闭", variant="light", lamp=self._lamp)
        btnClose.clicked.connect(self.accept)
        foot.addWidget(btnClose)
        lay.addLayout(foot)

    def _clear_cards(self) -> None:
        while self.cardsLay.count():
            item = self.cardsLay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _visible_groups(self) -> List[ConflictGroup]:
        if self._focus_path is None:
            return list(self._all_groups)
        matched = [
            g
            for g in self._all_groups
            if g.winner.path.resolve() == self._focus_path
            or (g.loser is not None and g.loser.path.resolve() == self._focus_path)
        ]
        # If the focused mod's conflict was just resolved, automatically reveal any remaining conflicts
        if not matched:
            self._focus_path = None
            self.btnToggleScope.setVisible(False)
            return list(self._all_groups)
        return matched

    def reload_conflicts(self) -> None:
        _cats, self._mods = scan_mod_library(self._library_root)
        self._all_groups = build_conflict_groups(self._mods, self._library_root)
        visible = self._visible_groups()

        total_n = len(self._all_groups)
        if self._focus_path is not None and len(visible) < total_n:
            self.countLabel.setText(f"当前模组涉及 {len(visible)} 组冲突（模组库共 {total_n} 组）")
            self.btnToggleScope.setVisible(True)
            self.btnToggleScope.setText(f"查看全部冲突 ({total_n})")
        else:
            self.btnToggleScope.setVisible(False)
            if total_n == 0:
                self.countLabel.setText("全部冲突已清零！")
            else:
                self.countLabel.setText(f"共检测到 {total_n} 组资源冲突")

        self.btnKeepWinners.setEnabled(total_n > 0)
        has_pack_vs_root = any(
            g.kind == "peer"
            and g.loser is not None
            and (
                (g.winner.category != ROOT_CATEGORY_LABEL and g.loser.category == ROOT_CATEGORY_LABEL)
                or (g.loser.category != ROOT_CATEGORY_LABEL and g.winner.category == ROOT_CATEGORY_LABEL)
            )
            for g in self._all_groups
        )
        self.btnPreferStandalone.setEnabled(has_pack_vs_root)

        self._clear_cards()
        if not visible:
            empty_card = FoilCard(self._lamp, show_crop_marks=False)
            el = QVBoxLayout(empty_card)
            el.setContentsMargins(24, 36, 24, 36)
            lbl = QLabel("已无任何冲突模组！当前所有启用的模组都能 100% 正常生效。")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setObjectName("SectionTitle")
            el.addWidget(lbl)
            self.cardsLay.addWidget(empty_card)
            self.cardsLay.addStretch(1)
            return

        for idx, grp in enumerate(visible, start=1):
            self.cardsLay.addWidget(self._build_conflict_card(idx, grp))
        self.cardsLay.addStretch(1)

    def _build_conflict_card(self, idx: int, grp: ConflictGroup) -> QWidget:
        card = FoilCard(self._lamp, show_crop_marks=False)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        keys_sample = ", ".join(grp.shared_keys[:3])
        if len(grp.shared_keys) > 3:
            keys_sample += f" 等 {len(grp.shared_keys)} 项"
        kind_tag = "内部差分冲突" if grp.kind == "internal" else "双模组撞车"
        top_lbl = QLabel(f"#{idx} · {kind_tag} · 重叠资源：{keys_sample}")
        top_lbl.setObjectName("Muted")
        lay.addWidget(top_lbl)

        pair_row = QHBoxLayout()
        pair_row.setSpacing(12)

        if grp.kind == "peer" and grp.loser is not None:
            left_box = self._build_side_box(
                badge_text="当前生效（先加载）",
                is_winner=True,
                title=grp.winner.name,
                subtitle=f"分类：{grp.winner.category} · {' / '.join(grp.winner.tags)} · {grp.winner.size_text}",
                preview_path=grp.winner_preview,
                folder_path=grp.winner.path,
                btn_text="✓ 保留左侧（停用右侧）",
                btn_variant="light",
                on_choose=lambda _c=False, g=grp: self._resolve_peer(keep=g.winner, disable=g.loser),
            )
            right_box = self._build_side_box(
                badge_text="当前被覆盖（M4A 已忽略）",
                is_winner=False,
                title=grp.loser.name,
                subtitle=f"分类：{grp.loser.category} · {' / '.join(grp.loser.tags)} · {grp.loser.size_text}",
                preview_path=grp.loser_preview,
                folder_path=grp.loser.path,
                btn_text="✓ 保留右侧（停用左侧）",
                btn_variant="ring",
                on_choose=lambda _c=False, g=grp: self._resolve_peer(keep=g.loser, disable=g.winner),
            )
        else:
            sub_name = grp.internal_sub_dir.name if grp.internal_sub_dir else "子目录"
            left_box = self._build_side_box(
                badge_text="主目录版本（当前生效）",
                is_winner=True,
                title=f"{grp.winner.name}（主版本）",
                subtitle=f"路径：{grp.winner.path.name}",
                preview_path=grp.winner_preview,
                folder_path=grp.winner.path,
                btn_text=f"✓ 保留主版本（停用 {sub_name}）",
                btn_variant="light",
                on_choose=lambda _c=False, g=grp: self._resolve_internal(g, use_diff=False),
            )
            right_box = self._build_side_box(
                badge_text=f"子目录差分（{sub_name} · 被忽略）",
                is_winner=False,
                title=f"{grp.winner.name} / {sub_name}",
                subtitle="切换后原主图会自动备份进停用的差分目录，零丢失",
                preview_path=grp.loser_preview,
                folder_path=grp.internal_sub_dir or grp.winner.path,
                btn_text="✓ 改用差分版（自动备份主图）",
                btn_variant="ring",
                on_choose=lambda _c=False, g=grp: self._resolve_internal(g, use_diff=True),
            )

        pair_row.addWidget(left_box, 1)

        vs_lbl = QLabel("VS")
        vs_lbl.setAlignment(Qt.AlignCenter)
        vs_lbl.setObjectName("ChapterEyebrow")
        vs_lbl.setFixedWidth(28)
        pair_row.addWidget(vs_lbl)

        pair_row.addWidget(right_box, 1)
        lay.addLayout(pair_row)
        return card

    def _build_side_box(
        self,
        badge_text: str,
        is_winner: bool,
        title: str,
        subtitle: str,
        preview_path: Optional[Path],
        folder_path: Path,
        btn_text: str,
        btn_variant: str,
        on_choose: Callable,
    ) -> QFrame:
        box = QFrame()
        box.setObjectName("SubCard")
        b_lay = QHBoxLayout(box)
        b_lay.setContentsMargins(10, 10, 10, 10)
        b_lay.setSpacing(10)

        thumb = _ClickableThumbLabel(preview_path, self._theme_key)
        b_lay.addWidget(thumb)

        info_col = QVBoxLayout()
        info_col.setSpacing(5)

        pal = get_ui_palette(self._theme_key)
        if is_winner:
            b_color = "#2f7a57" if pal.is_light else "#8ec5a8"
        else:
            b_color = "#b42342" if pal.is_light else "#f593a6"
        badge = QLabel(badge_text)
        badge.setStyleSheet(f"color: {b_color}; font-weight: 700;")
        info_col.addWidget(badge)

        t_lbl = QLabel(title)
        t_lbl.setObjectName("SectionTitle")
        t_lbl.setWordWrap(True)
        info_col.addWidget(t_lbl)

        s_lbl = QLabel(subtitle)
        s_lbl.setObjectName("Muted")
        s_lbl.setWordWrap(True)
        info_col.addWidget(s_lbl)

        info_col.addStretch(1)

        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        btnKeep = FoilButton(btn_text, variant=btn_variant, lamp=self._lamp)
        btnKeep.clicked.connect(on_choose)
        act_row.addWidget(btnKeep, 1)

        btnOpen = QPushButton("目录")
        btnOpen.setStyleSheet("padding: 4px 10px;")
        btnOpen.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        btnOpen.clicked.connect(lambda _c=False, p=folder_path: os.startfile(str(p)))
        act_row.addWidget(btnOpen)
        info_col.addLayout(act_row)

        b_lay.addLayout(info_col, 1)
        return box

    # ------------------------------------------------------------------
    # Resolution Actions
    # ------------------------------------------------------------------

    def _notify_and_reload(self, msg: str) -> None:
        self.statusLabel.setText(msg)
        if self._on_changed is not None:
            self._on_changed()
        self.reload_conflicts()

    def _resolve_peer(self, keep: ManagedModItem, disable: ManagedModItem) -> None:
        try:
            set_mod_enabled(disable.path, False)
        except Exception as exc:
            QMessageBox.warning(self, "停用失败", str(exc))
            return
        self._notify_and_reload(f"已保留「{keep.display_label}」，停用「{disable.display_label}」")

    def _resolve_internal(self, grp: ConflictGroup, use_diff: bool) -> None:
        try:
            msg = resolve_internal_diff_conflict(grp, use_diff=use_diff)
        except Exception as exc:
            QMessageBox.warning(self, "处理失败", str(exc))
            return
        self._notify_and_reload(msg)

    def _on_show_all_clicked(self) -> None:
        self._focus_path = None
        self.reload_conflicts()

    def _on_batch_keep_winners(self) -> None:
        peer_losers: Dict[Path, ManagedModItem] = {}
        internals: List[ConflictGroup] = []
        for g in self._all_groups:
            if g.kind == "peer" and g.loser is not None:
                peer_losers[g.loser.path] = g.loser
            elif g.kind == "internal":
                internals.append(g)
        total = len(peer_losers) + len(internals)
        if total == 0:
            return
        ans = QMessageBox.question(
            self,
            "确认一键保留当前生效项",
            f"将停用 {len(peer_losers)} 个当前被覆盖的重复模组"
            + (f"，并停用 {len(internals)} 个内部重复差分目录" if internals else "")
            + "。\n所有操作仅添加 DISABLE_ 前缀，随时可在列表重新开启，是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans != QMessageBox.Yes:
            return

        done = 0
        errs: List[str] = []
        for m in peer_losers.values():
            if m.path.is_dir():
                try:
                    set_mod_enabled(m.path, False)
                    done += 1
                except Exception as exc:
                    errs.append(f"{m.name}: {exc}")
        for g in internals:
            try:
                resolve_internal_diff_conflict(g, use_diff=False)
                done += 1
            except Exception as exc:
                errs.append(f"{g.winner.name}: {exc}")

        if errs:
            QMessageBox.warning(self, "部分处理失败", "\n".join(errs[:10]))
        self._notify_and_reload(f"一键完成：已停用 {done} 个冗余/被覆盖项，剩余冲突已更新。")

    def _on_batch_prefer_standalone(self) -> None:
        to_disable: Dict[Path, ManagedModItem] = {}
        for g in self._all_groups:
            if g.kind != "peer" or g.loser is None:
                continue
            w_root = g.winner.category == ROOT_CATEGORY_LABEL
            l_root = g.loser.category == ROOT_CATEGORY_LABEL
            if w_root and not l_root:
                to_disable[g.loser.path] = g.loser
            elif l_root and not w_root:
                to_disable[g.winner.path] = g.winner

        if not to_disable:
            QMessageBox.information(self, "无需处理", "当前没有「合集子模组 vs 外部单包」类型的冲突。")
            return

        ans = QMessageBox.question(
            self,
            "确认优先保留外部单包",
            f"将仅停用合集分类内撞车的 {len(to_disable)} 个子模组（合集内其他干员不受影响），\n"
            "让外面单独存放的立绘/单包优先生效。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans != QMessageBox.Yes:
            return

        done = 0
        errs: List[str] = []
        for m in to_disable.values():
            if m.path.is_dir():
                try:
                    set_mod_enabled(m.path, False)
                    done += 1
                except Exception as exc:
                    errs.append(f"{m.display_label}: {exc}")
        if errs:
            QMessageBox.warning(self, "部分处理失败", "\n".join(errs[:10]))
        self._notify_and_reload(f"已优先保留外部单包，精准停用合集内 {done} 个重复子模组。")
