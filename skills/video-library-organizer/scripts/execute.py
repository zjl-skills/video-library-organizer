"""Publish a reviewed plan without replacing library files. Journal additions and moves."""

import errno
import math
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from library_io import (
    MEDIA_EXT,
    absolute,
    digest,
    dumps,
    linked,
    read_json,
    signature,
    within,
)
from plan import build, seal


def save(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".vlo-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(dumps(data))
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextmanager
def journal_lock(journal):
    # Lock a stable file, as the journal itself is replaced atomically on every update.
    path = journal.with_name(journal.name + ".lock")
    if linked(path):
        raise ValueError(f"锁路径是链接: {path}")
    with path.open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def file_id(path):
    st = path.stat()
    return [st.st_dev, st.st_ino]


def make_frame(source, temp, style):
    def tool(args):
        p = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120
        )
        if p.returncode:
            raise ValueError(p.stderr.decode("utf-8", errors="replace")[-600:])
        return p.stdout

    duration = float(
        tool(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(source),
            ]
        )
    )
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"无法取得有效片长: {source}")
    landscape = "scale=960:540:force_original_aspect_ratio=decrease,pad=960:540:(ow-iw)/2:(oh-ih)/2,setsar=1"
    # Keep the whole frame in the portrait treatment; the blurred copy only fills the margins.
    portrait = (
        "scale=960:540:force_original_aspect_ratio=decrease,setsar=1,split[bg][fg];"
        "[bg]scale=600:900:force_original_aspect_ratio=increase,crop=600:900,gblur=sigma=25[b];"
        "[fg]scale=600:900:force_original_aspect_ratio=decrease[f];[b][f]overlay=(W-w)/2:(H-h)/2"
    )
    vf = (portrait if style == "poster" else landscape) + ",thumbnail=12"
    tool(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{duration * 0.43:.4f}",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-threads",
            "1",
            "-c:v",
            "mjpeg",
            "-q:v",
            "3",
            "-f",
            "image2",
            str(temp),
        ]
    )
    with temp.open("rb") as f:
        if f.read(2) != b"\xff\xd8":
            raise ValueError(f"没有生成有效的 JPEG: {source}")


def try_link(src, dst):
    try:
        os.link(src, dst)
        return True
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in {
            errno.EACCES,
            errno.EPERM,
            errno.EXDEV,
            errno.ENOTSUP,
            errno.EINVAL,
            errno.ENOSYS,
            errno.EMLINK,
        }:
            raise
        return False


def publish(temp, dest, record, checkpoint):
    """Publish without clobber; on filesystems without hard links use exclusive creation."""
    if os.name == "nt":
        os.rename(temp, dest)  # Windows fails if the destination exists.
    elif try_link(temp, dest):
        temp.unlink()
    else:
        with dest.open("xb") as out:
            record["id"] = file_id(dest)
            record["phase"] = "writing"
            checkpoint()
            with temp.open("rb") as source:
                shutil.copyfileobj(source, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        shutil.copystat(temp, dest)
        temp.unlink()


def ensure_dirs(folder, library, state, checkpoint):
    missing = []
    while not folder.exists():
        if not folder.is_relative_to(library):
            raise ValueError("媒体库的上级目录需存在")
        missing.append(folder)
        folder = folder.parent
    for path in reversed(missing):
        try:
            path.mkdir()
        except FileExistsError:
            if not path.is_dir() or linked(path):
                raise
            continue
        state["directories"].append(path.relative_to(library).as_posix())
        checkpoint()


def stage_file(op, root, library, state, checkpoint):
    dest = within(library, op["target"])
    ensure_dirs(dest.parent, library, state, checkpoint)
    if dest.exists():
        raise FileExistsError(dest)
    source = within(root, op["source"]) if op.get("source") else None
    if source and signature(source) != op["stat"]:
        raise ValueError(f"计划生成后片源发生变化: {source}")
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".vlo-", suffix=".part")
    os.close(fd)
    temp = Path(name)
    creating = None
    try:
        if op["kind"] == "copy":
            if op.get("relocate"):
                temp.unlink()
                if not try_link(source, temp):
                    shutil.copy2(source, temp)
            else:
                shutil.copy2(source, temp)
        elif op["kind"] == "text":
            temp.write_bytes(op["text"].encode("utf-8"))
        elif op["kind"] == "frame":
            make_frame(source, temp, op["style"])
        else:
            raise ValueError(op["kind"])
        hash_ = digest(temp)
        if source and signature(source) != op["stat"]:
            raise ValueError(f"读取过程中片源发生变化: {source}")
        if (
            op["kind"] == "copy"
            and not source.samefile(temp)
            and digest(source) != hash_
        ):
            raise ValueError(f"复制校验失败: {source}")
        creating = {
            "target": op["target"],
            "id": file_id(temp),
            "sha256": hash_,
            "phase": "prepared",
            "source": op.get("source") if op["kind"] == "copy" else None,
            "relocate": op.get("relocate", False),
            "temp": temp.relative_to(library).as_posix(),
        }
        state["files"].append(creating)
        checkpoint()
        publish(temp, dest, creating, checkpoint)
        creating["phase"] = "published"
        checkpoint()
    finally:
        temp.unlink(missing_ok=True)


