import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
except ImportError:
    QApplication = None
else:
    from bili_audio.gui import app as gui


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class ArchiveGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["archive-test", "-platform", "offscreen"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "歌单 [BV123]"
        self.song = self.root / "单曲" / "001.flac"
        self.song.parent.mkdir(parents=True)
        self.song.write_bytes(b"song")
        self.song.with_suffix(".flac.json").write_bytes(b"{}")
        self.movie = self.root / "整轨" / "video.mp4"
        self.movie.parent.mkdir()
        self.movie.write_bytes(b"video")
        self.auth = self.enterContext(patch.object(gui.auth, "current_session", return_value=(object(), None)))
        self.enterContext(patch.object(gui, "save_config"))
        self.window = gui.MainWindow(self.song.parent)
        self.page = self.window.archive_page
        self.addCleanup(self.close_window)
        self.wait_for_worker()

    def close_window(self):
        if self.page.is_busy():
            self.page.stop()
            self.wait_for_worker()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def wait_for_worker(self):
        self.assertIsNotNone(self.page.worker)
        self.assertTrue(self.page.worker.wait(5000))
        self.app.processEvents()
        self.assertFalse(self.page.is_busy())

    def test_folder_controls_filter_and_quick_pack(self):
        page = self.page
        self.assertIs(self.window.tabs.currentWidget(), page)
        self.assertEqual(len(page.rows), 2)
        page.parent_dir.click()
        self.wait_for_worker()
        self.assertEqual(page.root, self.root)
        page.modes.setCurrentWidget(page.zip_page)
        folder = page.folders[Path("单曲")]
        self.assertEqual(folder.checkState(0), Qt.PartiallyChecked)
        self.assertEqual(len(page._selected()), 2)
        page.preset_buttons[1].click()
        page.only_selected.click()
        self.assertEqual(folder.text(1), "1 个文件")
        self.assertTrue(page.folders[Path("整轨")].isHidden())
        page.only_selected.click()
        folder.setCheckState(0, Qt.Unchecked)
        self.app.processEvents()
        self.assertFalse(page.pack.isEnabled())
        folder.setCheckState(0, Qt.Checked)
        self.app.processEvents()
        self.assertEqual(len(page._selected()), 2)
        page.preset_buttons[1].click()
        target = self.root.parent / "音乐"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            page.change_target.click()
        for suffix in ("", " (2)", " (3)"):
            page.pack.click()
            self.assertFalse(page.pack.isEnabled())
            self.wait_for_worker()
            self.assertTrue(page.open_dir.isEnabled(), page.status.text())
            self.assertEqual(page.result, target.with_name(f"音乐{suffix}.zip"))
            self.assertEqual(page.target.text(), str(page.result))
            with ZipFile(page.result) as z:
                self.assertEqual(z.namelist(), [f"{self.root.name}/单曲/001.flac"])
                self.assertIsNone(z.testzip())
        self.auth.assert_not_called()
        page.source.clear()
        self.assertFalse(page.pack.isEnabled())
        self.assertFalse(page.open_dir.isEnabled())
        self.assertEqual(page.tree.topLevelItemCount(), 0)

    def test_download_shortcuts(self):
        for tab, path in [(self.window.video_page, self.movie.parent),
                          (self.window.batch_page, self.root)]:
            self.window.tabs.setCurrentWidget(tab)
            if tab is self.window.video_page:
                tab.worker = SimpleNamespace(jobs=[self.movie])
                tab._completed([self.movie])
                tab.worker = None
            else:
                tab._downloaded(str(path), dict(videos=[], stopped=False, videos_complete=1,
                                                videos_requested=1, tracks_saved=1))
            tab.archive_button.click()
            self.wait_for_worker()
            self.assertIs(self.window.tabs.currentWidget(), self.page)
            self.assertEqual(self.page.root, path)
        self.auth.assert_called_once()

        def preview_button(box):
            return next(button for button in box.buttons() if button.text() == "预览与整理")

        with patch.object(QMessageBox, "exec"), patch.object(QMessageBox, "clickedButton", preview_button):
            self.window._done_dialog("下载完成", "1 个文件", str(self.song.parent))
        self.wait_for_worker()
        self.assertEqual(self.page.root, self.song.parent)

    def test_song_preview_moves_whole_selection_and_refreshes(self):
        folder = self.song.parent
        spectrum = self.song.with_suffix(".flac.spectrum.png")
        spectrum.write_bytes(b"spectrum")
        legacy = b'{"audio":{"spectrogram":"D:/missing/001.flac.spectrum.png"}}'
        self.song.with_suffix(".flac.json").write_bytes(legacy)
        self.song.with_suffix(".lrc").write_bytes(b"lyrics")
        other = folder / "002.mp3"
        other.write_bytes(b"mp3")
        page = self.page
        page.refresh.click()
        self.wait_for_worker()
        view = page.songs
        self.assertIs(page.modes.currentWidget(), view)
        self.assertEqual([row.childCount() for row, song in view.rows], [4, 1])
        self.assertIn("1 首有歌词", view.summary.text())
        view.clear_all.click()
        self.assertFalse(view.organize.isEnabled())
        view.rows[0][0].setCheckState(0, Qt.Checked)
        self.assertEqual(len(view.selected()), 1)
        self.assertTrue(view.organize.isEnabled())
        view.organize.click()
        self.wait_for_worker()
        self.assertTrue(other.exists())
        self.assertEqual(len(list((folder / "001").iterdir())), 4)
        self.assertEqual((folder / "001" / "001.lrc").read_bytes(), b"lyrics")
        self.assertEqual((folder / "001" / "001.flac.json").read_bytes(), legacy)
        with patch.object(gui.QDesktopServices, "openUrl") as opened:
            view.open_spectrum.click()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), folder / "001" / spectrum.name)
            view.open_song.click()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), folder / "001")
        self.assertIn("移动 4 个文件", page.status.text())
        self.assertEqual(view.selected(), [])
        self.assertFalse(view.organize.isEnabled())
        self.assertTrue(view.open_song.isEnabled())
        view.pending_only.click()
        self.assertTrue(view.rows[0][0].isHidden())
        view.select_all.click()
        self.assertEqual(len(view.selected()), 1)
        view.organize.click()
        self.wait_for_worker()
        self.assertFalse(view.organize.isEnabled())
        self.assertEqual(view.selected(), [])
        self.assertIn("全部 2 首歌已整理", view.summary.text())
        self.assertTrue((folder / "002" / "002.mp3").is_file())
        self.assertEqual({entry.relative.parts[0] for _, entry in page.rows}, {"001", "002"})
        self.auth.assert_not_called()
