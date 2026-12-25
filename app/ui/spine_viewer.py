"""Interactive Assembled Spine Chibi viewer & synchronized Atlas Contour Highlight widget."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from PIL import Image
from PyQt5.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
    QWheelEvent,
)
from PyQt5.QtWidgets import QWidget

from app.spine_renderer import (
    AssembledSpine,
    AtlasRegion,
    RenderablePart,
    build_region_contour_overlay,
)
from app.ui.crop_canvas import IMAGE_EXTENSIONS, pil_to_qpixmap
from app.ui.diffraction_foil import (
    FoilLampController,
    get_ui_palette,
    make_app_font,
    make_foil_linear_gradient,
    sample_diffraction_color,
)


def _draw_warm_checker(painter: QPainter, rect: QRectF, tile: int = 14) -> None:
    pal = get_ui_palette()
    c1 = QColor(pal.checker_a)
    c2 = QColor(pal.checker_b)
    x0, y0 = int(rect.left()), int(rect.top())
    x1, y1 = int(rect.right()), int(rect.bottom())
    painter.save()
    painter.setClipRect(rect)
    for row, y in enumerate(range(y0, y1 + tile, tile)):
        for col, x in enumerate(range(x0, x1 + tile, tile)):
            painter.fillRect(x, y, tile, tile, c1 if (row + col) % 2 == 0 else c2)
    painter.restore()


def _triangle_affine(
    src_pts: Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float]],
    dst_pts: Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float]],
) -> Optional[QTransform]:
    """Compute 2D affine QTransform mapping src triangle -> dst triangle."""
    (x0, y0), (x1, y1), (x2, y2) = src_pts
    (u0, v0), (u1, v1), (u2, v2) = dst_pts

    det = (x0 - x2) * (y1 - y2) - (x1 - x2) * (y0 - y2)
    if abs(det) < 1e-6:
        return None

    m11 = ((u0 - u2) * (y1 - y2) - (u1 - u2) * (y0 - y2)) / det
    m21 = ((x0 - x2) * (u1 - u2) - (x1 - x2) * (u0 - u2)) / det
    dx = u0 - m11 * x0 - m21 * y0

    m12 = ((v0 - v2) * (y1 - y2) - (v1 - v2) * (y0 - y2)) / det
    m22 = ((x0 - x2) * (v1 - v2) - (x1 - x2) * (v0 - v2)) / det
    dy = v0 - m12 * x0 - m22 * y0

    return QTransform(m11, m12, m21, m22, dx, dy)


def _point_in_triangle_barycentric(
    px: float,
    py: float,
    a: Tuple[float, float],
    b: Tuple[float, float],
    c: Tuple[float, float],
) -> Optional[Tuple[float, float, float]]:
    """Return barycentric weights (w0, w1, w2) if point (px, py) lies inside triangle (a, b, c)."""
    v0x, v0y = b[0] - a[0], b[1] - a[1]
    v1x, v1y = c[0] - a[0], c[1] - a[1]
    v2x, v2y = px - a[0], py - a[1]
    denom = v0x * v1y - v1x * v0y
    if abs(denom) < 1e-6:
        return None
    w1 = (v2x * v1y - v1x * v2y) / denom
    w2 = (v0x * v2y - v2x * v0y) / denom
    w0 = 1.0 - w1 - w2
    if w0 >= -1e-4 and w1 >= -1e-4 and w2 >= -1e-4:
        return (w0, w1, w2)
    return None


def _paint_parts_onto_painter(
    painter: QPainter,
    assembled: AssembledSpine,
    page_pixmaps: List[QPixmap],
    to_px,
    *,
    hidden_regions: Optional[Set[str]] = None,
    clip_px_rect: Optional[Tuple[float, float, float, float]] = None,
) -> None:
    """Shared crisp triangle/mesh painter used by both full-canvas and HD viewport renders."""
    hidden = hidden_regions or set()
    for part in assembled.parts:
        if part.region.name in hidden:
            continue
        pidx = part.region.page_index
        if not (0 <= pidx < len(page_pixmaps)):
            continue
        pm = page_pixmaps[pidx]

        # Fast viewport AABB culling when rendering a zoomed-in region
        if clip_px_rect is not None and part.world_points:
            cx0, cy0, cx1, cy1 = clip_px_rect
            pts_px = [to_px(wx, wy) for wx, wy in part.world_points]
            xs = [p[0] for p in pts_px]
            ys = [p[1] for p in pts_px]
            if max(xs) < cx0 or min(xs) > cx1 or max(ys) < cy0 or min(ys) > cy1:
                continue
        else:
            pts_px = None

        painter.setOpacity(max(0.0, min(1.0, part.alpha)))

        if part.kind == "region" and len(part.world_points) == 4:
            dst = pts_px if pts_px is not None else [to_px(wx, wy) for wx, wy in part.world_points]
            reg = part.region
            if reg.rotate == 90:
                src = [
                    (float(reg.x + reg.height), float(reg.y + reg.width)),
                    (float(reg.x), float(reg.y + reg.width)),
                    (float(reg.x), float(reg.y)),
                    (float(reg.x + reg.height), float(reg.y)),
                ]
            else:
                src = [
                    (float(reg.x), float(reg.y + reg.height)),
                    (float(reg.x), float(reg.y)),
                    (float(reg.x + reg.width), float(reg.y)),
                    (float(reg.x + reg.width), float(reg.y + reg.height)),
                ]
            for tri in ((0, 1, 2), (0, 2, 3)):
                t = _triangle_affine(
                    (src[tri[0]], src[tri[1]], src[tri[2]]),
                    (dst[tri[0]], dst[tri[1]], dst[tri[2]]),
                )
                if t is None:
                    continue
                clip = QPainterPath()
                clip.addPolygon(
                    QPolygonF([QPointF(*dst[tri[0]]), QPointF(*dst[tri[1]]), QPointF(*dst[tri[2]])])
                )
                painter.save()
                painter.setClipPath(clip)
                painter.setTransform(t)
                painter.drawPixmap(0, 0, pm)
                painter.restore()

        elif part.kind == "mesh" and part.triangles and part.atlas_uvs:
            dst_all = pts_px if pts_px is not None else [to_px(wx, wy) for wx, wy in part.world_points]
            uv_all = part.atlas_uvs
            n_pts = min(len(dst_all), len(uv_all))
            for i0, i1, i2 in part.triangles:
                if i0 >= n_pts or i1 >= n_pts or i2 >= n_pts:
                    continue
                t = _triangle_affine(
                    (uv_all[i0], uv_all[i1], uv_all[i2]),
                    (dst_all[i0], dst_all[i1], dst_all[i2]),
                )
                if t is None:
                    continue
                clip = QPainterPath()
                clip.addPolygon(
                    QPolygonF([QPointF(*dst_all[i0]), QPointF(*dst_all[i1]), QPointF(*dst_all[i2])])
                )
                painter.save()
                painter.setClipPath(clip)
                painter.setTransform(t)
                painter.drawPixmap(0, 0, pm)
                painter.restore()


def render_assembled_to_qimage(
    assembled: AssembledSpine,
    page_images: List[Image.Image],
    canvas_size: int = 1024,
    *,
    page_pixmaps: Optional[List[QPixmap]] = None,
    hidden_regions: Optional[Set[str]] = None,
) -> Tuple[QImage, float, float, float]:
    """Render all assembled parts onto a transparent QImage.

    Returns:
        (qimage, scale, origin_x, origin_y) where screen_x = origin_x + wx * scale,
        screen_y = origin_y - wy * scale (Spine Y-up -> Qt Y-down).
    """
    img = QImage(canvas_size, canvas_size, QImage.Format_RGBA8888)
    img.fill(Qt.transparent)

    if not assembled.parts or (not page_images and not page_pixmaps):
        return img, 1.0, canvas_size / 2.0, canvas_size / 2.0

    min_x, min_y, max_x, max_y = assembled.bounds
    bw = max(10.0, max_x - min_x)
    bh = max(10.0, max_y - min_y)
    pad = canvas_size * 0.08
    scale = min((canvas_size - 2 * pad) / bw, (canvas_size - 2 * pad) / bh)
    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0
    origin_x = canvas_size / 2.0 - cx * scale
    origin_y = canvas_size / 2.0 + cy * scale

    pixmaps = page_pixmaps if page_pixmaps is not None else [pil_to_qpixmap(p) for p in page_images]

    painter = QPainter(img)
    # Disable path antialiasing on shared mesh triangle clip edges to eliminate hairline seams
    painter.setRenderHint(QPainter.Antialiasing, False)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

    def to_px(wx: float, wy: float) -> Tuple[float, float]:
        return (origin_x + wx * scale, origin_y - wy * scale)

    _paint_parts_onto_painter(
        painter,
        assembled,
        pixmaps,
        to_px,
        hidden_regions=hidden_regions,
    )
    painter.end()
    return img, scale, origin_x, origin_y


class SpineAssembledWidget(QWidget):
    """Interactive in-game assembled Spine viewer with HD zoom re-render & layer X-ray."""

    partSelected = pyqtSignal(str, str)  # (region_name, slot_name)

    def __init__(
        self,
        lamp: Optional[FoilLampController] = None,
        *,
        canvas_size: int = 1024,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._lamp = lamp
        self._assembled: Optional[AssembledSpine] = None
        self._page_images: List[Image.Image] = []
        self._page_pixmaps: List[QPixmap] = []
        self._rendered_pm: Optional[QPixmap] = None
        self._hd_viewport_pm: Optional[QPixmap] = None
        self._hd_viewport_rect = QRectF()
        self._hd_viewport_key: Optional[Tuple] = None
        self._render_scale = 1.0
        self._render_ox = 0.0
        self._render_oy = 0.0
        self._canvas_size = max(512, int(canvas_size))
        self._hidden_regions: Set[str] = set()
        self._selected_region_name: str = ""
        self._hover_region_name: str = ""
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._dragging_pan = False
        self._pan_start = QPointF()
        self._draw_rect = QRectF()
        self._error_text: str = ""

        self._hd_timer = QTimer(self)
        self._hd_timer.setSingleShot(True)
        self._hd_timer.setInterval(110)
        self._hd_timer.timeout.connect(self._rebuild_hd_viewport)

        self.setMouseTracking(True)
        self.setMinimumSize(300, 320)
        if lamp is not None:
            lamp.register(self)

    def set_spine(
        self,
        assembled: Optional[AssembledSpine],
        page_images: List[Image.Image],
        error_text: str = "",
        *,
        preserve_view: bool = False,
        hidden_regions: Optional[Set[str]] = None,
    ) -> None:
        self._assembled = assembled
        self._page_images = page_images
        self._page_pixmaps = [pil_to_qpixmap(p) for p in page_images] if page_images else []
        if hidden_regions is not None:
            self._hidden_regions = set(hidden_regions)
        elif not preserve_view:
            self._hidden_regions.clear()
        if not preserve_view:
            self._selected_region_name = ""
            self._hover_region_name = ""
            self._zoom = 1.0
            self._pan = QPointF(0.0, 0.0)
        self._error_text = error_text
        self._invalidate_hd_viewport()
        self._rebuild_base_pixmap()
        if preserve_view and self._zoom > 1.2:
            self._schedule_hd_viewport()
        self.update()

    def set_hidden_regions(self, hidden_regions: Set[str]) -> None:
        new_set = set(hidden_regions)
        if new_set == self._hidden_regions:
            return
        self._hidden_regions = new_set
        self._invalidate_hd_viewport()
        self._rebuild_base_pixmap()
        if self._zoom > 1.2:
            self._rebuild_hd_viewport()
        self.update()

    def set_custom_draw_order(self, top_to_bottom_regions: List[str]) -> None:
        """Reorder `self._assembled.parts` to match a top-to-bottom region list and re-render."""
        if self._assembled is None or not self._assembled.parts:
            return
        bottom_to_top = list(reversed(top_to_bottom_regions))
        rank = {name: idx for idx, name in enumerate(bottom_to_top)}
        fallback_base = len(bottom_to_top)
        self._assembled.parts = [
            p
            for _k, p in sorted(
                enumerate(self._assembled.parts),
                key=lambda pair: (rank.get(pair[1].region.name, fallback_base + pair[0]), pair[0]),
            )
        ]
        self._invalidate_hd_viewport()
        self._rebuild_base_pixmap()
        if self._zoom > 1.2:
            self._rebuild_hd_viewport()
        self.update()

    def _rebuild_base_pixmap(self) -> None:
        if self._assembled is not None and self._assembled.parts and self._page_pixmaps:
            qimg, sc, ox, oy = render_assembled_to_qimage(
                self._assembled,
                self._page_images,
                self._canvas_size,
                page_pixmaps=self._page_pixmaps,
                hidden_regions=self._hidden_regions,
            )
            self._rendered_pm = QPixmap.fromImage(qimg)
            self._render_scale = sc
            self._render_ox = ox
            self._render_oy = oy
        else:
            self._rendered_pm = None

    def _invalidate_hd_viewport(self) -> None:
        self._hd_viewport_pm = None
        self._hd_viewport_key = None

    def _schedule_hd_viewport(self) -> None:
        if self._assembled is None or not self._page_pixmaps:
            return
        if self._zoom <= 1.2:
            self._invalidate_hd_viewport()
            return
        self._hd_timer.start()

    def _rebuild_hd_viewport(self) -> None:
        if self._assembled is None or not self._page_pixmaps or self._zoom <= 1.2:
            self._invalidate_hd_viewport()
            return
        outer = QRectF(self.rect()).adjusted(6, 6, -6, -6)
        if outer.width() < 20 or outer.height() < 20:
            return
        draw_rect = self._compute_draw_rect()
        if draw_rect.width() <= 1:
            return

        dpr = max(1.0, min(2.0, float(self.devicePixelRatioF())))
        img_w = max(16, int(round(outer.width() * dpr)))
        img_h = max(16, int(round(outer.height() * dpr)))
        view_key = (
            img_w,
            img_h,
            round(self._zoom, 4),
            round(self._pan.x(), 2),
            round(self._pan.y(), 2),
            len(self._hidden_regions),
        )
        if self._hd_viewport_key == view_key and self._hd_viewport_pm is not None:
            return

        qimg = QImage(img_w, img_h, QImage.Format_RGBA8888)
        qimg.fill(Qt.transparent)
        painter = QPainter(qimg)
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        # Map world (wx, wy) directly into native HD viewport pixels (0..img_w, 0..img_h)
        k_scale = (draw_rect.width() / float(self._canvas_size)) * dpr
        ox_px = (draw_rect.left() - outer.left()) * dpr + self._render_ox * k_scale
        oy_px = (draw_rect.top() - outer.top()) * dpr + self._render_oy * k_scale
        w_scale = self._render_scale * k_scale

        def to_px(wx: float, wy: float) -> Tuple[float, float]:
            return (ox_px + wx * w_scale, oy_px - wy * w_scale)

        _paint_parts_onto_painter(
            painter,
            self._assembled,
            self._page_pixmaps,
            to_px,
            hidden_regions=self._hidden_regions,
            clip_px_rect=(-4.0, -4.0, float(img_w + 4), float(img_h + 4)),
        )
        painter.end()

        self._hd_viewport_pm = QPixmap.fromImage(qimg)
        self._hd_viewport_rect = outer
        self._hd_viewport_key = view_key
        self.update()

    def set_selected_region(self, region_name: str) -> None:
        if self._selected_region_name != region_name:
            self._selected_region_name = region_name
            self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._invalidate_hd_viewport()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._invalidate_hd_viewport()
        if self._zoom > 1.2:
            self._schedule_hd_viewport()

    def _compute_draw_rect(self) -> QRectF:
        outer = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        base_side = min(outer.width(), outer.height()) * self._zoom
        cx = outer.center().x() + self._pan.x()
        cy = outer.center().y() + self._pan.y()
        return QRectF(cx - base_side / 2.0, cy - base_side / 2.0, base_side, base_side)

    def _widget_to_world(self, pos: QPointF) -> Optional[Tuple[float, float]]:
        if self._draw_rect.width() <= 1 or self._render_scale <= 0:
            return None
        # Widget pixel -> offscreen canvas pixel (0..canvas_size)
        cx = (pos.x() - self._draw_rect.left()) / self._draw_rect.width() * self._canvas_size
        cy = (pos.y() - self._draw_rect.top()) / self._draw_rect.height() * self._canvas_size
        wx = (cx - self._render_ox) / self._render_scale
        wy = (self._render_oy - cy) / self._render_scale
        return wx, wy

    def _world_to_widget(self, wx: float, wy: float) -> QPointF:
        cx = self._render_ox + wx * self._render_scale
        cy = self._render_oy - wy * self._render_scale
        sx = self._draw_rect.left() + (cx / self._canvas_size) * self._draw_rect.width()
        sy = self._draw_rect.top() + (cy / self._canvas_size) * self._draw_rect.height()
        return QPointF(sx, sy)

    def _hit_test_part(self, pos: QPointF) -> Optional[RenderablePart]:
        if self._assembled is None or not self._page_images:
            return None
        world = self._widget_to_world(pos)
        if world is None:
            return None
        wx, wy = world

        # Walk reverse draw order (topmost visible part first, skipping X-ray hidden parts!)
        for part in reversed(self._assembled.parts):
            if part.region.name in self._hidden_regions:
                continue
            pidx = part.region.page_index
            if not (0 <= pidx < len(self._page_images)):
                continue
            page = self._page_images[pidx]
            pw, ph = page.size

            if part.kind == "region" and len(part.world_points) == 4:
                reg = part.region
                if reg.rotate == 90:
                    uvs = [
                        (float(reg.x + reg.height), float(reg.y + reg.width)),
                        (float(reg.x), float(reg.y + reg.width)),
                        (float(reg.x), float(reg.y)),
                        (float(reg.x + reg.height), float(reg.y)),
                    ]
                else:
                    uvs = [
                        (float(reg.x), float(reg.y + reg.height)),
                        (float(reg.x), float(reg.y)),
                        (float(reg.x + reg.width), float(reg.y)),
                        (float(reg.x + reg.width), float(reg.y + reg.height)),
                    ]
                for i0, i1, i2 in ((0, 1, 2), (0, 2, 3)):
                    bary = _point_in_triangle_barycentric(
                        wx, wy, part.world_points[i0], part.world_points[i1], part.world_points[i2]
                    )
                    if bary is not None:
                        ax = int(round(bary[0] * uvs[i0][0] + bary[1] * uvs[i1][0] + bary[2] * uvs[i2][0]))
                        ay = int(round(bary[0] * uvs[i0][1] + bary[1] * uvs[i1][1] + bary[2] * uvs[i2][1]))
                        if 0 <= ax < pw and 0 <= ay < ph and page.getpixel((ax, ay))[3] >= 20:
                            return part

            elif part.kind == "mesh" and part.triangles and part.atlas_uvs:
                n_pts = min(len(part.world_points), len(part.atlas_uvs))
                for i0, i1, i2 in part.triangles:
                    if i0 >= n_pts or i1 >= n_pts or i2 >= n_pts:
                        continue
                    bary = _point_in_triangle_barycentric(
                        wx, wy, part.world_points[i0], part.world_points[i1], part.world_points[i2]
                    )
                    if bary is not None:
                        u0, u1, u2 = part.atlas_uvs[i0], part.atlas_uvs[i1], part.atlas_uvs[i2]
                        ax = int(round(bary[0] * u0[0] + bary[1] * u1[0] + bary[2] * u2[0]))
                        ay = int(round(bary[0] * u0[1] + bary[1] * u1[1] + bary[2] * u2[1]))
                        if 0 <= ax < pw and 0 <= ay < ph and page.getpixel((ax, ay))[3] >= 20:
                            return part
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.RightButton or event.button() == Qt.MiddleButton:
            self._dragging_pan = True
            self._pan_start = QPointF(event.pos()) - self._pan
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._assembled is not None:
            self._draw_rect = self._compute_draw_rect()
            hit = self._hit_test_part(event.pos())
            if hit is not None:
                self._selected_region_name = hit.region.name
                self.update()
                self.partSelected.emit(hit.region.name, hit.slot_name)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging_pan:
            self._pan = QPointF(event.pos()) - self._pan_start
            self._invalidate_hd_viewport()
            self.update()
            return
        if self._assembled is not None and self._rendered_pm is not None:
            self._draw_rect = self._compute_draw_rect()
            hit = self._hit_test_part(event.pos())
            new_hover = hit.region.name if hit else ""
            if new_hover != self._hover_region_name:
                self._hover_region_name = new_hover
                self.setCursor(Qt.PointingHandCursor if new_hover else Qt.ArrowCursor)
                self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging_pan:
            self._dragging_pan = False
            self.setCursor(Qt.ArrowCursor)
            self._schedule_hd_viewport()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._rendered_pm is None:
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        old_zoom = self._zoom
        factor = 1.18 if delta > 0 else (1.0 / 1.18)
        new_zoom = max(0.5, min(12.0, old_zoom * factor))
        if abs(new_zoom - old_zoom) < 1e-5:
            return

        # Keep the point under the mouse cursor fixed while zooming (Photoshop/Spine feel!)
        outer = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        cursor_rel = QPointF(event.pos()) - outer.center()
        ratio = new_zoom / old_zoom
        self._pan = cursor_rel - (cursor_rel - self._pan) * ratio
        self._zoom = new_zoom
        self._invalidate_hd_viewport()
        self._schedule_hd_viewport()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        pal = get_ui_palette()
        painter.fillRect(self.rect(), QColor(pal.bg_input))
        outer = QRectF(self.rect()).adjusted(6, 6, -6, -6)

        if self._rendered_pm is None:
            idle_c = QColor(22, 21, 32, 55) if pal.is_light else QColor(255, 255, 255, 36)
            painter.setPen(QPen(idle_c, 1.4, Qt.DashLine))
            painter.setBrush(QColor(pal.bg_subcard))
            painter.drawRoundedRect(outer, 10, 10)
            msg = self._error_text or "导入完整的 .skel + .atlas + .png 后\n此处将实时渲染局内组装形象\n\n左键点击小人任意部位 → 右侧高亮部件轮廓"
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(outer, Qt.AlignCenter | Qt.TextWordWrap, msg)
            return

        _draw_warm_checker(painter, outer)
        self._draw_rect = self._compute_draw_rect()

        painter.save()
        painter.setClipRect(outer)
        if self._hd_viewport_pm is not None and self._zoom > 1.2:
            painter.drawPixmap(
                self._hd_viewport_rect,
                self._hd_viewport_pm,
                QRectF(0, 0, self._hd_viewport_pm.width(), self._hd_viewport_pm.height()),
            )
        else:
            painter.drawPixmap(
                self._draw_rect,
                self._rendered_pm,
                QRectF(0, 0, self._rendered_pm.width(), self._rendered_pm.height()),
            )

        # Draw iridescent highlight outline for hovered / selected part on assembled view
        if self._assembled is not None:
            shift = (self._lamp.norm_x * 0.75 + self._lamp.phase * 0.04) if self._lamp else 0.35
            sel_color = sample_diffraction_color(shift + 0.18, light_mode=False, alpha=245)
            sel_color = QColor(
                max(145, sel_color.red()),
                max(210, sel_color.green()),
                max(235, sel_color.blue()),
                245,
            )
            for target_name, color, width in (
                (self._hover_region_name, QColor(220, 225, 245, 140), 1.2),
                (self._selected_region_name, sel_color, 2.2),
            ):
                if not target_name or target_name in self._hidden_regions:
                    continue
                for part in self._assembled.parts:
                    if part.region.name != target_name:
                        continue
                    painter.setPen(QPen(color, width))
                    painter.setBrush(QColor(color.red(), color.green(), color.blue(), 42))
                    if part.kind == "region":
                        poly = QPolygonF([self._world_to_widget(x, y) for x, y in part.world_points])
                        painter.drawPolygon(poly)
                    elif part.kind == "mesh":
                        # Draw bounding polygon & soft highlight fill for all triangles of this part
                        for i0, i1, i2 in part.triangles:
                            if i0 < len(part.world_points) and i1 < len(part.world_points) and i2 < len(part.world_points):
                                tri = QPolygonF([
                                    self._world_to_widget(*part.world_points[i0]),
                                    self._world_to_widget(*part.world_points[i1]),
                                    self._world_to_widget(*part.world_points[i2]),
                                ])
                                painter.setPen(Qt.NoPen)
                                painter.drawPolygon(tri)
                        # Draw crisp bounding frame around the selected part
                        xs = [self._world_to_widget(x, y).x() for x, y in part.world_points]
                        ys = [self._world_to_widget(x, y).y() for x, y in part.world_points]
                        if xs and ys:
                            painter.setBrush(Qt.NoBrush)
                            painter.setPen(QPen(color, width))
                            painter.drawRoundedRect(
                                QRectF(min(xs) - 2, min(ys) - 2, max(xs) - min(xs) + 4, max(ys) - min(ys) + 4),
                                4,
                                4,
                            )
        painter.restore()

        # Subtle frame & bottom info pill
        frame_c = QColor(22, 21, 32, 36) if pal.is_light else QColor(255, 255, 255, 26)
        painter.setPen(QPen(frame_c, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(outer, 8, 8)

        label_text = (
            f"已选零件：{self._selected_region_name}  （滚轮缩放 · 右键拖拽）"
            if self._selected_region_name
            else "左键点击画面任意部位定位零件  ·  滚轮缩放  ·  右键拖拽"
        )
        pill = QRectF(outer.left() + 10, outer.bottom() - 32, outer.width() - 20, 24)
        painter.setPen(QPen(frame_c, 1.0))
        pill_bg = QColor(255, 255, 255, 225) if pal.is_light else QColor(16, 15, 22, 215)
        painter.setBrush(pill_bg)
        painter.drawRoundedRect(pill, 12, 12)
        sel_text_c = QColor(pal.accent_focus) if pal.is_light else sample_diffraction_color(0.25, light_mode=False)
        painter.setPen(sel_text_c if self._selected_region_name else QColor(pal.text_muted))
        painter.setFont(make_app_font(scale=0.86))
        painter.drawText(pill, Qt.AlignCenter, label_text)


class SpineAtlasHighlightWidget(QWidget):
    """Atlas PNG viewer that highlights the exact contour & bounding box of the selected part."""

    regionSelected = pyqtSignal(str)
    fileDropped = pyqtSignal(str)
    clickedEmpty = pyqtSignal()

    def __init__(self, lamp: Optional[FoilLampController] = None, parent=None) -> None:
        super().__init__(parent)
        self._lamp = lamp
        self._page_img: Optional[Image.Image] = None
        self._page_pm: Optional[QPixmap] = None
        self._regions: Dict[str, AtlasRegion] = {}
        self._selected_name: str = ""
        self._contour_cache: Dict[str, QPixmap] = {}
        self._img_rect = QRectF()
        self._drag_hover = False

        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setMinimumSize(300, 320)
        if lamp is not None:
            lamp.register(self)

    def set_atlas_data(
        self,
        page_img: Optional[Image.Image],
        regions: Dict[str, AtlasRegion],
    ) -> None:
        self._page_img = page_img.convert("RGBA") if page_img is not None else None
        self._page_pm = pil_to_qpixmap(self._page_img) if self._page_img is not None else None
        self._regions = dict(regions)
        self._selected_name = ""
        self._contour_cache.clear()
        self.update()

    def set_selected_region(self, region_name: str) -> None:
        if self._selected_name != region_name:
            self._selected_name = region_name
            self.update()

    def _get_contour_pm(self, reg: AtlasRegion) -> Optional[QPixmap]:
        if self._page_img is None:
            return None
        if reg.name not in self._contour_cache:
            ov = build_region_contour_overlay(self._page_img, reg, (132, 232, 255, 255))
            self._contour_cache[reg.name] = pil_to_qpixmap(ov)
        return self._contour_cache[reg.name]

    def _compute_image_rect(self) -> QRectF:
        if self._page_pm is None or self._page_pm.isNull():
            return QRectF()
        outer = QRectF(self.rect()).adjusted(10, 10, -10, -40)
        scale = min(outer.width() / self._page_pm.width(), outer.height() / self._page_pm.height())
        w = self._page_pm.width() * scale
        h = self._page_pm.height() * scale
        return QRectF(outer.center().x() - w / 2.0, outer.center().y() - h / 2.0, w, h)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    self._drag_hover = True
                    event.acceptProposedAction()
                    self.update()
                    return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drag_hover = False
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:
        self._drag_hover = False
        self.update()
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    event.acceptProposedAction()
                    self.fileDropped.emit(url.toLocalFile())
                    return

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        if self._page_img is None:
            self.clickedEmpty.emit()
            return
        self._img_rect = self._compute_image_rect()
        if not self._img_rect.contains(event.pos()):
            return
        ax = int((event.pos().x() - self._img_rect.left()) / self._img_rect.width() * self._page_img.width)
        ay = int((event.pos().y() - self._img_rect.top()) / self._img_rect.height() * self._page_img.height)
        for name, reg in self._regions.items():
            px, py, pw, ph = reg.packed_rect
            if px <= ax < px + pw and py <= ay < py + ph:
                self._selected_name = name
                self.update()
                self.regionSelected.emit(name)
                return

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        pal = get_ui_palette()
        painter.fillRect(self.rect(), QColor(pal.bg_input))
        outer = QRectF(self.rect()).adjusted(6, 6, -6, -6)

        if self._page_pm is None or self._page_img is None:
            idle_c = QColor(22, 21, 32, 55) if pal.is_light else QColor(255, 255, 255, 36)
            pen_c = sample_diffraction_color(0.25, light_mode=False) if self._drag_hover else idle_c
            painter.setPen(QPen(pen_c, 1.4, Qt.DashLine))
            painter.setBrush(QColor(pal.bg_subcard))
            painter.drawRoundedRect(outer, 10, 10)
            painter.setPen(QColor(pal.text_muted))
            painter.drawText(
                outer,
                Qt.AlignCenter | Qt.TextWordWrap,
                "拖入 .skel / .atlas / .png 或小人文件夹到此处\n（点击顶部「从本机游戏提取原版小人」也可直接载入）",
            )
            return

        self._img_rect = self._compute_image_rect()
        ir = self._img_rect
        _draw_warm_checker(painter, ir)
        painter.drawPixmap(ir, self._page_pm, QRectF(0, 0, self._page_pm.width(), self._page_pm.height()))

        # If a region is selected, dim the rest slightly and draw crisp pixel contour + gold callout!
        reg = self._regions.get(self._selected_name)
        if reg is not None:
            px, py, pw, ph = reg.packed_rect
            sx = ir.width() / self._page_img.width
            sy = ir.height() / self._page_img.height
            reg_rect = QRectF(ir.left() + px * sx, ir.top() + py * sy, pw * sx, ph * sy)

            # Subtle dimming veil outside selected region
            scrim = QPainterPath()
            scrim.addRect(ir)
            scrim.addRect(reg_rect)
            scrim.setFillRule(Qt.OddEvenFill)
            painter.fillPath(scrim, QColor(12, 11, 16, 130))

            # Pixel-exact silhouette contour overlay
            contour_pm = self._get_contour_pm(reg)
            if contour_pm is not None:
                painter.drawPixmap(reg_rect, contour_pm, QRectF(0, 0, contour_pm.width(), contour_pm.height()))

            # Live holographic diffraction bounding box
            shift = (self._lamp.norm_x * 0.8 + self._lamp.phase * 0.04) if self._lamp else 0.28
            box_grad = make_foil_linear_gradient(
                reg_rect.topLeft(),
                reg_rect.bottomRight(),
                shift=shift,
                light_mode=False,
                alpha=255,
                stops=10,
            )
            painter.setPen(QPen(QBrush(box_grad), 2.1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(reg_rect.adjusted(-1.5, -1.5, 1.5, 1.5))

            # Floating label pill near the region
            tag_text = f" {reg.name} ({pw}×{ph}) "
            painter.setFont(make_app_font(bold=True, scale=0.86))
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(tag_text) + 12
            th = fm.height() + 6
            tx = min(ir.right() - tw - 4, max(ir.left() + 4, reg_rect.left()))
            ty = reg_rect.top() - th - 4
            if ty < ir.top() + 4:
                ty = min(ir.bottom() - th - 4, reg_rect.bottom() + 4)
            badge_rect = QRectF(tx, ty, tw, th)
            painter.setPen(QPen(QBrush(box_grad), 1.1))
            painter.setBrush(QColor(255, 255, 255, 235) if pal.is_light else QColor(16, 15, 22, 235))
            painter.drawRoundedRect(badge_rect, 7, 7)
            painter.setPen(QColor(pal.text_primary))
            painter.drawText(badge_rect, Qt.AlignCenter, tag_text)

        # Frame
        frame_c = QColor(22, 21, 32, 36) if pal.is_light else QColor(255, 255, 255, 26)
        border_c = sample_diffraction_color(0.25, light_mode=False) if self._drag_hover else frame_c
        painter.setPen(QPen(border_c, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(outer, 8, 8)

        # Bottom status bar
        info = (
            f"部件：{reg.name} · 位置 ({reg.x}, {reg.y}) · 尺寸 {reg.packed_rect[2]}×{reg.packed_rect[3]}"
            if reg is not None
            else f"贴图尺寸 {self._page_img.width}×{self._page_img.height} · 共 {len(self._regions)} 个部件（点击部件反向定位）"
        )
        pill = QRectF(outer.left() + 10, outer.bottom() - 30, outer.width() - 20, 24)
        painter.setPen(QPen(frame_c, 1.0))
        painter.setBrush(QColor(255, 255, 255, 225) if pal.is_light else QColor(16, 15, 22, 215))
        painter.drawRoundedRect(pill, 12, 12)
        sel_text_c = QColor(pal.accent_focus) if pal.is_light else sample_diffraction_color(0.25, light_mode=False)
        painter.setPen(sel_text_c if reg is not None else QColor(pal.text_muted))
        painter.setFont(make_app_font(scale=0.86))
        painter.drawText(pill, Qt.AlignCenter, info)
