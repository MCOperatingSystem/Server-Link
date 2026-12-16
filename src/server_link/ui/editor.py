# SPDX-License-Identifier: GPL-3.0-or-later
"""The network's node editor (in the spirit of Audio Nodes): every machine is a node,
every wire says that one machine may use something of another, one way.

  - On the right of a machine: what it can share (outputs).
  - On the left: what it can use from others (inputs).
  - A wire goes from the sharing machine's output to the using machine's input, through
    any rule nodes on it (Time window, Size limit, Expires, Always ask first, Look only).
  - Solid: approved. Dashed yellow: waiting for the machine's person. Red: refused or not
    shared there. Grey: the machine can't be reached, or a rule closes the wire right now.

Only the network's admin can change anything; everyone else sees the same picture."""

import math

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QGraphicsItem, QGraphicsPathItem, QGraphicsScene, QGraphicsView, QMenu

from .. import protocol
from ..node import admin, state

BG = QColor(30, 30, 30)
GRID = QColor(42, 42, 42)
NODE = QColor(48, 48, 52)
NODE_EDGE = QColor(80, 80, 88)
TEXT = QColor(225, 225, 225)
MUTED = QColor(150, 150, 150)
W, HEAD, ROW = 230, 44, 26
RULE_W, RULE_H = 150, 46
STATE_COLORS = {"waiting": QColor(240, 200, 40), "refused": QColor(220, 60, 60), "blocked": QColor(220, 60, 60),
                "offline": QColor(110, 110, 110), "closed": QColor(110, 110, 110)}


def shown_services(kind):
    return [k for k, v in protocol.SERVICES.items()
            if not v.get("later") and (not v.get("servers_only") or kind == "server")]


