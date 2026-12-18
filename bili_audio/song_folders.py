"""把音频和同目录的报告、频谱图、歌词原地归到同名文件夹。"""
from __future__ import annotations

import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .archive import ArchiveCancelled, Entry


@dataclass(frozen=True)
class SongFolder:
    directory: Path
    files: tuple[Entry, ...]

    @property
    def pending(self) -> tuple[Entry, ...]:
        return tuple(e for e in self.files if e.relative.parent != self.directory)

    @property
    def has_lyrics(self) -> bool:
        return any(e.relative.suffix.lower() == ".lrc" for e in self.files)


def plan_songs(root: Path, entries: list[Entry]) -> list[SongFolder]:
    """以音频为准，精确匹配同名附件。保留曲号、空格和曲名里的点。"""
    songs = defaultdict(list)
    stems = {}
    audio = {}
    for entry in entries:
        if entry.kind != "音频":
            continue
        path = entry.relative
        stem = path.stem.casefold()
        parent = path.parent
        parent_name = (root / parent).name
        if parent_name == "整轨" and stem in {"完整合辑", "完整合辑atmos", "完整合辑 [atmos]"}:
            continue
        directory = parent if parent_name.casefold() == stem else parent / path.stem
        songs[directory].append(entry)
        stems[parent, stem] = directory
        audio[parent, path.name.casefold()] = directory
        # 中断后再次运行时，也能找回仍在上一层的同名附件。
        if directory == parent and parent.name:
            stems[parent.parent, stem] = directory
            audio[parent.parent, path.name.casefold()] = directory

    for entry in entries:
        path = entry.relative
        parent, name = path.parent, path.name.casefold()
        directory = None
        if name.endswith(".json"):
            directory = audio.get((parent, name.removesuffix(".json")))
        elif name.endswith(".spectrum.png"):
            key = name.removesuffix(".spectrum.png")
            directory = audio.get((parent, key), stems.get((parent, key)))
        elif name.endswith(".lrc"):
            key = name.removesuffix(".lrc")
            directory = stems.get((parent, key), audio.get((parent, key)))
            if directory is None:
                # 多轨歌词由 subtitles.export_page 写成 曲名.subtitle.01.zh-CN.lrc。
                match = re.fullmatch(r"(.+)\.subtitle\.\d+\.[a-z0-9-]+", key)
                if match:
                    directory = stems.get((parent, match[1]))
        if directory is not None:
            songs[directory].append(entry)
    return [SongFolder(directory, tuple(files)) for directory, files in songs.items()]


def _check_path(path: Path, entry: Entry | None = None) -> None:
    info = path.lstat()
    valid = (stat.S_ISREG(info.st_mode) and entry.matches(info)) if entry else stat.S_ISDIR(info.st_mode)
    if (not valid or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.resolve(strict=True) != path):
        raise ValueError(f"文件或目录已变更，请刷新预览：{path}")


def _move(source: Path, target: Path) -> None:
    """同一目录树内移动，任何平台均不覆盖目标。"""
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target, follow_symlinks=False)
        try:
            source.unlink()
        except BaseException:
            target.unlink()
            raise


def organize_songs(root: Path, songs: list[SongFolder], *, progress=None, cancelled=None) -> int:
    """先校验全部选中项，再逐个移动。取消或失败时将已移动的文件放回原处。"""
    root = root.resolve(strict=True)
    if not root.name or not root.is_dir():
        raise ValueError("请选择一个具体的下载文件夹")

    def check_cancelled():
        if cancelled and cancelled():
            raise ArchiveCancelled

    moves = []
    targets = set()
    for song in songs:
        check_cancelled()
        if not song.pending:
            continue
        relative = song.directory
        if (relative.anchor or ".." in relative.parts or not relative.name
                or relative.name != relative.name.rstrip(". ")):
            raise ValueError(f"无法创建歌曲文件夹：{relative}")
        folder = root / relative
        _check_path(folder.parent)
        if os.path.lexists(folder):
            _check_path(folder)
        for entry in song.files:
            path = entry.relative
            if path.anchor or ".." in path.parts or path.parent not in (relative, relative.parent):
                raise ValueError(f"文件不在对应的歌曲目录：{path}")
            _check_path(root / path, entry)
            if path.parent == relative:
                continue
            target = folder / path.name
            if target in targets or os.path.lexists(target):
                raise FileExistsError(f"目标已存在，未移动文件：{target}")
            targets.add(target)
            moves.append((entry, target))

    moved = []
    created = []
    try:
        for entry, target in moves:
            check_cancelled()
            source = root / entry.relative
            _check_path(source, entry)
            if not os.path.lexists(target.parent):
                target.parent.mkdir()
                created.append(target.parent)
            _check_path(target.parent)
            _move(source, target)
            moved.append((entry, target))
            if progress:
                progress(len(moved), len(moves), str(target.relative_to(root)))
        check_cancelled()
    except BaseException as error:
        failed = []
        for entry, target in reversed(moved):
            try:
                _check_path(target, entry)
                _move(target, root / entry.relative)
            except (OSError, ValueError) as exc:
                failed.append(str(exc))
        for folder in reversed(created):
            try:
                folder.rmdir()  # 仅移除本次新建且仍为空的文件夹。
            except OSError:
                pass
        if failed:
            raise RuntimeError(f"有 {len(failed)} 个文件未能归位，请刷新目录检查。{failed[0]}") from error
        raise
    return len(moved)
