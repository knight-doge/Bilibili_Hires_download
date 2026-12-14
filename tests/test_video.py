import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bili_audio import api, download, video
from bili_audio.http import BiliError
from bili_audio.models import Page, Video


BVID = "BV1GJ4m1g7Sk"


def stream(quality, codec, url, bandwidth=1000):
    return {"id": quality, "codecs": codec, "bandwidth": bandwidth, "base_url": url}


class VideoTests(unittest.TestCase):
    def setUp(self):
        self.video = Video(BVID, 1, "标题", "作者", "", [Page(1, 7, "第一集"), Page(2, 8, "第二集")])
        self.avc = stream(80, "avc1.640032", "https://example.org/avc")
        self.hevc = stream(80, "hev1.1.6", "https://example.org/hevc", 2000)
        self.aac = stream(30280, "mp4a.40.2", "https://example.org/aac")
        self.dash = {"video": [self.hevc, self.avc], "audio": [self.aac]}

    def inspect(self, pages, fetch):
        with patch.object(video.api, "get_video", return_value=self.video), \
                patch.object(video.api, "get_playurl", side_effect=fetch):
            return video.inspect_video(object(), BVID, pages, log=lambda _: None)[1]

    def test_selects_compatible_codec_at_same_quality_and_reports_unavailable_page(self):
        pages = self.inspect("all", [{"dash": self.dash}, {"durl": []}])
        self.assertEqual([track.codec_name for track in pages[0].video_tracks], ["H.264", "HEVC"])
        self.assertEqual(pages[0].audio.id, 30280)
        self.assertIn("DASH", pages[1].error)
        with self.assertRaisesRegex(ValueError, "分 P 无效"):
            self.inspect("1,3", [])

    def test_labels_only_available_tracks_and_estimates_combined_size(self):
        self.video.pages[0].duration = 130
        high = dict(self.avc, id=112, width=1920, height=1080, bandwidth=5_000_000)
        dash = {"video": [high], "audio": [dict(self.aac, bandwidth=125_000)]}
        formats = [{"quality": 112, "new_description": "1080P 高码率"},
                   {"quality": 80, "new_description": "1080P 高清"}]
        streams, = self.inspect("1", [{"dash": dash, "support_formats": formats}])
        self.assertEqual(streams.quality_names, {112: "1080P 高码率"})
        self.assertEqual([streams.describe(track) for track in streams.video_tracks],
                         ["1080P 高码率 · H.264 · 1920×1080 · 约 83.3 MB"])

    def test_refresh_keeps_the_selected_representation_and_failed_mux_keeps_tracks(self):
        streams, = self.inspect("1", [{"dash": self.dash}])
        track = streams.video_tracks[0]
        refreshed = {
            "dash": {
                "video": [self.hevc, dict(self.avc, base_url="https://example.org/new-avc")],
                "audio": [dict(self.aac, base_url="https://example.org/new-aac")],
            },
        }

        def download_track(_urls, file, *, refresh, **_kwargs):
            label = "avc" if file.name.endswith(".video.m4s") else "aac"
            self.assertEqual(refresh(), [f"https://example.org/new-{label}"])
            if not file.exists():
                file.write_bytes(label.encode())

        def broken_mux(_video, _audio, dest):
            dest.write_bytes(b"partial")
            raise RuntimeError("mux error")

        def mux(video_file, audio_file, dest):
            dest.write_bytes(video_file.read_bytes() + audio_file.read_bytes())

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(video.api, "get_playurl", return_value=refreshed), \
                patch.object(video, "download", side_effect=download_track), \
                patch.object(video, "mux_video", side_effect=broken_mux) as merge:
            out = Path(temp)
            kwargs = {"log": lambda _: None}
            with self.assertRaisesRegex(RuntimeError, "mux error"):
                video.download_video_page(object(), self.video, streams, track, out, **kwargs)
            self.assertEqual(list(out.rglob("*.mp4")), [])
            self.assertEqual(len(list(out.rglob("*.m4s"))), 2)
            merge.side_effect = mux
            path = video.download_video_page(object(), self.video, streams, track, out, **kwargs)
            self.assertEqual(path.read_bytes(), b"avcaac")
            self.assertEqual(list(out.rglob("*.m4s")), [])


