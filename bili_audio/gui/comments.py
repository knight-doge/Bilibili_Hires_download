"""独立的评论下载界面。"""
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from .. import auth, comments


class CommentWorker(QThread):
    log = Signal(str)

    def __init__(self, sources, output, options, parent):
        super().__init__(parent)
        self.sources = sources
        self.output = output
        self.options = options

    def run(self):
        try:
            session, _ = auth.current_session()
            with session:
                failed = comments.download_sources(
                    session, self.sources, self.output, options=self.options,
                    stopped=self.isInterruptionRequested, log=self.log.emit,
                )
            status = "已停止" if self.isInterruptionRequested() else "处理结束"
            self.log.emit(f"{status}，{failed} 项失败。")
        except Exception as error:
            self.log.emit(f"✗ 评论下载失败：{error}")


class CommentsPage(QWidget):
    def __init__(self, default_output: Path):
        super().__init__()
        self.worker = None
        layout = QVBoxLayout(self)
        self.sources = QPlainTextEdit()
        self.sources.setPlaceholderText("每行输入一个 BV 号、视频链接或 B 站合集链接")
        self.sources.setMaximumHeight(130)
        layout.addWidget(self.sources)

        settings = QFormLayout()
        self.output = QLineEdit(str(default_output))
        self.choose = QPushButton("选择…")
        self.choose.clicked.connect(self._pick_dir)
        path_row = QHBoxLayout()
        path_row.addWidget(self.output, 1)
        path_row.addWidget(self.choose)
        settings.addRow("输出目录", path_row)

        self.sort = QComboBox()
        self.sort.addItem("按热度", "hot")
        self.sort.addItem("按时间（最新）", "latest")
        self.up_only = QCheckBox("仅保留 UP 主发帖或回复的楼")
        self.limit = QSpinBox()
        self.limit.setRange(0, 2147483647)
        self.limit.setSpecialValueText("不限")
        self.limit.setToolTip("按每个视频保存的主评论楼数计算，楼中楼不计入")
        settings.addRow("排序", self.sort)
        settings.addRow("楼层筛选", self.up_only)
        limit_row = QHBoxLayout()
        limit_row.addWidget(self.limit)
        limit_row.addWidget(QLabel("楼 / 视频"))
        limit_row.addStretch()
        settings.addRow("下载上限", limit_row)
        layout.addLayout(settings)

        self.start_button = QPushButton("下载评论")
        self.start_button.clicked.connect(self._start)
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop)
        self.open_button = QPushButton("打开输出目录")
        self.open_button.clicked.connect(self._open_dir)
        buttons = QHBoxLayout()
        buttons.addWidget(self.start_button, 1)
        buttons.addWidget(self.stop_button)
        buttons.addWidget(self.open_button)
        layout.addLayout(buttons)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        layout.addWidget(self.log, 1)

    def _pick_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出目录", self.output.text())
        if folder:
            self.output.setText(folder)

    def _open_dir(self):
        folder = self.output.text().strip()
        if folder and Path(folder).is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(folder).resolve())))

    def is_busy(self):
        return self.worker is not None and self.worker.isRunning()

    def stop(self):
        if self.is_busy():
            self.worker.requestInterruption()
            self.stop_button.setEnabled(False)
            self.log.appendPlainText("正在停止，当前请求结束后保存已读取的结果。")

    def _set_busy(self, active):
        for widget in (self.sources, self.output, self.choose, self.sort, self.up_only, self.limit, self.start_button):
            widget.setEnabled(not active)
        self.stop_button.setEnabled(active)

    def _start(self):
        if self.worker is not None:
            return
        sources = [line.strip() for line in self.sources.toPlainText().splitlines() if line.strip()]
        output = self.output.text().strip()
        if not sources or not output:
            self.log.appendPlainText("请输入要下载的稿件和输出目录。")
            return
        options = comments.CommentOptions(self.sort.currentData(), self.up_only.isChecked(), self.limit.value())
        self.worker = CommentWorker(sources, Path(output), options, self)
        self.worker.log.connect(self.log.appendPlainText)
        self.worker.finished.connect(self._finished)
        self._set_busy(True)
        self.worker.start()

    def _finished(self):
        self.worker.deleteLater()
        self.worker = None
        self._set_busy(False)