class MachineNode(QGraphicsItem):
    def __init__(self, editor, device, member):
        super().__init__()
        self.editor, self.device, self.member = editor, device, member
        self.services = shown_services(member.get("kind"))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, editor.admin)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setPos(member.get("x", 0), member.get("y", 0))
        self.setZValue(2)

    def height(self):
        return HEAD + ROW * len(self.services) + 30

    def boundingRect(self):
        return QRectF(-8, -4, W + 16, self.height() + 8)

    def port(self, service, output):
        i = self.services.index(service) if service in self.services else 0
        return self.mapToScene(QPointF(W if output else 0, HEAD + ROW * i + ROW / 2))

    def port_at(self, scene_pos):
        p = self.mapFromScene(scene_pos)
        for i, svc in enumerate(self.services):
            y = HEAD + ROW * i + ROW / 2
            for output, x in ((False, 0), (True, W)):
                if math.hypot(p.x() - x, p.y() - y) < 11:
                    return svc, output
        return None

    def paint(self, p, option, widget=None):
        info = self.editor.info.get(self.device) or {}
        online = info.get("online")
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0, 0, W, self.height())
        p.setPen(QPen(QColor(90, 160, 255) if self.isSelected() else NODE_EDGE, 2 if self.isSelected() else 1))
        p.setBrush(NODE)
        p.drawRoundedRect(r, 8, 8)
        # header
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(62, 62, 68))
        p.drawRoundedRect(QRectF(0, 0, W, HEAD), 8, 8)
        p.setBrush(QColor(60, 200, 90) if online else QColor(110, 110, 110))
        p.drawEllipse(QPointF(W - 16, 16), 5, 5)
        f = QFont()
        f.setBold(True)
        f.setPointSize(11)
        p.setFont(f)
        p.setPen(TEXT)
        name = self.member.get("name", "?")
        if self.device == self.editor.me:
            name += "  (this one)"
        p.drawText(QRectF(10, 4, W - 34, 22), Qt.AlignmentFlag.AlignVCenter, name)
        f.setBold(False)
        f.setPointSize(8)
        p.setFont(f)
        p.setPen(MUTED)
        tags = [protocol.KINDS.get(self.member.get("kind"), "?")]
        if self.device == self.editor.plan.get("admin"):
            tags.append("admin")
        tags.append("online" if online else "can't be reached")
        p.drawText(QRectF(10, 24, W - 20, 16), Qt.AlignmentFlag.AlignVCenter, " · ".join(tags))
        # rows
        has = info.get("has") or {}
        for i, svc in enumerate(self.services):
            y = HEAD + ROW * i
            spec = protocol.SERVICES[svc]
            color = QColor(spec["color"])
            dim = svc in ("ai", "minecraft") and online and not has.get(svc)
            p.setPen(MUTED if dim else TEXT)
            f.setPointSize(9)
            p.setFont(f)
            p.drawText(QRectF(16, y, W - 32, ROW), Qt.AlignmentFlag.AlignVCenter, "uses")
            p.drawText(QRectF(16, y, W - 32, ROW), Qt.AlignmentFlag.AlignCenter, spec["label"])
            p.drawText(QRectF(16, y, W - 32, ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       "shares")
            for x in (0, W):
                p.setPen(QPen(color.darker(150), 1.5))
                p.setBrush(color if not dim else color.darker(200))
                p.drawEllipse(QPointF(x, y + ROW / 2), 6, 6)
        # limits line
        s = info.get("settings") or {}
        p.setPen(MUTED)
        f.setPointSize(8)
        p.setFont(f)
        bits = []
        if s:
            bits.append("accepts by itself" if s.get("auto_accept") else "asks first")
            bits.append(f"takes up to {s.get('inbox_limit_gb', 0):g} GB")
            off = [protocol.SERVICES[k]["label"] for k, v in (s.get("allow") or {}).items()
                   if not v and k in self.services]
            if off:
                bits.append("never shares " + ", ".join(off))
        if self.member.get("kind") == "server":
            bits.insert(0, "run by the admin")
        p.drawText(QRectF(10, self.height() - 26, W - 20, 22), Qt.AlignmentFlag.AlignVCenter,
                   " · ".join(bits) or " ")

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.editor.relayout_wires()
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.editor.admin and (self.pos().x(), self.pos().y()) != (self.member.get("x"), self.member.get("y")):
            self.member["x"], self.member["y"] = int(self.pos().x()), int(self.pos().y())
            self.editor.change(admin.move, self.device, self.pos().x(), self.pos().y())


class RuleNode(QGraphicsItem):
    def __init__(self, editor, link_id, rule):
        super().__init__()
        self.editor, self.link_id, self.rule = editor, link_id, rule
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, editor.admin)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges)
        self.setZValue(3)

    def boundingRect(self):
        return QRectF(-2, -2, RULE_W + 4, RULE_H + 4)

    def center_left(self):
        return self.mapToScene(QPointF(0, RULE_H / 2))

    def center_right(self):
        return self.mapToScene(QPointF(RULE_W, RULE_H / 2))

    def paint(self, p, option, widget=None):
        spec = protocol.RULES[self.rule["type"]]
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(90, 160, 255) if self.isSelected() else QColor(spec["color"]), 1.5))
        p.setBrush(QColor(58, 52, 36))
        p.drawRoundedRect(QRectF(0, 0, RULE_W, RULE_H), 6, 6)
        f = QFont()
        f.setBold(True)
        f.setPointSize(9)
        p.setFont(f)
        p.setPen(TEXT)
        p.drawText(QRectF(8, 2, RULE_W - 16, 22), Qt.AlignmentFlag.AlignVCenter, spec["label"])
        f.setBold(False)
        f.setPointSize(8)
        p.setFont(f)
        p.setPen(MUTED)
        p.drawText(QRectF(8, 22, RULE_W - 16, 20), Qt.AlignmentFlag.AlignVCenter, rule_summary(self.rule))
        for x in (0, RULE_W):
            p.setBrush(QColor(spec["color"]))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, RULE_H / 2), 4, 4)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.editor.relayout_wires()
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.editor.admin and (self.pos().x(), self.pos().y()) != (self.rule.get("x"), self.rule.get("y")):
            self.rule["x"], self.rule["y"] = int(self.pos().x()), int(self.pos().y())
            self.editor.change(admin.set_rule, self.rule["id"], None, self.pos().x(), self.pos().y())


rule_summary = admin.rule_summary


