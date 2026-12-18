"""下载页共用的分 P 选择框。"""
from PySide6.QtWidgets import QComboBox


def page_selector() -> QComboBox:
    box = QComboBox()
    box.setEditable(True)
    box.setMinimumWidth(105)
    box.setInsertPolicy(QComboBox.NoInsert)
    box.addItems(["all", "单曲", "整轨"])
    box.lineEdit().setPlaceholderText("例如 1,3-5")
    box.setToolTip("可输入分 P 编号或范围，例如 1,3-5。音乐合辑可选单曲或整轨，all 为全部。")
    return box
