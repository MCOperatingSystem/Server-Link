# SPDX-License-Identifier: GPL-3.0-or-later
"""A small node editor canvas (dark, like Audio Nodes): boxes with input dots on the left
and output dots on the right, wires dragged from an output to an input. The network view
and the inside view of a machine are both built on it."""

import math

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPainterPathStroker, QPen
from PyQt6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView

BG = QColor(30, 30, 30)
GRID = QColor(42, 42, 42)
NODE = QColor(48, 48, 52)
HEADER = QColor(62, 62, 68)
EDGE = QColor(80, 80, 88)
PICKED = QColor(90, 160, 255)
TEXT = QColor(225, 225, 225)
MUTED = QColor(150, 150, 150)
LOCKED = QColor(230, 180, 60)
HEAD, ROW = 44, 26


class Port:
    """One row of a box: a label, a dot on the left (input), right (output) or both."""

    def __init__(self, key, label, color, left=False, right=False, note=""):
        self.key, self.label, self.color, self.left, self.right, self.note = key, label, QColor(color), left, right, note


class Box(QGraphicsItem):
    def __init__(self, canvas, key, title, subtitle="", ports=(), width=240, color=None, movable=True,
                 footer="", online=None, locked=False):
        super().__init__()
        self.canvas, self.key, self.title, self.subtitle = canvas, key, title, subtitle
        self.ports, self.width, self.color, self.footer = list(ports), width, color, footer
        self.online, self.locked = online, locked
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, movable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(2)

    def height(self):
        return HEAD + ROW * max(len(self.ports), 0) + (24 if self.footer else 8)

    def boundingRect(self):
        return QRectF(-8, -4, self.width + 16, self.height() + 8)

    def port_pos(self, key, output):
        for i, port in enumerate(self.ports):
            if port.key == key:
                return self.mapToScene(QPointF(self.width if output else 0, HEAD + ROW * i + ROW / 2))
        return self.mapToScene(QPointF(self.width if output else 0, HEAD / 2))

    def port_at(self, scene_pos):
        p = self.mapFromScene(scene_pos)
        for i, port in enumerate(self.ports):
            y = HEAD + ROW * i + ROW / 2
            for output, x, on in ((False, 0, port.left), (True, self.width, port.right)):
                if on and math.hypot(p.x() - x, p.y() - y) < 11:
                    return port.key, output
        return None

    def paint(self, p, option, widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width
        edge = PICKED if self.isSelected() else (LOCKED if self.locked else EDGE)
        p.setPen(QPen(edge, 2 if self.isSelected() or self.locked else 1))
        p.setBrush(NODE)
        p.drawRoundedRect(QRectF(0, 0, w, self.height()), 8, 8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.color).darker(260) if self.color else HEADER)
        p.drawRoundedRect(QRectF(0, 0, w, HEAD), 8, 8)
        if self.online is not None:
            p.setBrush(QColor(60, 200, 90) if self.online else QColor(110, 110, 110))
            p.drawEllipse(QPointF(w - 16, 16), 5, 5)
        f = QFont()
        f.setBold(True)
        f.setPointSize(10)
        p.setFont(f)
        p.setPen(TEXT)
        title = ("🔒 " if self.locked else "") + self.title
        p.drawText(QRectF(10, 3, w - 34, 22), Qt.AlignmentFlag.AlignVCenter, title)
        f.setBold(False)
        f.setPointSize(8)
        p.setFont(f)
        p.setPen(MUTED)
        p.drawText(QRectF(10, 23, w - 20, 16), Qt.AlignmentFlag.AlignVCenter, self.subtitle)
        f.setPointSize(9)
        for i, port in enumerate(self.ports):
            y = HEAD + ROW * i
            p.setFont(f)
            p.setPen(TEXT)
            align = Qt.AlignmentFlag.AlignVCenter | (
                Qt.AlignmentFlag.AlignLeft if port.left and not port.right else
                Qt.AlignmentFlag.AlignRight if port.right and not port.left else Qt.AlignmentFlag.AlignHCenter)
            p.drawText(QRectF(16, y, w - 32, ROW), align, port.label + (f"  {port.note}" if port.note else ""))
            for x, on in ((0, port.left), (w, port.right)):
                if on:
                    p.setPen(QPen(port.color.darker(150), 1.5))
                    p.setBrush(port.color)
                    p.drawEllipse(QPointF(x, y + ROW / 2), 6, 6)
        if self.footer:
            p.setPen(MUTED)
            f.setPointSize(8)
            p.setFont(f)
            p.drawText(QRectF(10, self.height() - 24, w - 20, 20), Qt.AlignmentFlag.AlignVCenter, self.footer)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.canvas.relayout()
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.canvas.moved.emit(self.key, self.pos().x(), self.pos().y())


