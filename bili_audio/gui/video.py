"""普通投稿与影视剧集下载页。"""
from __future__ import annotations

from os.path import commonpath
from pathlib import Path
from threading import Lock
from time import monotonic

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import auth
from ..config import DEFAULT_DOWNLOAD_DIR, find_ffmpeg, human_size, load_config, save_config
from ..video import download_video_page, inspect_video
from .pages import page_selector


class VideoWorker(QThread):
    log = Signal(str)
    parsed = Signal(object, object, str)
    progress = Signal(int, str, object, object, float)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, parent, *, url=None, pages=None, video=None, jobs=(), out=None):
        super().__init__(parent)
        self.url, self.pages = url, pages
        self.video, self.jobs, self.out = video, jobs, out

    def run(self) -> None:
        try:
            if self.url is None:
                find_ffmpeg()
            session, account = auth.current_session()
            with session:
                if self.url is not None:
                    video, pages = inspect_video(session, self.url, self.pages, self.log.emit)
                    status = "未登录"
                    if account:
                        status = "已登录（大会员）" if account["vip"] else "已登录"
                    self.parsed.emit(video, pages, status)
                    return
                paths = []
                last_report = 0.0
                report_lock = Lock()

                def report(page, label, done, total, rate):
                    nonlocal last_report
                    with report_lock:
                        now = monotonic()
                        if now - last_report >= 0.12 or done >= total:
                            last_report = now
                            self.progress.emit(page, label, done, total, rate)

                for streams, track in self.jobs:
                    try:
                        paths.append(download_video_page(
                            session, self.video, streams, track, self.out,
                            log=self.log.emit, progress=report,
                        ))
                    except Exception as exc:
                        self.log.emit(f"✗ {streams.position_label} 下载失败：{exc}")
                self.completed.emit(paths)
        except Exception as exc:
            self.failed.emit(str(exc))


