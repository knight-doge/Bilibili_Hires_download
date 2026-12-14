"""分片并发下载：断点续传、URL 过期自动换流。"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Callable

import requests

from .config import REFERER, UA

Progress = Callable[[int, int, float], None]  # done, total, bytes/s
Refresh = Callable[[], list[str]]

CHUNK_MIN = 4 * 1024 * 1024


def _headers() -> dict[str, str]:
    return {
        "User-Agent": UA,
        "Referer": REFERER,
        "Origin": "https://www.bilibili.com",
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }


def _probe(session: requests.Session, url: str) -> tuple[int, bool]:
    r = session.get(url, headers={**_headers(), "Range": "bytes=0-0"}, stream=True, timeout=20)
    try:
        if r.status_code == 206:
            cr = r.headers.get("Content-Range", "")
            total = int(cr.rsplit("/", 1)[-1]) if "/" in cr else 0
            return total, True
        if r.status_code == 200:
            return int(r.headers.get("Content-Length") or 0), False
        if r.status_code in (403, 401):
            raise PermissionError("流地址已过期")
        r.raise_for_status()
        return 0, False
    finally:
        r.close()


class _Chunk:
    __slots__ = ("start", "end", "pos")

    def __init__(self, start: int, end: int, pos: int | None = None):
        self.start = start
        self.end = end
        self.pos = start if pos is None else pos


def download(
    urls: list[str],
    dest: Path,
    *,
    threads: int = 4,
    progress: Progress | None = None,
    refresh: Refresh | None = None,
    replace: bool = False,
) -> int:
    """把 urls[0]（失效时自动尝试备用/刷新）下载到 dest，返回字节数。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    state_path = dest.with_name(dest.name + ".part.json")
    part = dest.with_name(dest.name + ".part")

    if dest.exists() and not replace and part.exists() is False:
        return dest.stat().st_size

    url_list = list(urls)

    def probe_urls(session, candidates):
        for index, url in enumerate(candidates):
            try:
                total, ranged = _probe(session, url)
            except (requests.RequestException, OSError, ValueError):
                continue
            if total > 0:
                return total, ranged, [url, *candidates[:index], *candidates[index + 1:]]
        raise RuntimeError("无法连接流地址或获取文件大小")

    with requests.Session() as session:
        try:
            total, ranged, url_list = probe_urls(session, url_list)
        except RuntimeError:
            if not refresh:
                raise
            total, ranged, url_list = probe_urls(session, refresh() or url_list)

    # 续传状态
    chunks: list[_Chunk] = []
    if ranged and part.exists() and part.stat().st_size == total and state_path.exists():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            if st.get("total") == total and st.get("urls_tail", "") == url_list[0].split("?")[0][-60:]:
                chunks = [_Chunk(*c) for c in st["chunks"]]
        except Exception:
            chunks = []
    if not chunks:
        n = max(1, min(threads, math.ceil(total / CHUNK_MIN))) if ranged else 1
        size = math.ceil(total / n)
        chunks = [_Chunk(i * size, min(total - 1, (i + 1) * size - 1)) for i in range(n)]
        with open(part, "wb") as f:
            f.truncate(total)

    lock = threading.Lock()
    refresh_lock = threading.Lock()
    done = sum(c.pos - c.start for c in chunks)
    stop = threading.Event()
    start_ts = time.time()
    tail = url_list[0].split("?")[0][-60:]
    state_tmp = state_path.with_suffix(".json.tmp")

    def save_state() -> None:
        state_tmp.write_text(
            json.dumps({"total": total, "urls_tail": tail, "chunks": [[c.start, c.end, c.pos] for c in chunks]}),
            encoding="utf-8",
        )
        state_tmp.replace(state_path)

    def report(force: bool = False) -> None:
        if not progress:
            return
        with lock:
            d = done
        elapsed = max(0.001, time.time() - start_ts)
        progress(d, total, d / elapsed)

    def worker(chunk: _Chunk) -> None:
        nonlocal done, url_list
        for attempt in range(5):
            candidates = url_list
            for url in candidates:
                if stop.is_set() or chunk.pos > chunk.end:
                    return
                if not ranged:
                    with lock:
                        done -= chunk.pos
                        chunk.pos = 0
                try:
                    headers = _headers()
                    if ranged:
                        headers["Range"] = f"bytes={chunk.pos}-{chunk.end}"
                    with requests.get(url, headers=headers, stream=True, timeout=30) as r:
                        r.raise_for_status()
                        if ranged:
                            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", r.headers.get("Content-Range", ""))
                            if r.status_code != 206 or not match or tuple(map(int, match.groups())) != (
                                chunk.pos, chunk.end, total,
                            ):
                                raise ValueError("服务器返回的分片范围与请求不一致")
                        elif r.status_code != 200:
                            raise ValueError("服务器未返回完整音视频流")
                        with open(part, "r+b", buffering=0) as f:
                            f.seek(chunk.pos)
                            for block in r.iter_content(256 * 1024):
                                if not block:
                                    continue
                                if stop.is_set():
                                    return
                                if len(block) > chunk.end + 1 - chunk.pos:
                                    raise ValueError("服务器返回的数据超出分片范围")
                                written = f.write(block)
                                with lock:
                                    chunk.pos += written
                                    done += written
                                if written != len(block):
                                    raise OSError("分片写入不完整")
                                report()
                    if chunk.pos > chunk.end:
                        return
                except Exception:
                    continue
            if stop.is_set() or attempt == 4:
                break
            with refresh_lock:
                if refresh and candidates is url_list and not stop.is_set():
                    try:
                        url_list = refresh() or url_list
                    except Exception:
                        pass
            if candidates is url_list and stop.wait(1.5 * (attempt + 1)):
                return
        stop.set()

    ts = [threading.Thread(target=worker, args=(c,), daemon=True) for c in chunks]
    for t in ts:
        t.start()
    try:
        while any(t.is_alive() for t in ts):
            for t in ts:
                t.join(0.3)
            with lock:
                save_state()
    except BaseException:
        stop.set()
        for t in ts:
            t.join()
        raise
    finally:
        with lock:
            save_state()

    if stop.is_set() or any(c.pos <= c.end for c in chunks):
        raise RuntimeError("下载未完成（网络中断或地址失效），已保留 .part 供续传")

    part.replace(dest)
    state_path.unlink(missing_ok=True)
    report(True)
    return total