class Wire(QGraphicsPathItem):
    """From an output (a box's port) to an input. Arrows show the way things flow."""

    def __init__(self, canvas, key, src, dst, color, label="", dashed=False, both=False):
        super().__init__()
        self.canvas, self.key, self.src, self.dst = canvas, key, src, dst  # (box key, port key)
        self.color, self.label, self.dashed, self.both = QColor(color), label, dashed, both
        self.lane = 0
        self.label_pos = QPointF()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setZValue(1)

    def ends(self):
        a, b = self.canvas.boxes.get(self.src[0]), self.canvas.boxes.get(self.dst[0])
        if not a or not b:
            return None
        return a.port_pos(self.src[1], True), b.port_pos(self.dst[1], False)

    def backwards(self):
        e = self.ends()
        return bool(e) and e[1].x() <= e[0].x() + 40 and abs(e[1].y() - e[0].y()) <= 120

    def relayout(self):
        path = QPainterPath()
        e = self.ends()
        if e:
            a, b = e
            path.moveTo(a)
            if not self.backwards():
                dx = max(60.0, (b.x() - a.x()) / 2)
                path.cubicTo(a + QPointF(dx, 0), b - QPointF(dx, 0), b)
                self.label_pos = (a + b) / 2 if b.x() - a.x() < 400 else b - QPointF(120, 0)
            else:  # (going back left: under the boxes, each in its own lane)
                drop = 150.0 + 45 * self.lane + abs(b.y() - a.y()) / 2
                path.cubicTo(a + QPointF(160, drop), b + QPointF(-160, drop), b)
                self.label_pos = (a + b) / 2 + QPointF(0, 0.75 * drop + 12)
        self.prepareGeometryChange()
        self.setPath(path)

    def paint(self, p, option, widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(self.color, 4 if self.isSelected() else 2.5)
        if self.dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self.path())
        e = self.ends()
        if e:
            p.setBrush(self.color)
            p.setPen(Qt.PenStyle.NoPen)
            for end, sign in ((e[1], -1), (e[0], 1)) if self.both else ((e[1], -1),):
                arrow = QPainterPath(end)
                arrow.lineTo(end + QPointF(12 * sign, -6))
                arrow.lineTo(end + QPointF(12 * sign, 6))
                arrow.closeSubpath()
                p.drawPath(arrow)
        if self.label:
            f = QFont()
            f.setPointSize(8)
            p.setFont(f)
            rect = QRectF(self.label_pos.x() - 110, self.label_pos.y() - 22, 220, 16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 20, 20, 210))
            width = p.fontMetrics().horizontalAdvance(self.label) + 14
            p.drawRoundedRect(QRectF(self.label_pos.x() - width / 2, rect.y(), width, 16), 4, 4)
            p.setPen(TEXT)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.label)

    def shape(self):
        s = QPainterPathStroker()
        s.setWidth(14)
        return s.createStroke(self.path())

    def boundingRect(self):
        return super().boundingRect().adjusted(-130, -30, 130, 30)