class VideoPage(QWidget):
    archive_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.worker = None
        self.video = None
        self.choices = []
        self.result_folder = None
        self.refresh_pending = False
        cfg = load_config()
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.url = QLineEdit()
        self.url.setPlaceholderText("输入普通投稿、影视剧集链接或 BV / ep / ss 号")
        self.url.textChanged.connect(self._reset)
        selector = page_selector()
        self.pages = selector.lineEdit()
        self.pages.textChanged.connect(self._reset)
        form.addRow("视频", self.url)
        form.addRow("分 P / 集数", selector)
        self.out = QLineEdit(str(cfg.get("last_video_out") or cfg.get("last_out") or DEFAULT_DOWNLOAD_DIR))
        browse = QPushButton("选择…")
        browse.clicked.connect(self._pick_folder)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.out, 1)
        folder_row.addWidget(browse)
        form.addRow("输出目录", folder_row)
        layout.addLayout(form)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["分 P / 剧集", "画质与编码"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table, 2)

        actions = QHBoxLayout()
        self.parse_button = QPushButton("解析")
        self.parse_button.clicked.connect(self._parse)
        self.start_button = QPushButton("开始下载")
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self._download)
        self.open_button = QPushButton("打开输出文件夹")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_folder)
        self.archive_button = QPushButton("预览与打包")
        self.archive_button.setEnabled(False)
        self.archive_button.clicked.connect(lambda: self.archive_requested.emit(str(self.result_folder)))
        for button in (self.parse_button, self.start_button, self.open_button, self.archive_button):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.status = QLabel()
        layout.addWidget(self.status)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        layout.addWidget(self.progress_bar)
        self.log = QPlainTextEdit(readOnly=True)
        layout.addWidget(self.log, 1)
        self.inputs = (self.url, selector, self.out, browse, self.table, self.parse_button)

    def is_busy(self) -> bool:
        return self.worker is not None

    def _reset(self) -> None:
        self.video = None
        self.choices.clear()
        self.table.setRowCount(0)
        self.start_button.setEnabled(False)

    def _pick_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", self.out.text())
        if path:
            self.out.setText(path)

    def _open_folder(self) -> None:
        if self.result_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.result_folder.resolve())))

    def _start(self, worker: VideoWorker) -> None:
        self.worker = worker
        self.progress_bar.setValue(0)
        self.log.clear()
        self.open_button.setEnabled(False)
        self.archive_button.setEnabled(False)
        for widget in (*self.inputs, self.start_button):
            widget.setEnabled(False)
        worker.log.connect(self.log.appendPlainText)
        worker.parsed.connect(self._show_pages)
        worker.progress.connect(self._progress)
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _parse(self) -> None:
        url = self.url.text().strip()
        if not url:
            self.status.setText("请输入视频链接或编号")
            return
        self._reset()
        self.status.setText("正在解析…")
        self._start(VideoWorker(self, url=url, pages=self.pages.text()))

    def refresh_after_login(self) -> None:
        if not self.url.text().strip():
            return
        if self.is_busy():
            self.refresh_pending = True
            return
        self._parse()

    def _show_pages(self, video, pages, account_status: str) -> None:
        self.video = video
        self.table.setRowCount(len(pages))
        for row, streams in enumerate(pages):
            page = streams.page
            prefix = f"{page.index:02d}" if page.ep_id is not None else f"P{page.index}"
            name = page.title
            if streams.album_part:
                name = f"{streams.album_part.folder} / {streams.album_part.stem()}"
            self.table.setItem(row, 0, QTableWidgetItem(f"{prefix} {name}"))
            if streams.error:
                self.table.setItem(row, 1, QTableWidgetItem(streams.error))
                continue
            combo = QComboBox()
            for track in streams.video_tracks:
                combo.addItem(streams.describe(track), track)
            combo.addItem("跳过此集" if page.ep_id is not None else "跳过此分 P")
            combo.currentIndexChanged.connect(self._update_download_button)
            self.table.setCellWidget(row, 1, combo)
            self.choices.append((streams, combo))
        unit = "集" if video.pages[0].ep_id is not None else "个分 P"
        self.status.setText(f"{video.title} · {account_status} · {len(self.choices)}/{len(pages)} {unit}可下载")

    def _download(self) -> None:
        if self.is_busy() or not self.video:
            return
        path = self.out.text().strip()
        if not path:
            self.status.setText("请选择输出目录")
            return
        jobs = [(streams, combo.currentData()) for streams, combo in self.choices
                if combo.currentData() is not None]
        cfg = load_config()
        cfg["last_video_out"] = path
        save_config(cfg)
        self.status.setText("正在下载…")
        self._start(VideoWorker(self, video=self.video, jobs=jobs, out=Path(path)))

    def _progress(self, page, label, done, total, rate) -> None:
        if total > 0:
            self.progress_bar.setValue(round(1000 * min(done, total) / total))
        self.status.setText(f"P{page} {label} · {human_size(done)} / {human_size(total)} · {human_size(rate)}/s")

    def _completed(self, paths) -> None:
        count = len(self.worker.jobs)
        if paths:
            self.result_folder = Path(commonpath([path.resolve().parent for path in paths]))
            self.open_button.setEnabled(True)
            self.archive_button.setEnabled(True)
        self.progress_bar.setValue(1000 if len(paths) == count else 0)
        self.status.setText(f"已完成 {len(paths)}/{count} 个视频" +
                            ("，失败详情见下方日志" if len(paths) != count else ""))

    def _failed(self, message: str) -> None:
        self.status.setText("操作失败")
        self.log.appendPlainText(message)

    def _update_download_button(self) -> None:
        self.start_button.setEnabled(not self.is_busy() and any(
            combo.currentData() is not None for _, combo in self.choices
        ))

    def _finished(self) -> None:
        self.worker = None
        for widget in self.inputs:
            widget.setEnabled(True)
        if self.refresh_pending:
            self.refresh_pending = False
            self._parse()
            return
        self._update_download_button()