class Wire(QGraphicsPathItem):
    def __init__(self, editor, link_id, link):
        super().__init__()
        self.editor, self.link_id, self.link = editor, link_id, link
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setZValue(1)
        self.label_pos = QPointF()
        self.lane = 0

    def points(self):
        e = self.editor
        src, dst = e.nodes.get(self.link["to"]), e.nodes.get(self.link["from"])  # sharer -> user
        if not src or not dst:
            return []
        pts = [src.port(self.link["service"], True)]
        for r in self.link.get("rules") or []:
            node = e.rules.get(r["id"])
            if node:
                pts += [node.center_left(), node.center_right()]
        pts.append(dst.port(self.link["service"], False))
        return pts

    def relayout(self):
        pts = self.points()
        path = QPainterPath()
        if pts:
            path.moveTo(pts[0])
            for a, b in zip(pts[::2], pts[1::2]):
                path.moveTo(a)
                if b.x() > a.x() + 40 or abs(b.y() - a.y()) > 120:
                    dx = max(60.0, (b.x() - a.x()) / 2)
                    path.cubicTo(a + QPointF(dx, 0), b - QPointF(dx, 0), b)
                else:  # (going back left: loop under the machines instead of through them)
                    drop = 150.0 + 45 * self.lane + abs(b.y() - a.y()) / 2
                    path.cubicTo(a + QPointF(160, drop), b + QPointF(-160, drop), b)
            a, b = pts[-2], pts[-1]
            self.label_pos = (a + b) / 2 if b.x() - a.x() < 400 else b - QPointF(120, 0)
            if not (b.x() > a.x() + 40 or abs(b.y() - a.y()) > 120):
                self.label_pos += QPointF(0, 0.75 * (150.0 + 45 * self.lane + abs(b.y() - a.y()) / 2) + 12)
        self.setPath(path)

    def status(self):
        e = self.editor
        if not (e.info.get(self.link["to"]) or {}).get("online"):
            return "offline"
        st = ((e.info.get(self.link["to"]) or {}).get("approvals") or {}).get(self.link_id)
        if st == "approved" and not state.rules_ok(self.link)[0]:
            return "closed"
        return st or "waiting"

    def paint(self, p, option, widget=None):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        st = self.status()
        color = QColor(protocol.SERVICES[self.link["service"]]["color"])
        if st in STATE_COLORS:
            color = STATE_COLORS[st] if st != "waiting" else color
        pen = QPen(color, 4 if self.isSelected() else 2.5)
        if st != "approved":
            pen.setStyle(Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(self.path())
        # arrow at the user's end, and what the wire allows
        pts = self.points()
        if pts:
            end = pts[-1]
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            arrow = QPainterPath(end)
            arrow.lineTo(end + QPointF(-12, -6))
            arrow.lineTo(end + QPointF(-12, 6))
            arrow.closeSubpath()
            p.drawPath(arrow)
        words = {"approved": "", "waiting": "waiting for a yes", "refused": "refused", "blocked": "not shared there",
                 "offline": "can't be reached", "closed": "closed right now"}[st]
        text = admin.link_label(dict(self.link, rules=[])) + (f" · {words}" if words else "")
        f = QFont()
        f.setPointSize(8)
        p.setFont(f)
        rect = QRectF(self.label_pos.x() - 110, self.label_pos.y() - 22, 220, 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(20, 20, 20, 200))
        p.drawRoundedRect(rect.adjusted(20, 0, -20, 0), 4, 4)
        p.setPen(STATE_COLORS.get(st, TEXT) if st != "approved" else TEXT)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def shape(self):
        from PyQt6.QtGui import QPainterPathStroker
        s = QPainterPathStroker()
        s.setWidth(14)
        return s.createStroke(self.path())

    def boundingRect(self):
        return super().boundingRect().adjusted(-120, -30, 120, 30)


class Editor(QGraphicsView):
    """picked(kind, id): "machine", "wire", "rule" or None was clicked."""
    picked = pyqtSignal(str, str)
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(BG)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.plan, self.info, self.me, self.admin = {}, {}, "", False
        self.nodes, self.rules, self.wires = {}, {}, {}
        self.dragging = None  # (node, service, output, temp path item)
        self.scene_.selectionChanged.connect(self.selection)

    # ------------------------------------------------------------------ content
    def load(self, plan, info, me, is_admin):
        """Shows the plan (keeps the view where it is)."""
        same = plan == self.plan and is_admin == self.admin
        self.info = info
        if same:
            self.viewport().update()
            for item in self.scene_.items():
                item.update()
            return
        selected = self.selected()
        first = not self.plan
        self.plan, self.me, self.admin = plan, me, is_admin
        self.scene_.blockSignals(True)
        self.scene_.clear()
        self.nodes, self.rules, self.wires = {}, {}, {}
        for did, m in plan.get("members", {}).items():
            node = MachineNode(self, did, dict(m))
            self.scene_.addItem(node)
            self.nodes[did] = node
        for lid, link in plan.get("links", {}).items():
            pts_from = self.nodes.get(link["to"])
            pts_to = self.nodes.get(link["from"])
            rules = link.get("rules") or []
            for i, r in enumerate(rules):
                node = RuleNode(self, lid, dict(r))
                if r.get("x") is None and pts_from and pts_to:
                    a, b = pts_from.port(link["service"], True), pts_to.port(link["service"], False)
                    t = (i + 1) / (len(rules) + 1)
                    at = a + (b - a) * t - QPointF(RULE_W / 2, RULE_H / 2)
                    if b.x() < a.x() + 40:  # (going back left: rules sit just right of the sharer)
                        at = a + QPointF(50 + i * (RULE_W + 30), 30)
                    node.setPos(at)
                else:
                    node.setPos(r.get("x") or 0, r.get("y") or 0)
                self.scene_.addItem(node)
                self.rules[r["id"]] = node
            wire = Wire(self, lid, link)
            self.scene_.addItem(wire)
            self.wires[lid] = wire
        self.relayout_wires()
        self.scene_.blockSignals(False)
        if selected:
            item = {"machine": self.nodes, "wire": self.wires, "rule": self.rules}.get(selected[0], {}).get(selected[1])
            if item:
                item.setSelected(True)
        rect = self.scene_.itemsBoundingRect().adjusted(-200, -200, 200, 200)
        self.setSceneRect(rect.united(QRectF(-400, -300, 1200, 800)))
        if first and self.nodes:
            self.fit()

    def fit(self):
        """Shows every machine, never zoomed in past 100%."""
        box = QRectF()
        for item in list(self.nodes.values()) + list(self.rules.values()) + list(self.wires.values()):
            box = box.united(item.sceneBoundingRect())
        box = box.adjusted(-40, -40, 40, 40)
        self.resetTransform()
        view = self.viewport().rect()
        scale = min(1.0, view.width() / max(box.width(), 1), view.height() / max(box.height(), 1))
        self.scale(scale, scale)
        self.centerOn(box.center())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.nodes and getattr(self, "auto_fit", True):
            self.fit()

    def relayout_wires(self):
        """Wires going back left loop under the machines, each in its own lane so labels don't overlap."""
        lane = 0
        for w in self.wires.values():
            pts = w.points()
            w.lane = lane
            if pts and pts[-1].x() <= pts[-2].x() + 40:
                lane += 1
            w.relayout()

    def selected(self):
        for item in self.scene_.selectedItems():
            if isinstance(item, MachineNode):
                return "machine", item.device
            if isinstance(item, Wire):
                return "wire", item.link_id
            if isinstance(item, RuleNode):
                return "rule", item.rule["id"]
        return None

    def selection(self):
        sel = self.selected()
        self.picked.emit(*(sel or ("", "")))

    def change(self, fn, *args):
        try:
            fn(*args)
        except admin.AdminError as e:
            self.failed.emit(str(e))

    # ------------------------------------------------------------------ drawing wires (admin)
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

    def node_port_at(self, scene_pos):
        for node in self.nodes.values():
            hit = node.port_at(scene_pos)
            if hit:
                return node, hit[0], hit[1]
        return None

    def mousePressEvent(self, event):
        pos = self.mapToScene(event.position().toPoint())
        hit = self.node_port_at(pos) if self.admin and event.button() == Qt.MouseButton.LeftButton else None
        if hit:
            node, svc, output = hit
            temp = QGraphicsPathItem()
            temp.setPen(QPen(QColor(protocol.SERVICES[svc]["color"]), 2.5, Qt.PenStyle.DashLine))
            temp.setZValue(5)
            self.scene_.addItem(temp)
            self.dragging = (node, svc, output, temp)
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self.auto_fit = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.dragging:
            node, svc, output, temp = self.dragging
            a = node.port(svc, output)
            b = self.mapToScene(event.position().toPoint())
            if not output:
                a, b = b, a
            path = QPainterPath(a)
            dx = max(60.0, (b.x() - a.x()) / 2)
            path.cubicTo(a + QPointF(dx, 0), b - QPointF(dx, 0), b)
            temp.setPath(path)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.dragging:
            node, svc, output, temp = self.dragging
            self.dragging = None
            self.scene_.removeItem(temp)
            hit = self.node_port_at(self.mapToScene(event.position().toPoint()))
            if hit and hit[0] is not node and hit[2] != output:
                other, svc2, _ = hit
                if svc2 != svc:
                    self.failed.emit(f"{protocol.SERVICES[svc]['label']} only connects to "
                                     f"{protocol.SERVICES[svc]['label']}.")
                    return
                sharer, user = (node, other) if output else (other, node)
                self.change(admin.add_link, user.device, sharer.device, svc)
            return
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        self.auto_fit = False
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def keyPressEvent(self, event):
        if self.admin and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selected()
            return
        super().keyPressEvent(event)

    def delete_selected(self):
        sel = self.selected()
        if not sel:
            return
        if sel[0] == "wire":
            self.change(admin.remove_link, sel[1])
        elif sel[0] == "rule":
            self.change(admin.remove_rule, sel[1])

    def contextMenuEvent(self, event):
        if not self.admin:
            return
        item = self.itemAt(event.pos())
        if isinstance(item, Wire):
            item.setSelected(True)
            menu = QMenu(self)
            add = menu.addMenu("Add a rule")
            for key, spec in protocol.RULES.items():
                if spec.get("for") and item.link["service"] not in spec["for"]:
                    continue
                pos = self.mapToScene(event.pos()) - QPointF(RULE_W / 2, RULE_H / 2)
                add.addAction(spec["label"], lambda k=key, lid=item.link_id, p=pos:
                              self.change(admin.add_rule, lid, k, None, None, p.x(), p.y()))
            menu.addAction("Delete this wire", lambda lid=item.link_id: self.change(admin.remove_link, lid))
            menu.exec(event.globalPos())
        elif isinstance(item, RuleNode):
            menu = QMenu(self)
            menu.addAction("Delete this rule", lambda rid=item.rule["id"]: self.change(admin.remove_rule, rid))
            menu.exec(event.globalPos())
