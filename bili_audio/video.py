"""普通投稿和影视剧集的 DASH 选轨、下载与 MP4 封装。"""
from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import api
from .download import download
from .models import Page, Video
from .pipeline import parse_pages, safe_name
from .remux import mux_video

_CODECS = {"avc1": "H.264", "hev1": "HEVC", "hvc1": "HEVC", "av01": "AV1"}
_COMPATIBILITY = {"H.264": 2, "HEVC": 1, "AV1": 0}


@dataclass(frozen=True)
class DashStream:
    id: int
    codec: str
    bandwidth: int
    urls: tuple[str, ...]
    width: int
    height: int
    fps: str

    @property
    def identity(self) -> tuple:
        return self.id, self.codec, self.bandwidth, self.width, self.height, self.fps

    @property
    def codec_name(self) -> str:
        return _CODECS.get(self.codec.split(".")[0], self.codec)

    @property
    def label(self) -> str:
        return f"{self.width}×{self.height} · {self.fps or '?'} fps · {self.codec_name} · 画质 {self.id}"


@dataclass
class PageStreams:
    page: Page
    video_tracks: list[DashStream]
    audio: DashStream | None = None
    error: str = ""
    quality_names: dict[int, str] = field(default_factory=dict)

    @property
    def position_label(self) -> str:
        return f"剧集 ep{self.page.ep_id}" if self.page.ep_id is not None else f"P{self.page.index}"

    def describe(self, track: DashStream) -> str:
        name = self.quality_names.get(track.id, f"画质 {track.id}")
        label = f"{name} · {track.codec_name}"
        if track.width and track.height:
            label += f" · {track.width}×{track.height}"
        if track.fps:
            label += f" · {track.fps} fps"
        if self.audio and self.page.duration > 0 and track.bandwidth > 0 and self.audio.bandwidth > 0:
            megabytes = (track.bandwidth + self.audio.bandwidth) * self.page.duration / 8_000_000
            size = f"{megabytes / 1000:.2f} GB" if megabytes >= 1000 else f"{megabytes:.1f} MB"
            label += f" · 约 {size}"
        return label


def _dash_streams(entries: list[dict]) -> list[DashStream]:
    streams = []
    for entry in entries:
        urls = [entry.get("baseUrl") or entry.get("base_url")]
        urls.extend(entry.get("backupUrl") or entry.get("backup_url") or [])
        urls = tuple(dict.fromkeys(url for url in urls if url))
        if urls:
            streams.append(DashStream(
                id=int(entry["id"]),
                codec=(entry.get("codecs") or "").lower(),
                bandwidth=int(entry.get("bandwidth") or 0),
                urls=urls,
                width=int(entry.get("width") or 0),
                height=int(entry.get("height") or 0),
                fps=str(entry.get("frameRate") or entry.get("frame_rate") or ""),
            ))
    return streams


