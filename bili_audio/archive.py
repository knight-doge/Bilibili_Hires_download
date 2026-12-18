"""预览下载目录，并将选中的本地文件按原目录结构写入 ZIP。"""
from __future__ import annotations

import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo


AUDIO = {".flac", ".m4a", ".eac3", ".mp3", ".wav", ".aac", ".alac", ".ogg", ".opus", ".ape"}
VIDEO = {".mp4", ".mkv", ".mov", ".webm", ".m4v"}
CAPTIONS = {".lrc", ".srt", ".ass", ".vtt"}
COMPRESSIBLE = {"字幕和歌词", "报告"}
PRESETS = {
    "media": {"音频", "视频", "字幕和歌词"},
    "audio": {"音频"},
    "all": {"音频", "视频", "字幕和歌词", "报告", "频谱图", "图片"},
}


class ArchiveCancelled(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    relative: Path
    kind: str
    size: int
    modified_ns: int
    device: int
    inode: int

    def matches(self, info: os.stat_result) -> bool:
        return (self.size, self.modified_ns, self.device, self.inode) == (
            info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino,
        )


def _kind(path: Path) -> str | None:
    ext = path.suffix.lower()
    name = path.name.lower()
    if ext in AUDIO:
        return "音频"
    if ext in VIDEO:
        return "视频"
    if ext in CAPTIONS:
        return "字幕和歌词"
    if name.endswith(".spectrum.png"):
        return "频谱图"
    if ext in {".jpg", ".jpeg", ".png", ".webp"} and name not in {"login_qr.png", "bili_audio_qr.png"}:
        return "图片"
    if name in {"summary.json", "progress.jsonl"} or name.endswith(".subtitle.compare.json"):
        return "报告"
    if ext == ".json" and Path(path.stem).suffix.lower() in AUDIO | VIDEO:
        return "报告"
    return None


def scan_folder(root: Path, *, cancelled=None) -> list[Entry]:
    """扫描支持的下载文件，不跟随子目录中的符号链接或 Windows 联接点。"""
    root = root.resolve(strict=True)
    if not root.is_dir() or not root.name:
        raise ValueError("请选择一个具体的下载文件夹")
    entries = []

    def visit(folder: Path) -> None:
        for path in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
            if cancelled and cancelled():
                raise ArchiveCancelled
            if path.name.startswith("."):
                continue
            info = path.lstat()
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if stat.S_ISDIR(info.st_mode):
                visit(path)
            elif stat.S_ISREG(info.st_mode):
                kind = _kind(path)
                if kind:
                    entries.append(Entry(path.relative_to(root), kind, info.st_size,
                                         info.st_mtime_ns, info.st_dev, info.st_ino))

    visit(root)
    return entries


def available_zip(path: Path) -> Path:
    """为快捷打包选择尚未占用的文件名。"""
    target = path
    number = 2
    while os.path.lexists(target):
        target = path.with_name(f"{path.stem} ({number}).zip")
        number += 1
    return target


def create_zip(root: Path, entries: list[Entry], target: Path, *, progress=None, cancelled=None) -> Path:
    """只写预览中勾选的文件。完成前使用同一磁盘上的临时文件。"""
    if not entries:
        raise ValueError("请至少选择一个文件")
    root = root.resolve(strict=True)
    if target.suffix.lower() != ".zip":
        raise ValueError("打包文件需要使用 .zip 扩展名")
    if os.path.lexists(target):
        raise FileExistsError(f"文件已存在，请更换保存位置：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # 已压缩的媒体文件直接写入 ZIP，至少需要这些文件占用的空间。
    required = sum(entry.size for entry in entries if entry.kind not in COMPRESSIBLE)
    if shutil.disk_usage(target.parent).free < required:
        raise OSError("保存位置空间不足，请更换磁盘或减少所选文件")
    total = sum(entry.size for entry in entries)
    done = 0
    with tempfile.TemporaryDirectory(prefix=".bili-zip-", dir=target.parent) as temp:
        staging = Path(temp) / "archive.tmp"
        with ZipFile(staging, "w", allowZip64=True) as archive:
            for entry in entries:
                if cancelled and cancelled():
                    raise ArchiveCancelled
                relative = entry.relative
                source = root / relative
                if relative.anchor or ".." in relative.parts or source.resolve(strict=True) != source:
                    raise ValueError(f"文件路径已变更，请刷新预览：{relative}")
                changed = f"文件已变更，请刷新预览：{relative}"
                with source.open("rb") as reader:
                    if not entry.matches(os.fstat(reader.fileno())):
                        raise ValueError(changed)
                    info = ZipInfo.from_file(source, (Path(root.name) / relative).as_posix(),
                                             strict_timestamps=False)
                    info.compress_type = ZIP_DEFLATED if entry.kind in COMPRESSIBLE else ZIP_STORED
                    with archive.open(info, "w") as writer:
                        remaining = entry.size
                        while remaining:
                            if cancelled and cancelled():
                                raise ArchiveCancelled
                            block = reader.read(min(2 * 1024 * 1024, remaining))
                            if not block:
                                raise ValueError(changed)
                            writer.write(block)
                            remaining -= len(block)
                            done += len(block)
                            if progress:
                                progress(done, total, str(relative))
                    if not entry.matches(os.fstat(reader.fileno())):
                        raise ValueError(changed)
        if cancelled and cancelled():
            raise ArchiveCancelled
        # Windows 的 rename 和 POSIX 的硬链接均会拒绝覆盖并发创建的同名文件。
        if os.name == "nt":
            staging.rename(target)
        else:
            os.link(staging, target)
    return target