def restore_source(target, source):
    if try_link(target, source):
        return
    with source.open("xb") as out:
        try:
            with target.open("rb") as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
        except BaseException:
            out.close()
            source.unlink()
            raise
    shutil.copystat(target, source)
    if digest(source) != digest(target):
        raise ValueError(f"还原校验失败: {source}")


def undo_state(state, journal):
    root, library = absolute(state["source"]), absolute(state["library"])
    if state.get("format") != "video-library-organizer/journal-1":
        raise ValueError("非本工具的执行日志")
    if state["state"] == "undone":
        return
    actions = []
    for rec in state["files"]:
        dest = within(library, rec["target"])
        if dest.suffix.lower() not in MEDIA_EXT:
            raise ValueError(dest)
        original = within(root, rec["source"]) if rec["source"] else None
        ours = dest.exists() and file_id(dest) == rec["id"]
        if dest.exists() and not ours and rec["phase"] != "prepared":
            raise ValueError(f"目标已被替换，保留现场: {dest}")
        if ours and digest(dest) != rec["sha256"]:
            raise ValueError(f"目标已被修改，请先核实: {dest}")
        if (
            original
            and ours
            and original.exists()
            and digest(original) != rec["sha256"]
        ):
            raise ValueError(f"原路径内容已变化，请先核实: {original}")
        if original and not original.exists() and (not rec["relocate"] or not ours):
            raise ValueError(f"原路径缺失，请先核实: {original}")
        actions.append((rec, dest, original, ours))
    for rec, dest, original, ours in actions:
        if rec["relocate"] and ours and not original.exists():
            restore_source(dest, original)
    for rec, dest, original, ours in reversed(actions):
        if ours:
            if file_id(dest) != rec["id"] or digest(dest) != rec["sha256"]:
                raise ValueError(f"撤销时目标已变化: {dest}")
            dest.unlink()
        temp = within(library, rec["temp"])
        if (
            temp.exists()
            and file_id(temp) == rec["id"]
            and temp.name.startswith(".vlo-")
        ):
            temp.unlink()
    for rel in reversed(state["directories"]):
        directory = library if rel == "." else within(library, rel)
        try:
            directory.rmdir()  # Only empty directories made by this run.
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
                raise
    state["state"] = "undone"
    save(journal, state)


def undo(journal):
    journal = absolute(journal)
    with journal_lock(journal):
        undo_state(read_json(journal), journal)


def apply(plan_path, journal):
    plan = read_json(plan_path)
    token = plan.pop("checksum", None)
    if token != seal(plan) or plan.get("version") != 1:
        raise ValueError("计划已修改或版本不符，请从决策文件重新生成")
    if plan["blocked"]:
        raise ValueError("计划含待确认事项，先向使用者核实")
    source, library = absolute(plan["source"]), absolute(plan["library"])
    journal = absolute(journal)
    if journal.suffix.lower() != ".json" or not journal.parent.is_dir():
        raise ValueError("请选择已有工作目录中的新 JSON 日志路径")
    with journal_lock(journal):
        if journal.exists():
            raise FileExistsError(f"日志已存在，请检查之前的执行记录: {journal}")
        fresh = build(source, library, plan["rules"], plan["options"])
        if fresh["checksum"] != token:
            raise ValueError("片源、附件或目标目录已变化，请重新生成计划")
        if not plan["operations"]:
            return {"created": 0, "moved": 0, "state": "unchanged"}
        if any(o["kind"] == "frame" for o in plan["operations"]) and not all(
            shutil.which(s) for s in ("ffprobe", "ffmpeg")
        ):
            raise ValueError("生成图片需要 FFmpeg 和 ffprobe")
        state = {
            "format": "video-library-organizer/journal-1",
            "state": "applying",
            "source": str(source),
            "library": str(library),
            "plan": token,
            "directories": [],
            "files": [],
        }
        with journal.open("x", encoding="utf8") as f:
            f.write(dumps(state))

        def checkpoint():
            save(journal, state)

        try:
            for op in plan["operations"]:
                stage_file(op, source, library, state, checkpoint)
            for rec in state["files"]:
                if not rec["relocate"]:
                    continue
                src = within(source, rec["source"])
                dest = within(library, rec["target"])
                if (
                    file_id(dest) != rec["id"]
                    or digest(src) != rec["sha256"]
                    or digest(dest) != rec["sha256"]
                ):
                    raise ValueError(f"移除原路径前校验失败: {src}")
                src.unlink()
            state["state"] = "complete"
            checkpoint()
        except BaseException:
            undo_state(state, journal)
            raise
        return {
            "created": len(state["files"]),
            "moved": sum(f["relocate"] for f in state["files"]),
            "state": "complete",
        }
