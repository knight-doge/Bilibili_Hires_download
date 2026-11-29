import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bili_audio import comments
from bili_audio.models import Video


VIDEO = Video("BV1vzf7BdExA", 12, "歌曲", "作者", "", [])


def row(number, *, count=0):
    return {"rpid": number, "rcount": count, "member": {"uname": "听众"}, "content": {"message": "评论"}}


def roots(*rows, pinned=(), offset=""):
    return {"data": {"replies": list(rows), "top_replies": list(pinned),
                     "cursor": {"is_end": not offset, "pagination_reply": {"next_offset": offset}}}}


class CommentTests(unittest.TestCase):
    def test_reads_all_pages_and_deduplicates_pins(self):
        pin = row(1, count=21)
        responses = [roots(row(2), pinned=[pin], offset="same"),
                     {"data": {"replies": [row(n) for n in range(10, 30)], "page": {"count": 21, "size": 20}}},
                     {"data": {"replies": [row(30)], "page": {"count": 21, "size": 20}}},
                     roots(row(3), offset="same"), roots(pin, row(4))]
        with tempfile.TemporaryDirectory() as temp, patch.object(comments, "sign", side_effect=lambda _, p: p), \
                patch.object(comments, "api_get", side_effect=responses) as get:
            result = comments.export_video(object(), VIDEO, Path(temp), log=lambda _: None)
            payload = json.loads((Path(temp) / result["path"]).read_text(encoding="utf-8"))

        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["top_level_count"], 4)
        self.assertEqual(result["reply_count"], 21)
        self.assertEqual(payload["comments"][0]["text"], "评论")
        self.assertTrue(payload["comments"][0]["pinned"])
        self.assertEqual(len(payload["comments"][0]["replies"]), 21)
        self.assertEqual(json.loads(get.call_args_list[3].args[2]["pagination_str"]), {"offset": "same"})
        self.assertEqual([call.args[2]["pn"] for call in get.call_args_list[1:3]], [1, 2])

    def test_limit_counts_matching_threads_only_and_stops_paging(self):
        from dataclasses import replace

        video = replace(VIDEO, owner_id=50)
        owner = dict(row(2), member={"mid": 50, "uname": "UP"})
        owner_reply = dict(row(21), member={"mid": 50, "uname": "UP"})
        namesake = dict(row(1), member={"mid": 51, "uname": "UP"})
        result_pages = [
            roots(namesake, owner, offset="next"),
            roots(row(3, count=21), row(4), offset="unused"),
            {"data": {"replies": [row(n) for n in range(100, 120)], "page": {"count": 21, "size": 20}}},
            {"data": {"replies": [owner_reply], "page": {"count": 21, "size": 20}}},
        ]
        with tempfile.TemporaryDirectory() as temp, patch.object(comments, "sign", side_effect=lambda _, p: p), \
                patch.object(comments, "api_get", side_effect=result_pages) as get:
            result = comments.export_video(object(), video, Path(temp),
                                           options=comments.CommentOptions("latest", True, 2), log=lambda _: None)
            data = json.loads((Path(temp) / result["path"]).read_text(encoding="utf-8"))
        self.assertTrue(result["limit_reached"])
        self.assertEqual(result["top_level_count"], 2)
        self.assertEqual(result["scanned_count"], 3)
        self.assertEqual(result["reply_count"], 21)
        self.assertEqual([thread["id"] for thread in data["comments"]], ["2", "3"])
        self.assertEqual(get.call_args_list[0].args[2]["mode"], 2)
        self.assertEqual(get.call_count, 4)

    def test_repeated_page_stays_partial_and_preserves_previous_export(self):
        repeated = roots(row(1), offset="same")
        with tempfile.TemporaryDirectory() as temp, patch.object(comments, "sign", side_effect=lambda _, p: p), \
                patch.object(comments, "api_get", side_effect=[repeated, repeated]):
            out = Path(temp)
            previous = out / f"{VIDEO.bvid}.comments.json"
            previous.write_text("previous archive", encoding="utf-8")
            result = comments.export_video(object(), VIDEO, out, log=lambda _: None)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["top_level_count"], 1)
            self.assertTrue((out / result["path"]).is_file())
            self.assertTrue(result["path"].endswith(".comments.partial.json"))
            self.assertEqual(previous.read_text(encoding="utf-8"), "previous archive")

    def test_stop_keeps_already_fetched_roots(self):
        def stop_after_first_page(_msg):
            nonlocal stopped
            stopped = "已读取" in _msg

        stopped = False
        with tempfile.TemporaryDirectory() as temp, patch.object(comments, "sign", side_effect=lambda _, p: p), \
                patch.object(comments, "api_get", return_value=roots(row(1), offset="next")) as get:
            result = comments.export_video(object(), VIDEO, Path(temp),
                                           stopped=lambda: stopped, log=stop_after_first_page)
            self.assertEqual(result["status"], "stopped")
            self.assertTrue((Path(temp) / result["path"]).is_file())
            self.assertEqual(get.call_count, 1)
