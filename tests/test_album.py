import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bili_audio import api, batch, pipeline, video
from bili_audio.archive import scan_folder
from bili_audio.models import Page, Video
from bili_audio.song_folders import plan_songs


def music_video():
    pages = [Page(1, 10, "壁纸/音频 简介链接下载", 31175)]
    for number in range(1, 145):
        title = {1: "Take Me Hand", 72: "2 soon", 144: "Far Away From Home"}.get(number, "同名歌曲")
        pages.append(Page(number + 1, 10 + number, f"{number}.{title}", 217))
    return Video("BV1vAem6LEcX", 1, "金曲合辑", "作者", "", pages)


PLAY = {"dash": {
    "audio": [{"id": 30280, "bandwidth": 192000, "baseUrl": "https://example.org/aac"}],
    "video": [{"id": 80, "codecs": "avc1.64", "baseUrl": "https://example.org/video"}],
}}


class AlbumTests(unittest.TestCase):
    def test_selection_numbering_and_non_album_guard(self):
        item = music_video()
        parts = pipeline.album_parts(item)
        self.assertEqual(pipeline.parse_pages("mix", item.pages), item.pages[:1])
        self.assertEqual(pipeline.parse_pages("单曲", item.pages), item.pages[1:])
        self.assertEqual(pipeline.parse_pages("2,145", item.pages), [item.pages[1], item.pages[-1]])
        self.assertEqual(parts[73].stem(), "072 2 soon")
        self.assertEqual(parts[145].stem(clean=True), "144FarAwayFromHome")
        self.assertEqual(len({part.stem() for part in parts.values()}), 145)
        for field, value in (("title", "3.错号"), ("ep_id", 21), ("duration", 0)):
            with self.subTest(field=field):
                item = music_video()
                setattr(item.pages[1], field, value)
                self.assertEqual(pipeline.album_parts(item), {})
                with self.assertRaisesRegex(ValueError, "未识别"):
                    pipeline.parse_pages("songs", item.pages)
        item = music_video()
        item.pages[0].duration = 150
        self.assertEqual(pipeline.album_parts(item), {})

    def test_audio_paths_tags_and_original_page_numbers(self):
        item = music_video()

        def save(_urls, path, **_kwargs):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"sample")

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(api, "get_playurl", return_value=PLAY), \
                patch.object(pipeline, "download", side_effect=save), \
                patch.object(pipeline, "remux", side_effect=lambda src, dst, **kw: src.replace(dst)), \
                patch.object(pipeline, "probe", return_value={"codec": "aac"}), \
                patch.object(pipeline.formats, "tag_audio") as tag:
            opts = pipeline.Options(out=Path(temp), fmt="source", pages="1,2,145", verify=False)
            results = pipeline.process_video(None, item, opts, log=lambda _: None)
            root = Path(temp) / "金曲合辑 [BV1vAem6LEcX]"
            paths = [Path(r.path) for r in results]
            self.assertEqual([p.relative_to(root).as_posix() for p in paths],
                             ["整轨/完整合辑.m4a", "单曲/001 Take Me Hand.m4a", "单曲/144 Far Away From Home.m4a"])
            self.assertEqual([(c.kwargs["track"], c.kwargs["total"]) for c in tag.call_args_list],
                             [(1, 1), (1, 144), (144, 144)])
            self.assertEqual(tag.call_args.kwargs["title"], "Far Away From Home")
            report = json.loads(paths[-1].with_suffix(".m4a.json").read_text(encoding="utf-8"))
            self.assertEqual(report["page"]["index"], 145)
            record = batch._download_page(None, Path(temp), item, item.pages[-1], opts, None, "none", lambda _: None)
            self.assertEqual(Path(record["path"]).parts[-2:], ("单曲", "144 Far Away From Home.m4a"))

    def test_per_song_output_with_reports_spectrum_and_lyrics(self):
        item = music_video()

        def save(urls, path, **kwargs):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"media")

        def analyze(path):
            image = path.with_suffix(".m4a.spectrum.png")
            image.write_bytes(b"spectrum")
            return {"spectrogram": str(image)}

        def lyrics(session, bvid, cid, stem, **kwargs):
            stem.with_name(stem.name + ".lrc").write_bytes(b"lyrics")
            return 0

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(api, "get_playurl", return_value=PLAY), \
                patch.object(pipeline, "download", side_effect=save), \
                patch.object(pipeline, "remux", side_effect=lambda src, dst, **kw: src.replace(dst)), \
                patch.object(pipeline, "probe", return_value={"codec": "aac"}), \
                patch.object(pipeline, "analyze", side_effect=analyze), \
                patch.object(pipeline, "format_report", return_value=""), \
                patch.object(batch.subtitles, "export_page", side_effect=lyrics):
            opts = pipeline.Options(out=Path(temp), fmt="source", pages="1,2", tag=False,
                                    clean_filenames=True, song_folders=True)
            mix, song = pipeline.process_video(None, item, opts, log=lambda _: None)
            self.assertEqual(Path(mix.path).parts[-2:], ("整轨", "完整合辑.m4a"))
            self.assertEqual(Path(song.path).parts[-3:], ("单曲", "001TakeMeHand", "001TakeMeHand.m4a"))
            report = Path(song.path).with_suffix(".m4a.json")
            image = json.loads(report.read_text(encoding="utf-8"))["audio"]["spectrogram"]
            self.assertEqual(image, "001TakeMeHand.m4a.spectrum.png")
            self.assertEqual((report.parent / image).read_bytes(), b"spectrum")
            self.assertTrue(Path(song.analysis["spectrogram"]).is_absolute())
            album = Path(mix.path).parent.parent
            self.assertEqual([g.directory.as_posix() for g in plan_songs(album, scan_folder(album))],
                             ["单曲/001TakeMeHand"])
            record = batch._download_page(None, Path(temp), item, item.pages[1], opts, None, "all", lambda _: None)
            root = (Path(temp) / record["path"]).parent.parent
            groups = plan_songs(root, scan_folder(root))
            self.assertEqual(len(groups), 1)
            self.assertFalse(groups[0].pending)
            self.assertTrue(groups[0].has_lyrics)
            self.assertEqual(len(groups[0].files), 4)

    def test_video_folder_uses_original_song_number_under_partial_selection(self):
        item = music_video()
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(api, "get_video", return_value=item), \
                patch.object(api, "get_playurl", return_value=PLAY), \
                patch.object(video, "download", side_effect=lambda urls, path, **kw: path.write_bytes(b"media")), \
                patch.object(video, "mux_video", side_effect=lambda v, a, path: path.write_bytes(b"mp4")):
            _, pages = video.inspect_video(None, item.bvid, "1,145", log=lambda _: None)
            paths = [video.download_video_page(None, item, s, s.video_tracks[0], Path(temp), log=lambda _: None)
                     for s in pages]
            self.assertEqual(paths[0].parent.name, "整轨")
            self.assertEqual(paths[1].parent.name, "单曲")
            self.assertEqual(paths[1].name, "144 Far Away From Home [80-H.264].mp4")
            self.assertEqual(paths[0].parent.parent, paths[1].parent.parent)
