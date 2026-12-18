import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from bili_audio import cli, song_folders
from bili_audio.archive import ArchiveCancelled, scan_folder
from bili_audio.song_folders import organize_songs, plan_songs


class SongFolderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "合辑 [BV123]" / "单曲"
        self.root.mkdir(parents=True)
        self.names = ["001 歌曲.1.flac", "001 歌曲.1.flac.json", "001 歌曲.1.flac.spectrum.png",
                      "002 歌曲.12.M4A", "002 歌曲.12.m4a.json", "002 歌曲.12.M4A.spectrum.png",
                      "002 歌曲.12.lrc"]
        self.others = ["封面.jpg", "summary.json", "001 歌曲.11.lrc", "孤立.flac.json", "003.srt", "其他.txt"]
        for name in self.names + self.others:
            (self.root / name).write_bytes(name.encode())

    def plan(self):
        return plan_songs(self.root, scan_folder(self.root))

    def check_unchanged(self):
        for name in self.names + self.others:
            self.assertEqual((self.root / name).read_bytes(), name.encode())

    def test_groups_and_idempotent_move(self):
        songs = self.plan()
        self.assertEqual([len(song.pending) for song in songs], [3, 4])
        self.assertEqual([song.has_lyrics for song in songs], [False, True])
        self.assertEqual(organize_songs(self.root, songs), 7)
        for index, name in enumerate(self.names):
            path = self.root / ("001 歌曲.1" if index < 3 else "002 歌曲.12") / name
            self.assertEqual(path.read_bytes(), name.encode())
            self.assertFalse((self.root / name).exists())
        for name in self.others:
            self.assertTrue((self.root / name).is_file())
        self.assertEqual(organize_songs(self.root, self.plan()), 0)
        child = self.root / "001 歌曲.1"
        self.assertFalse(plan_songs(child, scan_folder(child))[0].pending)

    def test_multitrack_lyrics_and_exact_matching(self):
        for suffix in (".subtitle.01.ai-zh.lrc", ".subtitle.02.en.LRC", ".subtitle.01.ai-zh.srt"):
            (self.root / f"001 歌曲.1{suffix}").touch()
        song = self.plan()[0]
        self.assertEqual(len(song.pending), 5)
        organize_songs(self.root, [song])
        self.assertTrue((self.root / "001 歌曲.1.subtitle.01.ai-zh.srt").exists())
        self.assertTrue((self.root / "002 歌曲.12.lrc").exists())
        self.assertEqual(len(list((self.root / "001 歌曲.1").glob("*.lrc"))), 2)

    def test_partially_organized_song_picks_up_missing_sidecars(self):
        first = self.root / self.names[0]
        folder = self.root / first.stem
        folder.mkdir()
        first.rename(folder / first.name)
        song = self.plan()[0]
        self.assertEqual(len(song.pending), 2)
        self.assertEqual(organize_songs(self.root, [song]), 2)
        self.assertEqual({path.name for path in folder.iterdir()}, set(self.names[:3]))
        self.assertFalse(self.plan()[0].pending)

    def test_collision_or_changed_file_stops_before_first_move(self):
        songs = self.plan()
        folder = self.root / "002 歌曲.12"
        folder.mkdir()
        target = folder / self.names[-1]
        target.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            organize_songs(self.root, songs)
        self.check_unchanged()
        self.assertEqual(target.read_bytes(), b"keep")
        self.assertFalse((self.root / "001 歌曲.1").exists())
        (self.root / self.names[-1]).write_bytes(b"new")
        with self.assertRaises(ValueError):
            organize_songs(self.root, songs)
        self.assertFalse((self.root / "001 歌曲.1").exists())

    def test_cancel_and_io_failure_restore_original_layout(self):
        songs = self.plan()
        progress = []
        with self.assertRaises(ArchiveCancelled):
            organize_songs(self.root, songs, progress=lambda done, total, name: progress.append(done),
                           cancelled=lambda: len(progress) == 5)
        self.check_unchanged()
        self.assertFalse(any(p.is_dir() for p in self.root.iterdir()))
        move = song_folders._move

        def fail_once(source, target):
            if source == self.root / self.names[-1]:
                raise OSError("locked")
            move(source, target)

        with patch.object(song_folders, "_move", side_effect=fail_once), self.assertRaisesRegex(OSError, "locked"):
            organize_songs(self.root, songs)
        self.check_unchanged()
        self.assertFalse(any(p.is_dir() for p in self.root.iterdir()))

    def test_cli_only_changes_paths_with_apply(self):
        with redirect_stdout(io.StringIO()) as output, patch.object(cli.auth, "current_session", side_effect=AssertionError):
            args = ["organize", str(self.root)]
            self.assertEqual(cli.main(args), 0)
            self.assertIn("待整理 2 首，7 个文件", output.getvalue())
            self.check_unchanged()
            self.assertEqual(cli.main(args + ["--apply"]), 0)
            self.assertTrue((self.root / "002 歌曲.12" / "002 歌曲.12.lrc").is_file())
            self.assertEqual(cli.main(args + ["--apply"]), 0)
            self.assertIn("移动 0 个文件", output.getvalue())