class Canvas(QGraphicsView):
    """picked(kind, key): "box", "wire" or "" was clicked. connect(src, dst): a wire was
    dragged from (box, port) output to (box, port) input. moved(box, x, y). menu(kind, key,
    scene point, global point): right click."""
    picked = pyqtSignal(str, object)
    connect = pyqtSignal(object, object)
    moved = pyqtSignal(object, float, float)
    menu = pyqtSignal(str, object, QPointF, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(BG)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.boxes, self.wires = {}, {}
        self.editable = False
        self.dragging = None
        self.auto_fit = True
        self.scene_.selectionChanged.connect(self.selection)

    def clear(self):
        self.scene_.blockSignals(True)
        self.scene_.clear()
        self.boxes, self.wires = {}, {}
        self.scene_.blockSignals(False)

    def add_box(self, box, x, y):
        box.setPos(x, y)
        self.scene_.addItem(box)
        self.boxes[box.key] = box
        return box

    def add_wire(self, wire):
        self.scene_.addItem(wire)
        self.wires[wire.key] = wire
        return wire

    def done(self, picked=None):
        """After adding everything: lay out wires, pick again, fit the first time."""
        self.relayout()
        if picked:
            item = (self.boxes if picked[0] == "box" else self.wires).get(picked[1])
            if item:
                self.scene_.blockSignals(True)
                item.setSelected(True)
                self.scene_.blockSignals(False)
        rect = self.scene_.itemsBoundingRect().adjusted(-300, -300, 300, 300)
        self.setSceneRect(rect.united(QRectF(-400, -300, 1200, 800)))
        if self.auto_fit:
            self.fit()

    def relayout(self):
        lane = 0
        for w in self.wires.values():
            w.lane = lane
            if w.backwards():
                lane += 1
            w.relayout()

    def fit(self):
        box = QRectF()
        for item in list(self.boxes.values()) + list(self.wires.values()):
            box = box.united(item.sceneBoundingRect())
        if box.isEmpty():
            return
        box = box.adjusted(-40, -40, 40, 40)
        self.resetTransform()
        view = self.viewport().rect()
        scale = min(1.0, view.width() / max(box.width(), 1), view.height() / max(box.height(), 1))
        self.scale(scale, scale)
        self.centerOn(box.center())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit:
            self.fit()

    def picked_now(self):
        for item in self.scene_.selectedItems():
            if isinstance(item, Box):
                return "box", item.key
            if isinstance(item, Wire):
                return "wire", item.key
        return None

    def selection(self):
        sel = self.picked_now()
        self.picked.emit(*(sel or ("", None)))

    def drawBackground(self, p, rect):
        super().drawBackground(p, rect)
        p.setPen(QPen(GRID, 1))
        step = 40
        x = math.floor(rect.left() / step) * step
        while x < rect.right():
            p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += step
        y = math.floor(rect.top() / step) * step
        while y < rect.bottom():
            p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += step

    def port_under(self, scene_pos):
        for box in self.boxes.values():
            hit = box.port_at(scene_pos)
            if hit:
                return box, hit[0], hit[1]
        return None

    def mousePressEvent(self, event):
        pos = self.mapToScene(event.position().toPoint())
        hit = self.port_under(pos) if self.editable and event.button() == Qt.MouseButton.LeftButton else None
        if hit:
            box, key, output = hit
            color = next((p.color for p in box.ports if p.key == key), TEXT)
            temp = QGraphicsPathItem()
            temp.setPen(QPen(color, 2.5, Qt.PenStyle.DashLine))
            temp.setZValue(5)
            self.scene_.addItem(temp)
            self.dragging = (box, key, output, temp)
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self.auto_fit = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.dragging:
            box, key, output, temp = self.dragging
            a = box.port_pos(key, output)
            b = self.mapToScene(event.position().toPoint())
            if not output:
                a, b = b, a
            dx = max(60.0, abs(b.x() - a.x()) / 2)
            path = QPainterPath(a)
            path.cubicTo(a + QPointF(dx, 0), b - QPointF(dx, 0), b)
            temp.setPath(path)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.dragging:
            box, key, output, temp = self.dragging
            self.dragging = None
            self.scene_.removeItem(temp)
            hit = self.port_under(self.mapToScene(event.position().toPoint()))
            if hit and hit[0] is box and hit[1] == key:  # (a click on a dot, no drag)
                self.menu.emit("port", (box.key, key), self.mapToScene(event.position().toPoint()),
                               event.globalPosition().toPoint())
                return
            if hit and hit[0] is not box and hit[2] != output:
                src = (box.key, key) if output else (hit[0].key, hit[1])
                dst = (hit[0].key, hit[1]) if output else (box.key, key)
                self.connect.emit(src, dst)
            elif not hit:
                # dropped on a box's body: the box itself (the network view makes a new channel)
                item = self.itemAt(event.position().toPoint())
                while item is not None and not isinstance(item, Box):
                    item = item.parentItem()
                if isinstance(item, Box) and item is not box:
                    src = (box.key, key) if output else (item.key, None)
                    dst = (item.key, None) if output else (box.key, key)
                    self.connect.emit(src, dst)
            return
        super().mouseReleaseEvent(event)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)

    def wheelEvent(self, event):
        self.auto_fit = False
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        while item is not None and not isinstance(item, (Box, Wire)):
            item = item.parentItem()
        kind = "box" if isinstance(item, Box) else "wire" if isinstance(item, Wire) else ""
        self.menu.emit(kind, item.key if item else None, self.mapToScene(event.pos()), event.globalPos())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.editable:
            sel = self.picked_now()
            if sel:
                self.menu.emit("delete:" + sel[0], sel[1], QPointF(), None)
                return
        super().keyPressEvent(event)
