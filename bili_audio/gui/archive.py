"""本地歌曲的原地整理、目录预览和 ZIP 打包。"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QSignalBlocker, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QProgressBar, QPushButton, QStyle, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..archive import ArchiveCancelled, Entry, PRESETS, available_zip, create_zip, scan_folder
from ..config import human_size
from ..song_folders import organize_songs, plan_songs
from .song_folders import SongPreview


class ArchiveWorker(QThread):
    scanned = Signal(object, object)
    progress = Signal(object, object, str)
    packed = Signal(object)
    failed = Signal(str)

    def __init__(self, root: Path, entries=None, target=None, *, songs=None):
        super().__init__()
        self.root = root
        self.entries = entries
        self.target = target
        self.songs = songs
        self.moved = 0

    def run(self):
        try:
            last = 0.0

            def report(done, total, name):
                nonlocal last
                now = monotonic()
                if now - last >= 0.1 or done == total:
                    self.progress.emit(done, total, name)
                    last = now

            if self.entries is None:
                root = self.root.expanduser().resolve(strict=True)
                if self.songs is not None:
                    self.moved = organize_songs(root, self.songs, progress=report, cancelled=self.isInterruptionRequested)
                files = scan_folder(root, cancelled=None if self.moved else self.isInterruptionRequested)
                self.scanned.emit(root, files)
                return
            path = create_zip(self.root, self.entries, self.target, progress=report,
                              cancelled=self.isInterruptionRequested)
            self.packed.emit(path)
        except ArchiveCancelled:
            self.failed.emit("已取消")
        except Exception as exc:
            self.failed.emit(f"已移动 {self.moved} 个文件，刷新失败：{exc}" if self.moved else str(exc))


class ArchivePage(QWidget):
    def __init__(self, initial: Path):
        super().__init__()
        self.worker = None
        self.root = None
        self.result = None
        self.rows: list[tuple[QTreeWidgetItem, Entry]] = []
        self.folders = {}
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)

        source_row = QHBoxLayout()
        self.source = QLineEdit(str(initial))
        self.source.setAcceptDrops(False)
        self.source.setPlaceholderText("输入或拖入已下载的文件夹")
        self.source.returnPressed.connect(self.preview)
        self.source.textChanged.connect(self._invalidate)
        self.browse = QPushButton("选择文件夹…")
        self.browse.clicked.connect(self._browse)
        self.parent_dir = QPushButton("上一级")
        self.parent_dir.clicked.connect(lambda: self.load_folder(self.root.parent))
        self.refresh = QPushButton("刷新预览")
        self.refresh.clicked.connect(self.preview)
        source_row.addWidget(QLabel("源文件夹"))
        source_row.addWidget(self.source, 1)
        source_row.addWidget(self.browse)
        source_row.addWidget(self.parent_dir)
        source_row.addWidget(self.refresh)
        layout.addLayout(source_row)

        self.modes = QTabWidget()
        self.songs = SongPreview()
        self.songs.organize.clicked.connect(self._organize)
        self.modes.addTab(self.songs, "每首歌一个文件夹")
        self.zip_page = QWidget()
        self.modes.addTab(self.zip_page, "ZIP 打包")
        zip_layout = QVBoxLayout(self.zip_page)
        layout.addWidget(self.modes, 1)

        presets = QHBoxLayout()
        self.preset_buttons = []
        for key, label in (("media", "音视频和字幕歌词"), ("audio", "仅音频"), ("all", "全选"), ("none", "清空")):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, value=key: self._select(value))
            presets.addWidget(button)
            self.preset_buttons.append(button)
        presets.addStretch(1)
        self.only_selected = QCheckBox("只看已选")
        self.only_selected.toggled.connect(self._update_selection)
        presets.addWidget(self.only_selected)
        zip_layout.addLayout(presets)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["文件夹和文件", "类型", "大小"])
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.setColumnWidth(1, 125)
        self.tree.setColumnWidth(2, 115)
        self.selection_timer = QTimer(self, singleShot=True, interval=0)
        self.selection_timer.timeout.connect(self._update_selection)
        self.tree.itemChanged.connect(lambda *_: self.selection_timer.start())
        zip_layout.addWidget(self.tree, 1)
        self.summary = QLabel()
        zip_layout.addWidget(self.summary)

        target_row = QHBoxLayout()
        self.target = QLineEdit(readOnly=True)
        self.target.setAcceptDrops(False)
        self.change_target = QPushButton("更改位置…")
        self.change_target.clicked.connect(self._choose_target)
        target_row.addWidget(QLabel("ZIP 文件"))
        target_row.addWidget(self.target, 1)
        target_row.addWidget(self.change_target)
        zip_layout.addLayout(target_row)

        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        actions = QHBoxLayout()
        self.pack = QPushButton("快捷打包 ZIP")
        self.pack.setMinimumHeight(36)
        self.pack.clicked.connect(self._pack)
        self.cancel = QPushButton("取消")
        self.cancel.clicked.connect(self.stop)
        self.open_dir = QPushButton("打开 ZIP 所在文件夹")
        self.open_dir.clicked.connect(self._open_dir)
        actions.addWidget(self.pack, 1)
        actions.addWidget(self.open_dir)
        zip_layout.addLayout(actions)
        status_row = QHBoxLayout()
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.cancel)
        layout.addLayout(status_row)
        self._invalidate()

    def is_busy(self):
        return self.worker is not None

    def _invalidate(self):
        self.root = self.result = None
        self.selection_timer.stop()
        self.rows.clear()
        self.folders.clear()
        self.tree.clear()
        self.songs.show_songs(None, [])
        self.only_selected.setChecked(False)
        self.summary.clear()
        self.target.clear()
        self.status.setText("选择或拖入单曲文件夹，预览每首歌及其配套文件。")
        self._set_controls()

    def _set_controls(self):
        busy = self.is_busy()
        self.modes.setEnabled(not busy)
        for widget in (self.source, self.browse, self.refresh):
            widget.setEnabled(not busy)
        self.parent_dir.setEnabled(not busy and self.root is not None and bool(self.root.parent.name))
        for widget in (*self.preset_buttons, self.only_selected, self.tree, self.change_target):
            widget.setEnabled(bool(self.rows) and not busy)
        self.cancel.setVisible(busy)
        self.cancel.setEnabled(busy)
        self.progress.setVisible(busy)
        self.open_dir.setEnabled(self.result is not None and not busy)
        self.pack.setText("再次打包 ZIP" if self.result else "快捷打包 ZIP")
        self.pack.setEnabled(not busy and bool(self._selected()))

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self, "选择下载文件夹", self.source.text())
        if path:
            self.load_folder(path)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self.is_busy() and len(urls) == 1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).is_dir():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if not self.is_busy():
            self.load_folder(event.mimeData().urls()[0].toLocalFile())
            event.acceptProposedAction()

    def load_folder(self, path):
        if not self.is_busy():
            self.source.setText(str(path))
            self.preview()

    def preview(self):
        if self.is_busy():
            return
        text = self.source.text().strip().strip('"')
        self._invalidate()
        if text:
            self.status.setText("正在读取目录…")
            self._start(ArchiveWorker(Path(text)))

    def _start(self, worker):
        self.worker = worker
        self.progress.setRange(0, 0)
        self._set_controls()
        worker.scanned.connect(self._show_tree)
        worker.progress.connect(self._progress)
        worker.packed.connect(self._packed)
        worker.failed.connect(self.status.setText)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def stop(self):
        if self.worker:
            self.worker.requestInterruption()
            self.cancel.setEnabled(False)
            self.status.setText("正在取消并将文件放回原处…" if self.worker.songs else "正在取消…")

    def _finished(self):
        self.worker = None
        self._set_controls()

    def _show_tree(self, root, entries):
        if self.rows:
            self._invalidate()
        self.source.setText(str(root))
        self.root = root
        if not entries:
            self.status.setText("文件夹中没有可整理或打包的下载文件。")
            return
        songs = plan_songs(root, entries)
        # 整理部分歌曲后，自动刷新时仍保留用户跳过其他歌曲的选择。
        moved = self.worker.moved if self.worker else 0
        self.songs.show_songs(root, songs, select_pending=not moved)
        self.modes.setCurrentWidget(self.songs if songs else self.zip_page)
        self._set_target(root.with_name(root.name + ".zip"))
        icon = self.style().standardIcon(QStyle.SP_DirIcon)
        with QSignalBlocker(self.tree):
            for entry in entries:
                parent = self.tree
                for folder in reversed(entry.relative.parents):
                    if folder not in self.folders:
                        item = QTreeWidgetItem(parent, [folder.name or root.name])
                        item.setIcon(0, icon)
                        item.setToolTip(0, str(root / folder))
                        item.setFlags(item.flags() | Qt.ItemIsAutoTristate | Qt.ItemIsUserCheckable)
                        self.folders[folder] = item
                    parent = self.folders[folder]
                leaf = QTreeWidgetItem(parent, [entry.relative.name, entry.kind, human_size(entry.size)])
                leaf.setToolTip(0, str(entry.relative))
                self.rows.append((leaf, entry))
            self.tree.expandToDepth(0)
        self._select("media")
        types = Counter(e.kind for e in entries)
        summary = "  ·  ".join(f"{kind} {count}" for kind, count in types.items())
        if moved:
            summary = f"已原地整理 {len(self.worker.songs)} 首歌，移动 {moved} 个文件。  " + summary
        self.status.setText(summary)

    def _select(self, preset):
        kinds = PRESETS.get(preset, set())
        with QSignalBlocker(self.tree):
            for item, entry in self.rows:
                item.setCheckState(0, Qt.Checked if entry.kind in kinds else Qt.Unchecked)
        self._update_selection()

    def _selected(self):
        return [entry for item, entry in self.rows if item.checkState(0) == Qt.Checked]

    def _update_selection(self):
        selected = self._selected()
        total = sum(entry.size for entry in selected)
        self.summary.setText(f"已选 {len(selected)} / {len(self.rows)} 个文件  ·  {human_size(total)}")
        self.pack.setEnabled(bool(selected) and not self.is_busy())
        only = self.only_selected.isChecked()
        counts, totals = Counter(), Counter()
        with QSignalBlocker(self.tree):
            for item, entry in self.rows:
                hidden = only and item.checkState(0) != Qt.Checked
                item.setHidden(hidden)
                if not hidden:
                    for folder in entry.relative.parents:
                        counts[folder] += 1
                        totals[folder] += entry.size
            for folder, item in self.folders.items():
                item.setHidden(not counts[folder])
                item.setText(1, f"{counts[folder]} 个文件")
                item.setText(2, human_size(totals[folder]))

    def _set_target(self, path):
        self.target_base = path
        self.target.setText(str(available_zip(path)))

    def _choose_target(self):
        path, _ = QFileDialog.getSaveFileName(self, "保存 ZIP", self.target.text(), "ZIP 文件 (*.zip)",
                                              options=QFileDialog.DontConfirmOverwrite)
        if path:
            if not path.lower().endswith(".zip"):
                path += ".zip"
            self._set_target(Path(path))

    def _organize(self):
        songs = self.songs.selected()
        if self.is_busy() or not self.root or not songs:
            return
        self.status.setText("正在检查路径和重名文件…")
        self._start(ArchiveWorker(self.root, songs=songs))

    def _pack(self):
        entries = self._selected()
        if self.is_busy() or not self.root or not entries:
            return
        self.result = None
        self._set_target(self.target_base)
        self.status.setText("正在打包…")
        self._start(ArchiveWorker(self.root, entries, Path(self.target.text())))

    def _progress(self, done, total, name):
        self.progress.setRange(0, 1000)
        self.progress.setValue(round(1000 * done / max(total, 1)))
        if self.worker.songs:
            self.status.setText(f"整理文件 {done} / {total}  ·  {name}")
        else:
            self.status.setText(f"{human_size(done)} / {human_size(total)}  ·  {name}")

    def _packed(self, path):
        self.result = path
        self.status.setText(f"已打包 {len(self.worker.entries)} 个文件 · {path}")

    def _open_dir(self):
        if self.result:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.result.parent)))
