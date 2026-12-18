import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from bili_audio import cli
from bili_audio.archive import ArchiveCancelled, PRESETS, available_zip, create_zip, scan_folder


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "合辑 [BV123]"
        self.target = self.base / "合辑 [BV123].zip"
        for name in ("单曲/001 歌曲.FLAC", "单曲/001 歌曲.FLAC.json", "单曲/001 歌曲.FLAC.spectrum.png",
                     "单曲/001 歌曲.lrc", "整轨/001 歌曲.FLAC", "视频/01.mp4", "视频/01.srt",
                     "summary.json", "progress.jsonl", "封面.jpg", "视频/01.subtitle.compare.json",
                     "单曲/old.zip", "session.bin", "config.json", "login_qr.png", "bili_audio_qr.png", "cookies.txt",
                     ".bili_video_tmp/01.mp4", ".bili_audio_tmp/track.m4a", "unfinished.flac.part"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())

    def test_presets_tree_and_contents(self):
        files = scan_folder(self.root)
        self.assertEqual(len(files), 11)
        self.assertEqual({entry.kind for entry in files}, PRESETS["all"])
        selected = [e for e in files if e.kind in PRESETS["media"]]
        progress = []
        create_zip(self.root, selected, self.target, progress=lambda done, total, name: progress.append((done, total)))
        size = sum(e.size for e in selected)
        self.assertEqual(progress[-1], (size, size))
        with ZipFile(self.target) as z:
            self.assertIsNone(z.testzip())
            names = ["单曲/001 歌曲.FLAC", "整轨/001 歌曲.FLAC", "单曲/001 歌曲.lrc", "视频/01.mp4", "视频/01.srt"]
            self.assertCountEqual(z.namelist(), [f"{self.root.name}/{name}" for name in names])
            for name in names:
                info = z.getinfo(f"{self.root.name}/{name}")
                self.assertEqual(z.read(info), name.encode())
                self.assertEqual(info.compress_type, ZIP_DEFLATED if name.endswith((".srt", ".lrc")) else ZIP_STORED)

    def test_no_overwrite_even_if_target_appears_while_packing(self):
        files = scan_folder(self.root)

        def race(done, total, name):
            if done == total:
                self.target.write_bytes(b"existing")

        with self.assertRaises(FileExistsError):
            create_zip(self.root, files, self.target, progress=race)
        self.assertEqual(self.target.read_bytes(), b"existing")
        self.assertEqual(available_zip(self.target).name, "合辑 [BV123] (2).zip")
        self.assertFalse(list(self.base.glob(".bili-zip-*")))
        with self.assertRaises(FileExistsError):
            create_zip(self.root, files, self.target)

    def test_cancel_cleans_up_and_preserves_source(self):
        song = self.root / "歌曲.flac"
        song.write_bytes(b"a" * (3 * 1024 * 1024))
        selected = [e for e in scan_folder(self.root) if e.relative.name == song.name]
        progress = []
        with self.assertRaises(ArchiveCancelled):
            create_zip(self.root, selected, self.target, cancelled=lambda: bool(progress),
                       progress=lambda done, total, name: progress.append(done))
        self.assertLess(progress[0], song.stat().st_size)
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".bili-zip-*")))
        with self.assertRaises(ArchiveCancelled):
            scan_folder(self.root, cancelled=lambda: True)

    def test_stale_preview_or_empty_selection(self):
        files = scan_folder(self.root)
        (self.root / files[-1].relative).write_bytes(b"changed data since preview")
        with self.assertRaisesRegex(ValueError, "刷新预览"):
            create_zip(self.root, files, self.target)
        with self.assertRaises(ValueError):
            create_zip(self.root, [], self.target)
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".bili-zip-*")))

    def test_insufficient_disk_space_before_writing(self):
        with patch("bili_audio.archive.shutil.disk_usage") as usage:
            usage.return_value.free = 0
            with self.assertRaisesRegex(OSError, "空间不足"):
                create_zip(self.root, scan_folder(self.root), self.target)
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.base.glob(".bili-zip-*")))

    def test_cli_preview_and_audio_only_without_login(self):
        with patch.object(cli.auth, "current_session", side_effect=AssertionError), redirect_stdout(io.StringIO()) as output:
            command = ["pack", str(self.root), "--preset", "audio"]
            self.assertEqual(cli.main(command + ["--list"]), 0)
            self.assertIn("已选 2 / 11", output.getvalue())
            self.assertIn("  单曲/\n    001 歌曲.FLAC", output.getvalue())
            self.assertNotIn(".json", output.getvalue())
            self.assertFalse(self.target.exists())
            self.assertEqual(cli.main(command), 0)
            self.assertEqual(cli.main(command + ["-o", str(self.target)]), 1)
            self.assertEqual(cli.main(command), 0)
            self.assertTrue(self.target.with_name("合辑 [BV123] (2).zip").exists())
        with ZipFile(self.target) as z:
            self.assertEqual(len(z.namelist()), 2)
            self.assertTrue(all(name.endswith(".FLAC") for name in z.namelist()))