class DownloadRetryTests(unittest.TestCase):
    def test_refreshed_url_that_always_fails_stops_and_keeps_resume_state(self):
        url = "https://example.org/sample"
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(download, "_probe", return_value=(6, True)), \
                patch.object(download.requests, "get", side_effect=PermissionError) as get:
            dest = Path(temp) / "clip.m4s"
            with self.assertRaisesRegex(RuntimeError, "下载未完成"):
                download.download([url], dest, refresh=lambda: [url])
            self.assertEqual(get.call_count, 5)
            self.assertFalse(dest.exists())
            self.assertTrue(dest.with_suffix(".m4s.part.json").exists())


class PgcVideoTests(unittest.TestCase):
    def setUp(self):
        self.season = {"title": "纪录片", "episodes": [
            {"id": 51, "cid": 71, "title": "1", "long_title": "上集", "duration": 1_200_000},
            {"id": 52, "cid": 72, "title": "2", "long_title": "下集", "duration": 1_250_000},
        ]}
        self.play = {"dash": {
            "video": [stream(80, "avc1.640032", "https://example.org/video", 8_000_000)],
            "audio": [stream(30280, "mp4a.40.2", "https://example.org/audio", 128_000)],
        }}

    def test_pgc_resolution_is_only_enabled_for_video_and_ignores_tracking_params(self):
        url = f"https://www.bilibili.com/bangumi/play/ep52?from={BVID}"
        self.assertEqual(api.resolve_url(None, url, allow_pgc=True), "ep52")
        with self.assertRaisesRegex(BiliError, "暂不支持"):
            api.resolve_url(None, "https://www.bilibili.com/bangumi/play/ep52")
        with self.assertRaises(BiliError):
            api.resolve_url(None, "https://example.org/bangumi/play/ep52", allow_pgc=True)

    def test_episode_link_only_prepares_requested_episode_and_refresh_uses_same_episode(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(api, "api_get", side_effect=[
                    {"result": self.season}, {"result": self.play}, {"result": self.play},
                ]) as fetch, \
                patch.object(video, "download") as download_track, \
                patch.object(video, "mux_video", side_effect=lambda _v, _a, dest: dest.write_bytes(b"mp4")):
            def download_stream(_urls, path, *, refresh, **_kwargs):
                if path.name.endswith(".video.m4s"):
                    self.assertEqual(refresh(), ["https://example.org/video"])
                path.write_bytes(b"media")

            download_track.side_effect = download_stream
            item, (streams,) = video.inspect_video(None, "ep52", "all", log=lambda _: None)
            self.assertEqual(item.pgc_ref, "ep52")
            self.assertEqual(streams.page.duration, 1250)
            self.assertEqual(streams.page.ep_id, 52)
            self.assertIn("第2集", item.title)
            self.assertIn("1.27 GB", streams.describe(streams.video_tracks[0]))
            dest = video.download_video_page(None, item, streams, streams.video_tracks[0],
                                             Path(temp), log=lambda _: None)
            self.assertIn("[ep52]", dest.name)
            self.assertEqual(dest.read_bytes(), b"mp4")
            self.assertEqual([call.args[2]["ep_id"] for call in fetch.call_args_list], [52, 52, 52])

    def test_season_selection_and_protected_playback(self):
        for status, explanation in (("is_preview", "试看"), ("is_drm", "DRM")):
            with self.subTest(status=status), patch.object(api, "api_get", side_effect=[
                {"result": self.season}, {"result": dict(self.play, **{status: 1})},
            ]) as fetch:
                _, (streams,) = video.inspect_video(None, "ss42", "2", log=lambda _: None)
                self.assertEqual(fetch.call_args_list[0].args[2], {"season_id": 42})
                self.assertEqual(fetch.call_args_list[1].args[2]["ep_id"], 52)
                self.assertEqual(streams.page.index, 2)
                self.assertEqual(streams.video_tracks, [])
                self.assertIn(explanation, streams.error)
