# SPDX-License-Identifier: GPL-3.0-or-later
"""A small node editor canvas, dark and controlled like Audio Nodes: boxes with input dots on
the left and output dots on the right, wires dragged from an output to an input. The network
view and the inside view of a machine are both built on it.

Mouse: left-drag on empty space draws a selection box (Shift/Ctrl adds to the selection),
click picks a box, Ctrl+click adds/removes it, dragging a box moves every picked box, drag
from a dot makes a wire (dropped on a box's body: the input that fits; dropped on empty
space: a menu of what can take it), grabbing a wire's input end moves it somewhere else,
middle-drag pans, the wheel zooms around the mouse, right-click opens a menu (on empty
space: add a node). Keys: Delete removes the picked ones, Ctrl+A picks all, Shift+A adds a
node at the mouse, Ctrl+L tidies (Ctrl+Z undoes it), Ctrl+0 back to 100 %, Home shows all,
Esc lets go of a wire."""

import math

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QCursor, QFont, QPainter, QPainterPath, QPainterPathStroker, QPen
from PyQt6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView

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
        self.movable = movable  # (the canvas moves boxes itself, all the picked ones together)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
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


LOOSE = 110  # (how far a wire with an end that isn't plugged in yet sticks out of its dot)


class Wire(QGraphicsPathItem):
    """From an output (a box's port) to an input. Arrows show the way things flow. Either end
    may be None (not plugged in yet): then it's a short loose end sticking out of the other dot."""

    def __init__(self, canvas, key, src, dst, color, label="", dashed=False, both=False):
        super().__init__()
        self.canvas, self.key = canvas, key
        self.src, self.dst = src or (None, None), dst or (None, None)  # (box key, port key)
        self.color, self.label, self.dashed, self.both = QColor(color), label, dashed, both
        self.lane = 0
        self.label_pos = QPointF()
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setZValue(1)

    def loose(self):
        """Which end isn't plugged in: "src", "dst" or None."""
        a, b = self.canvas.boxes.get(self.src[0]), self.canvas.boxes.get(self.dst[0])
        if a and not b:
            return "dst"
        if b and not a:
            return "src"
        return None

    def ends(self):
        a, b = self.canvas.boxes.get(self.src[0]), self.canvas.boxes.get(self.dst[0])
        if a and b:
            return a.port_pos(self.src[1], True), b.port_pos(self.dst[1], False)
        if a:
            start = a.port_pos(self.src[1], True)
            return start, start + QPointF(LOOSE, 0)
        if b:
            end = b.port_pos(self.dst[1], False)
            return end - QPointF(LOOSE, 0), end
        return None

    def backwards(self):
        e = self.ends()
        return bool(e) and not self.loose() and e[1].x() <= e[0].x() + 40 and abs(e[1].y() - e[0].y()) <= 120

    def relayout(self):
        path = QPainterPath()
        e = self.ends()
        if e:
            a, b = e
            path.moveTo(a)
            if self.loose():
                path.lineTo(b)
                self.label_pos = (a + b) / 2
            elif not self.backwards():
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
        loose = self.loose()
        if e and loose:  # (an open ring where it isn't plugged in yet)
            p.setPen(QPen(self.color, 2.5))
            p.setBrush(QColor(20, 20, 20))
            p.drawEllipse(e[1] if loose == "dst" else e[0], 6, 6)
        if e:
            p.setBrush(self.color)
            p.setPen(Qt.PenStyle.NoPen)
            heads = ((e[1], -1), (e[0], 1)) if self.both else ((e[1], -1),)
            for end, sign in [h for h in heads if not loose or (h[1] == -1) != (loose == "dst")]:
                arrow = QPainterPath(end)
                arrow.lineTo(end + QPointF(12 * sign, -6))
                arrow.lineTo(end + QPointF(12 * sign, 6))
                arrow.closeSubpath()
                p.drawPath(arrow)
        if self.label:
            f = QFont()
            f.setPointSize(8)
            p.setFont(f)
            width = p.fontMetrics().horizontalAdvance(self.label) + 14
            cx, top = self.label_pos.x(), self.label_pos.y() - 22
            if e and loose:  # (next to the open ring, out of the box's way)
                ring = e[1] if loose == "dst" else e[0]
                cx = ring.x() + (12 + width / 2) * (1 if loose == "dst" else -1)
                top = ring.y() - 8
            rect = QRectF(cx - width / 2 - 4, top, width + 8, 16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 20, 20, 210))
            p.drawRoundedRect(QRectF(cx - width / 2, top, width, 16), 4, 4)
            p.setPen(TEXT)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.label)

    def shape(self):
        s = QPainterPathStroker()
        s.setWidth(14)
        return s.createStroke(self.path())

    def boundingRect(self):
        if self.loose():
            return super().boundingRect().adjusted(-320, -30, 320, 30)
        return super().boundingRect().adjusted(-130, -30, 130, 30)


