"""Interactive image preview and aspect-locked cropper widgets for PyQt5."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PIL import Image
from PyQt5.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PyQt5.QtWidgets import QWidget

from app.image_ops import NormCropRect
from app.ui.diffraction_foil import get_ui_palette, make_foil_linear_gradient, sample_diffraction_color


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def pil_to_qpixmap(img: Image.Image) -> QPixmap:
    """Safely convert a PIL Image to QPixmap (RGBA8888)."""
    rgba = img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QImage(data, rgba.width, rgba.height, rgba.width * 4, QImage.Format_RGBA8888)
    return QPixmap.fromImage(qimg.copy())


def _draw_checkerboard(painter: QPainter, rect: QRectF, tile: int = 14) -> None:
    pal = get_ui_palette()
    c1 = QColor(pal.checker_a)
    c2 = QColor(pal.checker_b)
    x0 = int(rect.left())
    y0 = int(rect.top())
    x1 = int(rect.right())
    y1 = int(rect.bottom())
    painter.save()
    painter.setClipRect(rect)
    for row, y in enumerate(range(y0, y1 + tile, tile)):
        for col, x in enumerate(range(x0, x1 + tile, tile)):
            painter.fillRect(x, y, tile, tile, c1 if (row + col) % 2 == 0 else c2)
    painter.restore()


def _extract_dropped_image(event: QDragEnterEvent | QDropEvent) -> Optional[str]:
    mime = event.mimeData()
    if mime and mime.hasUrls():
        for url in mime.urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS:
                    return str(p)
    return None


class ImageDropPreview(QWidget):
    """Checkerboard image viewer supporting drag-and-drop and click-to-open when empty."""

    fileDropped = pyqtSignal(str)
    clickedEmpty = pyqtSignal()

    def __init__(self, placeholder: str = "拖入图片到此处，或点击选择 / Ctrl+V 粘贴", parent=None) -> None:
        super().__init__(parent)
        self._pixmap: Optional[QPixmap] = None
        self._placeholder = placeholder
        self._drag_hover = False
        self._show_square_frame = False
        self.setAcceptDrops(True)
        self.setMinimumSize(220, 220)

    def set_pixmap(self, pm: Optional[QPixmap], show_square_frame: bool = False) -> None:
        self._pixmap = pm
        self._show_square_frame = show_square_frame
        self.update()

    def set_pil_image(self, img: Optional[Image.Image], show_square_frame: bool = False) -> None:
        self._pixmap = pil_to_qpixmap(img) if img is not None else None
        self._show_square_frame = show_square_frame
        self.update()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if _extract_dropped_image(event):
            self._drag_hover = True
            event.acceptProposedAction()
            self.update()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drag_hover = False
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:
        self._drag_hover = False
        self.update()
        path = _extract_dropped_image(event)
        if path:
            event.acceptProposedAction()
            self.fileDropped.emit(path)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._pixmap is None:
            self.clickedEmpty.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        pal = get_ui_palette()
        outer = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        painter.fillRect(self.rect(), QColor(pal.bg_input))

        if self._pixmap is None or self._pixmap.isNull():
            hover_c = sample_diffraction_color(0.25, light_mode=False)
            idle_c = QColor(22, 21, 32, 55) if pal.is_light else QColor(255, 255, 255, 36)
            pen_color = hover_c if self._drag_hover else idle_c
            pen = QPen(pen_color, 1.5, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(QColor(pal.bg_button_hover) if self._drag_hover else QColor(pal.bg_subcard))
            painter.drawRoundedRect(outer, 12, 12)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(outer, Qt.AlignCenter | Qt.TextWordWrap, self._placeholder)
            return

        # Compute fitted image rect
        pm_w = self._pixmap.width()
        pm_h = self._pixmap.height()
        scale = min(outer.width() / pm_w, outer.height() / pm_h)
        draw_w = pm_w * scale
        draw_h = pm_h * scale
        img_rect = QRectF(
            outer.center().x() - draw_w / 2.0,
            outer.center().y() - draw_h / 2.0,
            draw_w,
            draw_h,
        )

        _draw_checkerboard(painter, img_rect)
        painter.drawPixmap(img_rect, self._pixmap, QRectF(0, 0, pm_w, pm_h))

        border_color = QColor("#9be4ff") if self._drag_hover else (
            QColor(201, 200, 212, 140) if self._show_square_frame else QColor(255, 255, 255, 32)
        )
        painter.setPen(QPen(border_color, 1.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(img_rect)


class InteractiveCropWidget(QWidget):
    """Aspect-ratio-locked interactive cropper supporting drag, corner resize, and wheel zoom."""

    cropChanged = pyqtSignal(object)  # emits NormCropRect
    fileDropped = pyqtSignal(str)

    _HANDLE_RADIUS = 8.0

    def __init__(self, aspect_ratio: float = 1.0, parent=None) -> None:
        super().__init__(parent)
        self._aspect = aspect_ratio  # width / height
        self._pixmap: Optional[QPixmap] = None
        self._img_w = 0
        self._img_h = 0
        self._crop = NormCropRect(0.1, 0.1, 0.5, 0.5)
        self._img_rect = QRectF()

        self._mode: Optional[str] = None  # "move" or "tl"/"tr"/"bl"/"br"
        self._drag_start = QPointF()
        self._crop_start = self._crop
        self._drag_hover = False

        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setMinimumSize(260, 260)

    def set_aspect_ratio(self, ratio: float) -> None:
        self._aspect = max(0.1, float(ratio))
        self.update()

    def set_image(self, img: Optional[Image.Image], crop: Optional[NormCropRect] = None) -> None:
        if img is None:
            self._pixmap = None
            self._img_w = 0
            self._img_h = 0
        else:
            self._img_w, self._img_h = img.size
            self._pixmap = pil_to_qpixmap(img)
        if crop is not None:
            self._crop = crop.clamp()
        self.update()

    def set_crop(self, crop: NormCropRect) -> None:
        self._crop = crop.clamp()
        self.update()

    def crop(self) -> NormCropRect:
        return self._crop

    def _compute_image_rect(self) -> QRectF:
        if self._pixmap is None or self._pixmap.isNull():
            return QRectF()
        outer = QRectF(self.rect()).adjusted(10, 10, -10, -10)
        scale = min(outer.width() / self._pixmap.width(), outer.height() / self._pixmap.height())
        w = self._pixmap.width() * scale
        h = self._pixmap.height() * scale
        return QRectF(outer.center().x() - w / 2.0, outer.center().y() - h / 2.0, w, h)

    def _crop_widget_rect(self) -> QRectF:
        ir = self._img_rect
        return QRectF(
            ir.left() + self._crop.x * ir.width(),
            ir.top() + self._crop.y * ir.height(),
            self._crop.w * ir.width(),
            self._crop.h * ir.height(),
        )

    def _hit_test(self, pos: QPointF) -> Optional[str]:
        if self._pixmap is None:
            return None
        cr = self._crop_widget_rect()
        r = self._HANDLE_RADIUS + 4.0
        corners = {
            "tl": cr.topLeft(),
            "tr": cr.topRight(),
            "bl": cr.bottomLeft(),
            "br": cr.bottomRight(),
        }
        for name, pt in corners.items():
            if (pos - pt).manhattanLength() <= r * 1.4:
                return name
        if cr.contains(pos):
            return "move"
        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if _extract_dropped_image(event):
            self._drag_hover = True
            event.acceptProposedAction()
            self.update()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drag_hover = False
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:
        self._drag_hover = False
        self.update()
        path = _extract_dropped_image(event)
        if path:
            event.acceptProposedAction()
            self.fileDropped.emit(path)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._pixmap is not None:
            self._img_rect = self._compute_image_rect()
            hit = self._hit_test(event.pos())
            if hit:
                self._mode = hit
                self._drag_start = QPointF(event.pos())
                self._crop_start = self._crop
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pixmap is None:
            return
        self._img_rect = self._compute_image_rect()

        if self._mode is None:
            hit = self._hit_test(event.pos())
            if hit in ("tl", "br"):
                self.setCursor(Qt.SizeFDiagCursor)
            elif hit in ("tr", "bl"):
                self.setCursor(Qt.SizeBDiagCursor)
            elif hit == "move":
                self.setCursor(Qt.SizeAllCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
            return

        ir = self._img_rect
        if ir.width() <= 1 or ir.height() <= 1:
            return

        dx = (event.pos().x() - self._drag_start.x()) / ir.width()
        dy = (event.pos().y() - self._drag_start.y()) / ir.height()
        cs = self._crop_start

        if self._mode == "move":
            nx = max(0.0, min(1.0 - cs.w, cs.x + dx))
            ny = max(0.0, min(1.0 - cs.h, cs.y + dy))
            self._crop = NormCropRect(nx, ny, cs.w, cs.h)
        else:
            # Anchor opposite corner in pixel coordinates of the source image
            sx0, sy0 = cs.x * self._img_w, cs.y * self._img_h
            sx1, sy1 = (cs.x + cs.w) * self._img_w, (cs.y + cs.h) * self._img_h
            px = max(0.0, min(float(self._img_w), ((event.pos().x() - ir.left()) / ir.width()) * self._img_w))
            py = max(0.0, min(float(self._img_h), ((event.pos().y() - ir.top()) / ir.height()) * self._img_h))

            min_px = max(24.0, min(self._img_w, self._img_h) * 0.06)

            if self._mode == "br":
                ax, ay = sx0, sy0
                max_w = self._img_w - ax
                max_h = self._img_h - ay
                req_w = max(min_px, px - ax)
                req_h = max(min_px / self._aspect, py - ay)
                w = min(max_w, max_h * self._aspect, max(req_w, req_h * self._aspect))
                h = w / self._aspect
                nx0, ny0 = ax, ay
            elif self._mode == "tl":
                ax, ay = sx1, sy1
                max_w = ax
                max_h = ay
                req_w = max(min_px, ax - px)
                req_h = max(min_px / self._aspect, ay - py)
                w = min(max_w, max_h * self._aspect, max(req_w, req_h * self._aspect))
                h = w / self._aspect
                nx0, ny0 = ax - w, ay - h
            elif self._mode == "tr":
                ax, ay = sx0, sy1
                max_w = self._img_w - ax
                max_h = ay
                req_w = max(min_px, px - ax)
                req_h = max(min_px / self._aspect, ay - py)
                w = min(max_w, max_h * self._aspect, max(req_w, req_h * self._aspect))
                h = w / self._aspect
                nx0, ny0 = ax, ay - h
            else:  # "bl"
                ax, ay = sx1, sy0
                max_w = ax
                max_h = self._img_h - ay
                req_w = max(min_px, ax - px)
                req_h = max(min_px / self._aspect, py - ay)
                w = min(max_w, max_h * self._aspect, max(req_w, req_h * self._aspect))
                h = w / self._aspect
                nx0, ny0 = ax - w, ay

            self._crop = NormCropRect(
                nx0 / self._img_w,
                ny0 / self._img_h,
                w / self._img_w,
                h / self._img_h,
            ).clamp()

        self.update()
        self.cropChanged.emit(self._crop)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._mode is not None:
            self._mode = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Zoom crop box around its center while preserving exact aspect ratio."""
        if self._pixmap is None or self._img_w <= 0 or self._img_h <= 0:
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 0.92 if delta > 0 else 1.08

        cx = (self._crop.x + self._crop.w / 2.0) * self._img_w
        cy = (self._crop.y + self._crop.h / 2.0) * self._img_h
        cur_w = self._crop.w * self._img_w

        max_w = min(float(self._img_w), float(self._img_h) * self._aspect)
        min_w = max(24.0, max_w * 0.08)
        new_w = max(min_w, min(max_w, cur_w * factor))
        new_h = new_w / self._aspect

        nx0 = max(0.0, min(self._img_w - new_w, cx - new_w / 2.0))
        ny0 = max(0.0, min(self._img_h - new_h, cy - new_h / 2.0))
        self._crop = NormCropRect(
            nx0 / self._img_w,
            ny0 / self._img_h,
            new_w / self._img_w,
            new_h / self._img_h,
        ).clamp()
        self.update()
        self.cropChanged.emit(self._crop)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        pal = get_ui_palette()
        painter.fillRect(self.rect(), QColor(pal.bg_input))

        if self._pixmap is None or self._pixmap.isNull():
            outer = QRectF(self.rect()).adjusted(8, 8, -8, -8)
            idle_c = QColor(22, 21, 32, 55) if pal.is_light else QColor(255, 255, 255, 36)
            painter.setPen(QPen(idle_c, 1.5, Qt.DashLine))
            painter.drawRoundedRect(outer, 12, 12)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(outer, Qt.AlignCenter, "请先在「立绘」页拖入图片，或直接拖入自定义图片到此处")
            return

        self._img_rect = self._compute_image_rect()
        ir = self._img_rect
        _draw_checkerboard(painter, ir)
        painter.drawPixmap(ir, self._pixmap, QRectF(0, 0, self._pixmap.width(), self._pixmap.height()))

        cr = self._crop_widget_rect()

        # Dark scrim outside crop box
        path = QPainterPath()
        path.addRect(ir)
        path.addRect(cr)
        path.setFillRule(Qt.OddEvenFill)
        painter.fillPath(path, QColor(0, 0, 0, 145))

        # Rule-of-thirds guides
        guide_pen = QPen(QColor(255, 255, 255, 70), 1, Qt.DashLine)
        painter.setPen(guide_pen)
        for i in (1, 2):
            gx = cr.left() + cr.width() * i / 3.0
            gy = cr.top() + cr.height() * i / 3.0
            painter.drawLine(QPointF(gx, cr.top()), QPointF(gx, cr.bottom()))
            painter.drawLine(QPointF(cr.left(), gy), QPointF(cr.right(), gy))

        # Iridescent Diffraction Foil crop box border (tracks active foil preset!)
        crop_grad = make_foil_linear_gradient(cr.topLeft(), cr.bottomRight(), shift=0.22, light_mode=False, stops=10)
        painter.setPen(QPen(QBrush(crop_grad), 2.1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(cr)

        # Brushed-silver corner handles
        painter.setBrush(QBrush(QColor("#ececf4")))
        painter.setPen(QPen(QColor("#16151c"), 1.5))
        r = self._HANDLE_RADIUS / 2.0
        for pt in (cr.topLeft(), cr.topRight(), cr.bottomLeft(), cr.bottomRight()):
            painter.drawEllipse(pt, r, r)
