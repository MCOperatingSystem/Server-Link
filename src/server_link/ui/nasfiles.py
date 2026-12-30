# SPDX-License-Identifier: GPL-3.0-or-later
"""The files of the NAS, or of another device of one's own (My devices): look, drop files in, download,
delete."""

import os
import threading

from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QMessageBox,
                             QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..node import nasfiles


class _Done(QObject):
    done = pyqtSignal(object, object, object)  # (callback, result, error)


class FilesView(QTreeWidget):
    dropped = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            e.acceptProposedAction()
            self.dropped.emit(paths)


class NasFiles(QWidget):
    def __init__(self, page, source=nasfiles, name="NAS"):
        """SOURCE: nasfiles, or an ownfiles.Device called NAME."""
        super().__init__()
        from .app import label
        self.page = page
        self.source, self.name, self.nas = source, name, source is nasfiles
        self.path = ""
        self.busy = 0
        self.sig = _Done()
        self.sig.done.connect(lambda cb, r, e: cb(r, e))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.where = label("")
        top.addWidget(self.where, 1)
        for text, fn, big in (("⬆ Upload files…", self.pick_upload, True), ("New folder", self.new_folder, False),
                              ("⟳", lambda: self.load(), False)):
            b = QPushButton(text)
            if big:
                b.setObjectName("big")
            b.clicked.connect(fn)
            top.addWidget(b)
        lay.addLayout(top)
        self.view = FilesView()
        self.view.setHeaderLabels(["Name", "Size", "Changed"])
        self.view.setRootIsDecorated(False)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.view.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.view.itemDoubleClicked.connect(self.opened)
        self.view.dropped.connect(self.upload)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        lay.addWidget(self.view, 1)
        bottom = QHBoxLayout()
        self.note = label(self.hint(), "muted")
        bottom.addWidget(self.note, 1)
        for text, fn in (("Download…", self.download), ("Delete", self.delete)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bottom.addWidget(b)
        lay.addLayout(bottom)
        self.loaded = False

    def hint(self):
        if self.nas:
            return "Drop files here to put them in the NAS. Double-click to open; everyone in the network sees them."
        return f"Drop files here to put them on {self.name}. Double-click to open." if self.path else "Open a folder."

    # ------------------------------------------------------------------ background work
    def run(self, work, done, say=None):
        self.busy += 1
        if say:
            self.note.setText(say)

        def go():
            try:
                r, e = work(), None
            except (nasfiles.NasError, OSError) as ex:
                r, e = None, str(ex)

            def cb(r2, e2):
                self.busy -= 1
                done(r2, e2)
            self.sig.done.emit(cb, r, e)
        threading.Thread(target=go, daemon=True).start()

    def say(self, text, bad=False):
        from .app import red
        self.note.setText(red(text) if bad else text)

    # ------------------------------------------------------------------ the list
    def load(self, path=None):
        if path is not None:
            self.path = path
        self.loaded = True
        self.run(lambda: self.source.listing(self.path), self.show)

    def show(self, data, error):
        from .app import html
        crumbs = [self.name] + ([p for p in self.path.split("/") if p])
        self.where.setText("<b style='font-size:12pt'>" + " › ".join(html(c) for c in crumbs) + "</b>")
        self.view.clear()
        if error:
            self.say(error, bad=True)
            return
        if self.path:
            up = QTreeWidgetItem(["⬑ Back", "", ""])
            up.setData(0, Qt.ItemDataRole.UserRole, ("..", True))
            self.view.addTopLevelItem(up)
        for e in data.get("entries", []):
            it = QTreeWidgetItem([e["name"], "" if e["dir"] else nasfiles.nice_size(e["size"]), nasfiles.when(e["time"])])
            it.setIcon(0, QIcon.fromTheme("folder" if e["dir"] else "text-x-generic"))
            it.setData(0, Qt.ItemDataRole.UserRole, (e["name"], e["dir"]))
            self.view.addTopLevelItem(it)
        if not data.get("entries"):
            self.say("Empty. Drop files here (or click Upload files)" + (" and everyone in the network can get them." if self.nas else "."))
        elif not self.busy:
            self.say(self.hint())

    def rel(self, name):
        return f"{self.path}/{name}" if self.path else name

    def picked(self):
        out = []
        for it in self.view.selectedItems():
            name, is_dir = it.data(0, Qt.ItemDataRole.UserRole)
            if name != "..":
                out.append((name, is_dir))
        return out

    def opened(self, item):
        name, is_dir = item.data(0, Qt.ItemDataRole.UserRole)
        if name == "..":
            self.load(self.path.rsplit("/", 1)[0] if "/" in self.path else "")
        elif is_dir:
            self.load(self.rel(name))
        else:
            import tempfile
            dest = os.path.join(tempfile.mkdtemp(prefix="server-link-nas-"), name)
            self.run(lambda: self.source.download(self.rel(name), dest),
                     lambda r, e: self.say(e, True) if e else (QDesktopServices.openUrl(QUrl.fromLocalFile(r)), self.say(
                         f"Opened {name}. Changes to it stay on this computer: upload it again to keep them."))
                     , f"Getting {name}…")

    # ------------------------------------------------------------------ actions
    def pick_upload(self):
        files, _ = QFileDialog.getOpenFileNames(self, f"Put files on {self.name}")
        if files:
            self.upload(files)

    def upload(self, paths):
        if not self.nas and not self.path:
            return self.say("Open a folder first, then drop the files there.", True)
        todo = []
        for p in paths:
            if os.path.isdir(p):
                base = os.path.dirname(p.rstrip("/"))
                for root, _, names in os.walk(p):
                    for n in names:
                        full = os.path.join(root, n)
                        todo.append((full, self.rel(os.path.relpath(full, base).replace(os.sep, "/"))))
            elif os.path.isfile(p):
                todo.append((p, self.rel(os.path.basename(p))))

        def work():
            for src, rel in todo:
                self.source.upload(src, rel)
            return len(todo)
        self.run(work, lambda n, e: (self.say(e, True) if e else self.say(f"Put {n} file{'s' if n != 1 else ''} {'in the' if self.nas else 'on'} {self.name}."),
                                     self.load()), f"Putting {len(todo)} file{'s' if len(todo) != 1 else ''} {'in the' if self.nas else 'on'} {self.name}…")

    def download(self):
        items = [(n, d) for n, d in self.picked() if not d]
        if not items:
            self.say("Pick one or more files first (folders: open them).", True)
            return
        folder = QFileDialog.getExistingDirectory(self, "Save to", os.path.expanduser("~/Downloads"))
        if not folder:
            return

        def work():
            for n, _ in items:
                self.source.download(self.rel(n), os.path.join(folder, n))
            return folder
        self.run(work, lambda r, e: self.say(e, True) if e else self.say(f"Saved in {r}."), "Downloading…")

    def delete(self):
        items = self.picked()
        if not items:
            return
        names = ", ".join(n for n, _ in items[:3]) + ("…" if len(items) > 3 else "")
        if QMessageBox.question(self, "Server Link", f"Delete {names} from the NAS, for everyone? (The NAS computers "
                                "keep deleted files in .server-link-deleted for 30 days.)" if self.nas else
                                f"Delete {names} on {self.name}?") != QMessageBox.StandardButton.Yes:
            return

        def work():
            for n, _ in items:
                self.source.delete(self.rel(n))
        self.run(work, lambda r, e: (self.say(e, True) if e else self.say("Deleted."), self.load()), "Deleting…")

    def new_folder(self):
        name, ok = QInputDialog.getText(self, "Server Link", "The new folder's name:")
        if ok and name.strip():
            self.run(lambda: self.source.mkdir(self.rel(name.strip())),
                     lambda r, e: (self.say(e, True) if e else None, self.load()))