class Canvas(QGraphicsView):
    """picked(kind, key): "box", "wire" or "" was clicked (the first picked one).
    connect(src, dst): a wire was dragged from (box, port) output to (box, port) input; a port
    of None means "dropped on the box's body". moved_many([(box, x, y)]): boxes were moved.
    rewired(wire, dst or None, scene point, global point): a wire's input end was taken off
    and dropped somewhere else (None: on empty space). dropped((box, port, output), scene
    point, global point): a new wire was dropped on empty space. menu(kind, key, scene point,
    global point): right click ("box", "wire", "port", "" for empty space); "delete:many" with
    [(kind, key)] for the Delete key; "disconnect" with (box, port) for an input's wires."""
    picked = pyqtSignal(str, object)
    connect = pyqtSignal(object, object)
    moved_many = pyqtSignal(object)
    rewired = pyqtSignal(object, object, QPointF, object)
    dropped = pyqtSignal(object, QPointF, object)
    menu = pyqtSignal(str, object, QPointF, object)
    MIN_ZOOM, MAX_ZOOM = 0.2, 3.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(BG)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # (middle-drag moves around)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.boxes, self.wires = {}, {}
        self.editable = False
        self.dragging = None   # a wire being dragged: (box, port, output, temp item, grabbed wire)
        self.moving = None     # boxes being moved: {box: start pos}, mouse start
        self.band = None       # the selection box: (item, start, kept selection)
        self.panning = None
        self.auto_fit = True
        self.last_tidy = None
        self.mouse = QPointF()
        self.scene_.selectionChanged.connect(self.selection)

    # ------------------------------------------------------------------ building
    def clear(self):
        self.scene_.blockSignals(True)
        self.dragging = self.moving = self.band = None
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
            many = picked if isinstance(picked, list) else [picked]
            self.scene_.blockSignals(True)
            for kind, key in many:
                item = (self.boxes if kind == "box" else self.wires).get(key)
                if item:
                    item.setSelected(True)
            self.scene_.blockSignals(False)
        rect = self.scene_.itemsBoundingRect().adjusted(-2000, -2000, 2000, 2000)
        self.setSceneRect(rect.united(QRectF(-2000, -2000, 4000, 4000)))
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

    # ------------------------------------------------------------------ what's picked
    def picked_now(self):
        for item in self.scene_.selectedItems():
            if isinstance(item, Box):
                return "box", item.key
            if isinstance(item, Wire):
                return "wire", item.key
        return None

    def picked_all(self):
        return [("box" if isinstance(i, Box) else "wire", i.key) for i in self.scene_.selectedItems()
                if isinstance(i, (Box, Wire))]

    def selection(self):
        sel = self.picked_now()
        self.picked.emit(*(sel or ("", None)))

    def pick(self, items, add=False):
        self.scene_.blockSignals(True)
        if not add:
            self.scene_.clearSelection()
        for item in items:
            item.setSelected(True)
        self.scene_.blockSignals(False)
        self.selection()

    # ------------------------------------------------------------------ drawing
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

    def drawForeground(self, p, rect):
        super().drawForeground(p, rect)
        text = getattr(self, "empty_text", "")
        if text and not self.boxes:
            p.save()
            p.resetTransform()
            area = QRectF(self.viewport().rect()).adjusted(60, 60, -60, -60)
            p.setPen(QColor("#9a9a9a"))
            f = p.font()
            f.setPointSizeF(12)
            p.setFont(f)
            p.drawText(area, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), text)
            p.restore()

    # ------------------------------------------------------------------ finding things
    def port_under(self, scene_pos):
        for box in sorted(self.boxes.values(), key=lambda b: -b.zValue()):
            hit = box.port_at(scene_pos)
            if hit:
                return box, hit[0], hit[1]
        return None

    def item_under(self, view_pos):
        item = self.itemAt(view_pos)
        while item is not None and not isinstance(item, (Box, Wire)):
            item = item.parentItem()
        return item

    def box_under(self, view_pos, skip=None):
        for item in self.items(view_pos):
            while item is not None and not isinstance(item, Box):
                item = item.parentItem()
            if isinstance(item, Box) and item is not skip and item.key in self.boxes:
                return item
        return None

    def wires_into(self, box, port):
        return [w for w in self.wires.values() if w.dst == (box.key, port)]

    # ------------------------------------------------------------------ mouse
    def _start_wire(self, box, key, output, grabbed=None):
        color = next((p.color for p in box.ports if p.key == key), TEXT)
        temp = QGraphicsPathItem()
        temp.setPen(QPen(color, 2.5, Qt.PenStyle.DashLine))
        temp.setZValue(5)
        self.scene_.addItem(temp)
        if grabbed:
            grabbed.hide()
        self.dragging = (box, key, output, temp, grabbed)

    def _draw_wire(self, to):
        box, key, output, temp, _ = self.dragging
        a, b = box.port_pos(key, output), to
        if not output:
            a, b = b, a
        dx = max(60.0, abs(b.x() - a.x()) / 2)
        path = QPainterPath(a)
        path.cubicTo(a + QPointF(dx, 0), b - QPointF(dx, 0), b)
        temp.setPath(path)

    def _end_wire(self):
        if not self.dragging:
            return None
        drag = self.dragging
        self.dragging = None
        if drag[3].scene() is self.scene_:
            self.scene_.removeItem(drag[3])
        if drag[4] is not None and drag[4].scene() is self.scene_:
            drag[4].show()
        return drag

    def mousePressEvent(self, event):
        self.setFocus()
        vpos = event.position().toPoint()
        pos = self.mapToScene(vpos)
        self.mouse = pos
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        add = ctrl or bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if event.button() == Qt.MouseButton.MiddleButton:
            self.panning = event.position()
            self.auto_fit = False
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() == Qt.MouseButton.RightButton:
            return  # (the menu opens from contextMenuEvent)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self.port_under(pos) if self.editable else None
        if hit:
            box, key, output = hit
            port = next((p for p in box.ports if p.key == key), None)
            into = self.wires_into(box, key) if not output and port else []
            if into:  # grab the wire off this input and take it somewhere else
                w = into[-1]
                src_box = self.boxes.get(w.src[0])
                if src_box:
                    self._start_wire(src_box, w.src[1], True, grabbed=w)
                    self._draw_wire(pos)
                    return
            self._start_wire(box, key, output)
            self._draw_wire(pos)
            return
        item = self.item_under(vpos)
        if isinstance(item, Box):
            if ctrl:
                item.setSelected(not item.isSelected())
                return
            if not item.isSelected():
                self.pick([item], add=add)
            item.setZValue(3)
            for other in self.boxes.values():
                if other is not item:
                    other.setZValue(2)
            if self.editable:
                moving = {b: b.pos() for b in self.boxes.values() if b.isSelected() and b.movable}
                if moving:
                    self.moving = (moving, pos)
            return
        if isinstance(item, Wire) and self.editable and item.loose() and not ctrl:
            e = item.ends()
            ring = e[1] if item.loose() == "dst" else e[0]
            if (ring - pos).manhattanLength() <= 18:  # (pulling a loose end: plug it into a box)
                end = item.src if item.loose() == "dst" else item.dst
                box = self.boxes.get(end[0])
                if box:
                    self._start_wire(box, end[1], item.loose() == "dst")
                    self._draw_wire(pos)
                    return
        if isinstance(item, Wire):
            if ctrl:
                item.setSelected(not item.isSelected())
            elif not item.isSelected():
                self.pick([item], add=add)
            return
        # empty space: a selection box
        kept = [i for i in self.scene_.selectedItems()] if add else []
        if not add:
            self.pick([])
        rect = QGraphicsRectItem(QRectF(pos, pos))
        rect.setPen(QPen(PICKED, 1, Qt.PenStyle.DashLine))
        rect.setBrush(QBrush(QColor(90, 160, 255, 40)))
        rect.setZValue(10)
        self.scene_.addItem(rect)
        self.band = (rect, pos, kept)

    def mouseMoveEvent(self, event):
        pos = self.mapToScene(event.position().toPoint())
        self.mouse = pos
        if self.panning is not None:
            d = event.position() - self.panning
            self.panning = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - d.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - d.y()))
            return
        if self.dragging:
            self._draw_wire(pos)
            return
        if self.moving:
            start_pos, start = self.moving
            d = pos - start
            for box, p in start_pos.items():
                box.setPos(p + d)
            return
        if self.band:
            rect, start, kept = self.band
            r = QRectF(start, pos).normalized()
            rect.setRect(r)
            self.scene_.blockSignals(True)
            for item in list(self.boxes.values()) + list(self.wires.values()):
                hit = r.intersects(item.sceneBoundingRect()) if isinstance(item, Box) else False
                item.setSelected(hit or item in kept)
            self.scene_.blockSignals(False)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        pos = self.mapToScene(event.position().toPoint())
        if self.panning is not None and event.button() == Qt.MouseButton.MiddleButton:
            self.panning = None
            self.viewport().unsetCursor()
            return
        if self.dragging:
            box, key, output, _, grabbed = self._end_wire()
            gpos = event.globalPosition().toPoint()
            hit = self.port_under(pos)
            if grabbed is not None:
                if hit and hit[2] is False and (hit[0].key, hit[1]) == grabbed.dst:
                    return  # (put back where it was)
                if hit and not hit[2]:
                    self.rewired.emit(grabbed.key, (hit[0].key, hit[1]), pos, gpos)
                else:
                    target = self.box_under(event.position().toPoint(), skip=box)
                    self.rewired.emit(grabbed.key, (target.key, None) if target else None, pos, gpos)
                return
            if hit and hit[0] is box and hit[1] == key:  # (a click on a dot, no drag)
                self.menu.emit("port", (box.key, key), pos, gpos)
                return
            if hit and hit[0] is not box and hit[2] != output:
                src = (box.key, key) if output else (hit[0].key, hit[1])
                dst = (hit[0].key, hit[1]) if output else (box.key, key)
                self.connect.emit(src, dst)
                return
            target = self.box_under(event.position().toPoint(), skip=box)
            if target is not None:  # dropped on a box's body: the input (or output) that fits
                src = (box.key, key) if output else (target.key, None)
                dst = (target.key, None) if output else (box.key, key)
                self.connect.emit(src, dst)
            elif not hit:
                self.dropped.emit((box.key, key, output), pos, gpos)
            return
        if self.moving:
            start_pos, start = self.moving
            self.moving = None
            done = [(b.key, b.pos().x(), b.pos().y()) for b, p in start_pos.items() if b.pos() != p]
            if done:
                self.last_tidy = None
                self.emit_moves(done)
            return
        if self.band:
            rect, _, _ = self.band
            self.band = None
            self.scene_.removeItem(rect)
            self.selection()
            return
        super().mouseReleaseEvent(event)

    def emit_moves(self, moves):
        self.moved_many.emit(moves)

    def wheelEvent(self, event):
        self.auto_fit = False
        steps = event.angleDelta().y() / 120.0
        if not steps:
            return
        factor = 1.12 ** steps
        now = self.transform().m11()
        factor = max(self.MIN_ZOOM / now, min(self.MAX_ZOOM / now, factor))
        before = self.mapToScene(event.position().toPoint())
        self.scale(factor, factor)
        after = self.mapToScene(event.position().toPoint())
        d = after - before
        self.translate(d.x(), d.y())

    def contextMenuEvent(self, event):
        if self.dragging:
            return
        pos = self.mapToScene(event.pos())
        hit = self.port_under(pos) if self.editable else None
        if hit and not hit[2] and self.wires_into(hit[0], hit[1]):
            self.menu.emit("disconnect", (hit[0].key, hit[1]), pos, event.globalPos())
            return
        item = self.item_under(event.pos())
        if item is not None and not item.isSelected():
            self.pick([item])
        kind = "box" if isinstance(item, Box) else "wire" if isinstance(item, Wire) else ""
        self.menu.emit(kind, item.key if item else None, pos, event.globalPos())

    # ------------------------------------------------------------------ keys
    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if key == Qt.Key.Key_Escape and self.dragging:
            self._end_wire()
            return
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.editable:
            picked = self.picked_all()
            if picked:
                self.menu.emit("delete:many", picked, QPointF(), None)
            return
        if ctrl and key == Qt.Key.Key_A:
            self.pick(list(self.boxes.values()))
            return
        if shift and key == Qt.Key.Key_A and self.editable:
            self.menu.emit("", None, self.mouse, QCursor.pos())
            return
        if ctrl and key == Qt.Key.Key_L and self.editable:
            self.tidy()
            return
        if ctrl and key == Qt.Key.Key_Z and self.last_tidy:
            self.undo_tidy()
            return
        if ctrl and key == Qt.Key.Key_0:
            center = self.mapToScene(self.viewport().rect().center())
            self.resetTransform()
            self.centerOn(center)
            self.auto_fit = False
            return
        if key == Qt.Key.Key_Home:
            self.auto_fit = True
            self.fit()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ tidy
    def tidy(self):
        """Columns by how far along the wires a box is; the picked boxes only, if more than one."""
        picked = [b for b in self.boxes.values() if b.isSelected() and b.movable]
        boxes = picked if len(picked) > 1 else [b for b in self.boxes.values() if b.movable]
        if not boxes:
            return
        keys = {b.key for b in boxes}
        edges = [(w.src[0], w.dst[0]) for w in self.wires.values()
                 if w.src[0] in keys and w.dst[0] in keys and w.src[0] != w.dst[0]]
        depth = {k: 0 for k in keys}
        for _ in range(len(keys)):
            changed = False
            for a, b in edges:
                if depth[b] < depth[a] + 1 and depth[a] + 1 < len(keys):
                    depth[b] = depth[a] + 1
                    changed = True
            if not changed:
                break
        left = min(b.pos().x() for b in boxes)
        top = min(b.pos().y() for b in boxes)
        cols = {}
        for b in sorted(boxes, key=lambda b: (b.pos().y(), b.pos().x())):
            cols.setdefault(depth[b.key], []).append(b)
        width = max(b.width for b in boxes) + 120
        self.last_tidy = {b.key: (b.pos().x(), b.pos().y()) for b in boxes}
        moves = []
        for c, col in cols.items():
            y = top
            for b in col:
                moves.append((b.key, left + c * width, y))
                b.setPos(left + c * width, y)
                y += b.height() + 40
        self.emit_moves(moves)

    def undo_tidy(self):
        back, self.last_tidy = self.last_tidy, None
        moves = [(k, x, y) for k, (x, y) in back.items() if k in self.boxes]
        for k, x, y in moves:
            self.boxes[k].setPos(x, y)
        self.emit_moves(moves)
