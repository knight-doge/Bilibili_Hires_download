"""在移动前按整首歌勾选，展示每首歌整理后的目录。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QHeaderView, QLabel, QPushButton, QStyle,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..config import human_size
from ..song_folders import SongFolder


class SongPreview(QWidget):
    def __init__(self):
        super().__init__()
        self.root = None
        self.rows: list[tuple[QTreeWidgetItem, SongFolder]] = []
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.select_all = QPushButton("全选待整理歌曲")
        self.clear_all = QPushButton("清空选择")
        self.select_all.clicked.connect(lambda: self._select(Qt.Checked))
        self.clear_all.clicked.connect(lambda: self._select(Qt.Unchecked))
        self.pending_only = QCheckBox("只看待整理")
        self.pending_only.toggled.connect(self._update)
        self.open_song = QPushButton("打开歌曲文件夹")
        self.open_song.clicked.connect(self._open_song)
        self.open_spectrum = QPushButton("查看频谱图")
        self.open_spectrum.clicked.connect(self._open_spectrum)
        controls.addWidget(self.select_all)
        controls.addWidget(self.clear_all)
        controls.addWidget(self.pending_only)
        controls.addStretch(1)
        controls.addWidget(self.open_spectrum)
        controls.addWidget(self.open_song)
        layout.addLayout(controls)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["整理后的文件夹和文件", "内容", "大小", "状态"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.itemChanged.connect(self._update)
        self.tree.currentItemChanged.connect(self._update_open)
        layout.addWidget(self.tree, 1)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.organize = QPushButton("原地整理选中歌曲")
        self.organize.setMinimumHeight(36)
        layout.addWidget(self.organize)
        self.show_songs(None, [])

    def show_songs(self, root: Path | None, songs: list[SongFolder], *, select_pending: bool = True):
        self.root = root
        self.rows.clear()
        self.pending_only.setChecked(False)
        icon = self.style().standardIcon(QStyle.SP_DirIcon)
        with QSignalBlocker(self.tree):
            self.tree.clear()
            for song in songs:
                folder = root / song.directory
                size = sum(e.size for e in song.files)
                row = QTreeWidgetItem(self.tree, [
                    str(song.directory) if song.directory.name else root.name,
                    f"{len(song.files)} 个文件", human_size(size), "待整理" if song.pending else "已整理",
                ])
                row.setIcon(0, icon)
                row.setToolTip(0, str(folder))
                if song.pending:
                    row.setCheckState(0, Qt.Checked if select_pending else Qt.Unchecked)
                else:
                    row.setData(0, Qt.UserRole, str(folder))
                spectra = []
                for entry in song.files:
                    kind = "歌词" if entry.relative.suffix.lower() == ".lrc" else entry.kind
                    leaf = QTreeWidgetItem(row, [entry.relative.name, kind, human_size(entry.size)])
                    leaf.setToolTip(0, str(root / entry.relative))
                    if entry.kind == "频谱图":
                        spectra.append(str(root / entry.relative))
                        leaf.setData(1, Qt.UserRole, spectra[-1])
                if len(spectra) == 1:
                    row.setData(1, Qt.UserRole, spectra[0])
                self.rows.append((row, song))
            if self.rows:
                first = self.rows[0][0]
                first.setExpanded(True)
                self.tree.setCurrentItem(first)
        self._update()

    def selected(self):
        return [song for item, song in self.rows if item.checkState(0) == Qt.Checked]

    def _select(self, state):
        with QSignalBlocker(self.tree):
            for item, song in self.rows:
                if song.pending:
                    item.setCheckState(0, state)
        self._update()

    def _update(self):
        pending = lyrics = 0
        for item, song in self.rows:
            pending += bool(song.pending)
            lyrics += song.has_lyrics
            item.setHidden(self.pending_only.isChecked() and not song.pending)
        self.pending_only.setVisible(0 < pending < len(self.rows))
        self.select_all.setVisible(bool(pending))
        self.clear_all.setVisible(bool(pending))
        self.organize.setVisible(bool(pending))
        self.open_song.setVisible(pending < len(self.rows))
        selected = self.selected()
        self.organize.setEnabled(bool(selected))
        self.organize.setText(f"原地整理 {len(selected)} 首歌" if selected else "原地整理选中歌曲")
        count = sum(len(song.pending) for song in selected)
        if pending:
            self.summary.setText(f"共 {len(self.rows)} 首 · {lyrics} 首有歌词 · 已整理 {len(self.rows) - pending} 首"
                                 f" · 已选 {len(selected)} 首，将移动 {count} 个文件")
            self.hint.setText("音频、报告、频谱图和同名歌词一起移动。原文件路径会改变，其他文件保留原位。")
        elif self.rows:
            total = sum(entry.size for _, song in self.rows for entry in song.files)
            self.summary.setText(f"全部 {len(self.rows)} 首歌已整理 · {lyrics} 首有歌词 · {human_size(total)}")
            self.hint.setText("展开歌曲查看文件，或选中歌曲后点击「打开歌曲文件夹」。")
        else:
            self.summary.clear()
            self.hint.setText("没有找到可整理的音频。" if self.root else "选择文件夹后，这里将显示每首歌对应的文件。")
        self._update_open()

    def _current_path(self, column):
        item = self.tree.currentItem()
        if item is None:
            return None
        row = item.parent() or item
        if row.isHidden():
            return None
        return item.data(column, Qt.UserRole) or row.data(column, Qt.UserRole)

    def _update_open(self):
        self.open_song.setEnabled(bool(self._current_path(0)))
        self.open_spectrum.setEnabled(bool(self._current_path(1)))

    def _open_song(self):
        folder = self._current_path(0)
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _open_spectrum(self):
        # 从预览扫描到的文件打开，兼容存有旧绝对路径的报告。
        image = self._current_path(1)
        if image:
            QDesktopServices.openUrl(QUrl.fromLocalFile(image))