def inspect_video(session, url: str, page_spec: str, log=print) -> tuple[Video, list[PageStreams]]:
    ref = api.resolve_url(session, url, allow_pgc=True)
    video = api.get_pgc_video(session, ref) if ref.startswith(("ep", "ss")) else api.get_video(session, ref)
    page_spec = page_spec.strip()
    try:
        pages = parse_pages(page_spec, video.pages)
        if page_spec.lower() != "all":
            available = {page.index for page in video.pages}
            for part in page_spec.split(","):
                start, sep, end = part.partition("-")
                first, last = int(start), int(end) if sep else int(start)
                if first not in available or last not in available or first > last:
                    raise ValueError
    except ValueError:
        label = "集数无效" if video.pgc_ref else "分 P 无效"
        raise ValueError(f"{label}，可选 1–{len(video.pages)}，例如 1、1,3-5 或 all") from None
    if not pages:
        raise ValueError("未选中任何剧集或分 P")

    log(f"■ {video.title} ({ref if video.pgc_ref else video.bvid})")
    results = []
    for page in pages:
        try:
            play = api.get_video_playurl(session, video, page)
            dash = play.get("dash") or {}
            names = {str(item.get("quality")): item.get("new_description") or item.get("display_desc")
                     for item in play.get("support_formats") or []}
            tracks = [t for t in _dash_streams(dash.get("video") or [])
                      if t.codec_name in _COMPATIBILITY]
            tracks.sort(key=lambda t: (t.id, _COMPATIBILITY[t.codec_name], t.bandwidth), reverse=True)
            variants = {}
            for track in tracks:
                variants.setdefault((track.id, track.codec_name), track)
            audio = max(
                (t for t in _dash_streams(dash.get("audio") or [])
                 if not t.codec or t.codec.startswith("mp4a.")),
                key=lambda t: t.bandwidth, default=None,
            )
            if not tracks:
                raise ValueError("没有可下载的 DASH 视频轨")
            if audio is None:
                raise ValueError("没有可用的 AAC 音轨")
            quality_names = {track.id: names[str(track.id)] for track in tracks if names.get(str(track.id))}
            results.append(PageStreams(page, list(variants.values()), audio, quality_names=quality_names))
        except Exception as exc:
            failed = PageStreams(page, [], error=str(exc))
            results.append(failed)
            log(f"✗ {failed.position_label} 解析失败：{exc}")
    return video, results


@contextmanager
def _lock_video(path: Path):
    """同一个输出视频只由一个下载进程更新，进程退出后自动解锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("该视频正在由另一个下载任务处理") from None
        yield


def download_video_page(
    session, video: Video, streams: PageStreams, track: DashStream, out: Path,
    *, threads: int = 4, log=print, progress=None,
) -> Path:
    page = streams.page
    audio = streams.audio
    if audio is None or track not in streams.video_tracks:
        raise ValueError(f"请选择 {streams.position_label} 的可用视频轨")

    ref = video.pgc_ref or video.bvid
    title = safe_name(video.title, 72)
    folder = out if len(video.pages) == 1 else out / f"{title} [{ref}]"
    stem = (f"{title} [{ref}]" if len(video.pages) == 1
            else f"{page.index:02d} {safe_name(page.title, 72)}")
    signature = hashlib.sha256(repr((track.identity, audio.identity)).encode()).hexdigest()[:12]
    variant = f"{track.id}-{track.codec_name}"
    dest = folder / f"{stem} [{variant}].mp4"
    cache = folder / ".bili_video_tmp"
    key = f"{ref}-{page.cid}-{signature}"
    video_path = cache / f"{key}.video.m4s"
    audio_path = cache / f"{key}.audio.m4s"
    staging = cache / f"{key}.mp4"

    with _lock_video(cache / f"{ref}-{page.index}-{variant}.lock"):
        if dest.is_file() and dest.stat().st_size:
            log(f"✓ {streams.position_label} 已存在：{dest}")
            return dest

        for kind, stream, path, label in (
            ("video", track, video_path, track.label),
            ("audio", audio, audio_path, "AAC"),
        ):
            log(f"↓ {streams.position_label} {label}")

            def refresh():
                dash = api.get_video_playurl(session, video, page).get("dash") or {}
                fresh = next((s for s in _dash_streams(dash.get(kind) or [])
                              if s.identity == stream.identity), None)
                return list(fresh.urls) if fresh else []

            def report(done, total, rate):
                progress(page.index, label, done, total, rate)

            download(list(stream.urls), path, threads=threads,
                     progress=report if progress else None, refresh=refresh)

        log(f"… {streams.position_label} 正在合并为 MP4")
        try:
            mux_video(video_path, audio_path, staging)
            staging.replace(dest)
        finally:
            staging.unlink(missing_ok=True)
        video_path.unlink(missing_ok=True)
        audio_path.unlink(missing_ok=True)
    log(f"✓ {streams.position_label} {dest}")
    return dest
