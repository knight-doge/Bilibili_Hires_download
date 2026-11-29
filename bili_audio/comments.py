"""导出视频评论和楼中楼。评论区按稿件共享，不区分分 P。"""
from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import api
from .batch import collection_ids
from .http import BiliError, api_get, json_dump
from .models import Video
from .wbi import sign


@dataclass(frozen=True)
class CommentOptions:
    sort: str = "hot"
    up_only: bool = False
    limit: int = 0


def _comment(row: dict) -> dict:
    member = row.get("member") or {}
    content = row.get("content") or {}
    return {
        "id": row.get("rpid_str") or str(row["rpid"]),
        "parent_id": row.get("parent_str") or str(row.get("parent", 0)),
        "author": member.get("uname", ""),
        "author_id": str(member.get("mid") or row.get("mid") or ""),
        "created_at": row.get("ctime"),
        "likes": row.get("like", 0),
        "text": content.get("message", ""),
    }


def _children(session, params, thread, stopped):
    replies = {}
    page = 1
    while not stopped():
        data = api_get(session, "/x/v2/reply/reply", {
            **params, "root": thread["id"], "pn": page, "ps": 20,
        })["data"]
        before = len(replies)
        for row in data.get("replies") or []:
            reply = _comment(row)
            replies[reply["id"]] = reply
        thread["replies"] = list(replies.values())
        pagination = data["page"]
        if len(replies) >= pagination["count"]:
            return True
        if len(replies) == before or page * pagination["size"] >= pagination["count"]:
            raise RuntimeError("楼中楼分页结束，但回复数少于接口报告的数量")
        page += 1
    return False


def export_video(session, video: Video, output: Path, *, options=CommentOptions(),
                 stopped=lambda: False, log=print) -> dict:
    """返回导出状态和计数，失败或停止时保留已抓取的部分。"""
    if stopped():
        return {"status": "stopped"}
    log(f"  {video.bvid} · 下载评论区")
    params = {"oid": video.aid, "type": 1}
    threads = {}
    owner_id = str(video.owner_id or "")
    seen = set()
    seen_roots = set()
    offset = ""
    status = "stopped"
    error = None
    limit_reached = False
    try:
        while not stopped():
            query = {**params, "mode": 3 if options.sort == "hot" else 2, "plat": 1, "web_location": 1315875,
                     "pagination_str": json.dumps({"offset": offset}, separators=(",", ":"))}
            data = api_get(session, "/x/v2/reply/wbi/main", sign(session, query))["data"]
            owner_id = owner_id or str((data.get("upper") or {}).get("mid") or "")
            if options.up_only and not owner_id:
                raise RuntimeError("接口未返回 UP 主 ID，无法判断参与者")
            pinned = data.get("top_replies") or []
            rows = data.get("replies") or []
            new_roots = set()
            for row, is_pinned in [(row, True) for row in pinned] + [(row, False) for row in rows]:
                item = _comment(row)
                key = item["id"]
                if not is_pinned:
                    new_roots.add(key)
                if stopped():
                    break
                if key in seen:
                    if is_pinned and key in threads:
                        threads[key]["pinned"] = True
                    continue
                seen.add(key)
                thread = {**item, "pinned": is_pinned, "replies": [], "reply_count": row.get("rcount") or 0,
                          "replies_complete": False, "up_participated": bool(owner_id and item["author_id"] == owner_id)}
                if not options.up_only or thread["up_participated"]:
                    threads[key] = thread
                try:
                    thread["replies_complete"] = not thread["reply_count"] or _children(session, params, thread, stopped)
                finally:
                    if owner_id and any(reply["author_id"] == owner_id for reply in thread["replies"]):
                        thread["up_participated"] = True
                        threads[key] = thread
                if not thread["replies_complete"]:
                    break
                if options.limit and len(threads) >= options.limit:
                    limit_reached = True
                    break
            if stopped():
                break
            if limit_reached:
                status = "complete"
                break
            cursor = data["cursor"]
            if cursor.get("is_end"):
                status = "complete"
                break
            offset = (cursor.get("pagination_reply") or {}).get("next_offset")
            if not offset or not (new_roots - seen_roots):
                raise RuntimeError("评论分页未返回新评论或缺少下一页游标")
            seen_roots.update(new_roots)
            log(f"  {video.bvid} · 已读取 {len(seen)} 楼，保存 {len(threads)} 楼")
    except Exception as exc:
        status = "failed"
        error = str(exc)

    result = {"status": status, "top_level_count": len(threads),
              "reply_count": sum(len(thread["replies"]) for thread in threads.values()),
              "sort": options.sort, "up_only": options.up_only, "limit": options.limit,
              "limit_reached": limit_reached, "scanned_count": len(seen)}
    if error:
        result["error"] = error
        log(f"  ! {video.bvid} 评论区：{error}")
    if threads or status == "complete":
        suffix = ".comments.json" if status == "complete" else ".comments.partial.json"
        qualifiers = []
        if options.sort == "latest":
            qualifiers.append("latest")
        if options.up_only:
            qualifiers.append("up")
        if options.limit:
            qualifiers.append(f"limit-{options.limit}")
        target = output / (".".join([video.bvid, *qualifiers]) + suffix)
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output, prefix=video.bvid, suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
        try:
            json_dump(temp, {"bvid": video.bvid, "aid": video.aid, "title": video.title,
                             **result, "comments": list(threads.values())})
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
        result["path"] = target.name
        log(f"  {target.name} · 主评论 {result['top_level_count']} 条，回复 {result['reply_count']} 条")
    return result


def download_sources(session, sources, output: Path, *, options=CommentOptions(),
                     stopped=lambda: False, log=print) -> int:
    """复用合集解析，每个 BV 号只导出一次。"""
    seen = set()
    failed = 0
    for source in dict.fromkeys(sources):
        if stopped():
            break
        try:
            ids = collection_ids(session, source)
            if ids is None:
                ids = [api.resolve_url(session, source)]
            else:
                log(f"合集已展开：{len(ids)} 条")
        except (BiliError, ValueError) as error:
            log(f"✗ {source}：{error}")
            failed += 1
            continue
        for vid in ids:
            if stopped():
                break
            if vid in seen:
                continue
            try:
                video = api.get_video(session, vid)
                if video.bvid in seen:
                    continue
                seen.add(video.bvid)
                report = export_video(session, video, output, options=options, stopped=stopped, log=log)
                failed += report["status"] == "failed"
            except (BiliError, ValueError, OSError) as error:
                log(f"✗ {vid}：{error}")
                failed += 1
    return failed
