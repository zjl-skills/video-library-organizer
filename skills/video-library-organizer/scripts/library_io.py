"""Filesystem and metadata primitives shared by the organizer (Python 3.9+)."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath

VIDEO = {
    ".mkv",
    ".mp4",
    ".m4v",
    ".mov",
    ".avi",
    ".ts",
    ".m2ts",
    ".webm",
    ".wmv",
    ".mpg",
    ".mpeg",
    ".flv",
}
SUB = {".srt", ".ass", ".ssa", ".vtt", ".sup", ".sub", ".idx", ".smi"}
AUDIO = {".mka", ".ac3", ".eac3", ".aac", ".dts", ".flac", ".m4a"}
IMAGE = {".jpg", ".jpeg", ".png", ".webp"}
MEDIA_EXT = VIDEO | SUB | AUDIO | IMAGE | {".nfo"}
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)


def linked(path):
    if path.is_symlink():
        return True
    try:
        return bool(
            getattr(path.lstat(), "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    except FileNotFoundError:
        return False


def absolute(value):
    path = Path(os.path.abspath(Path(value).expanduser()))
    for part in (path, *path.parents):
        if linked(part):
            raise ValueError(f"符号链接或重解析点需要单独指定真实路径: {part}")
    return path


def relative_path(value):
    """Manifests always use forward slashes, independent of the host OS."""
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError(f"无效相对路径: {value!r}")
    if (
        PureWindowsPath(value).drive
        or PurePosixPath(value).is_absolute()
        or any(p in {"", ".", ".."} for p in value.split("/"))
    ):
        raise ValueError(f"不安全的相对路径: {value}")
    return PurePosixPath(value)


def within(root, name):
    return absolute(root.joinpath(*relative_path(name).parts))


def component(value):
    """Reject lossy conversions so two distinct names cannot silently merge."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or INVALID.search(value)
        or RESERVED.match(value)
        or value.endswith((" ", "."))
    ):
        raise ValueError(f"名称不能用作跨平台文件名: {value!r}")
    if len(value.encode("utf-8")) > 255:
        raise ValueError(f"名称过长，需要指定较短的名称: {value}")
    return value


def signature(path):
    s = path.stat()
    return [s.st_size, s.st_mtime_ns]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def identical(a, b):
    return a.samefile(b) or (
        a.stat().st_size == b.stat().st_size and digest(a) == digest(b)
    )


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def dumps(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def walk_files(root):
    if not root.is_dir():
        raise ValueError(f"找不到片源目录: {root}")
    files, skipped = [], []

    def raise_error(exc):
        raise exc

    for here, dirs, names in os.walk(root, followlinks=False, onerror=raise_error):
        folder = Path(here)
        for name in sorted(dirs):
            child = folder / name
            if name.startswith(".") or linked(child):
                dirs.remove(name)
                skipped.append(child.relative_to(root).as_posix())
        dirs.sort()
        for name in sorted(names):
            child = folder / name
            if linked(child):
                skipped.append(child.relative_to(root).as_posix())
            elif child.suffix.lower() in MEDIA_EXT and child.is_file():
                files.append(child)
    return files, skipped
