"""Durable, bounded-size writes for a session-owned attachment copy.

The attachment route serializes calls and supplies its validated import
directory. An existing directory without a manifest is a cancellation marker
or belongs to a different attachment workflow.
"""

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import stat

from . import workbench as W
from .filelock import atomic_json, read_text
from .windows_paths import io_path, resolve_path


CHUNK_BYTES = 1024 * 1024
_MANIFEST = ".clipboard-upload.json"
_PARTIAL = ".clipboard-upload.part"


def _conflict(message="附件暂存状态已变化，请重新粘贴文件。"):
    return W.Problem("attachment_stream_conflict", message, 409)


def _write_failed():
    return W.Problem("attachment_stream_write", "无法保存附件，请检查本机磁盘空间和访问权限。", 507)


def _root(root):
    root = Path(root)
    if not root.is_absolute() or resolve_path(root) != root:
        raise _conflict()
    return root


def _name(name):
    if (
        not isinstance(name, str)
        or not name.strip()
        or any(char in name for char in ("/", "\\", ":", "\x00"))
        or name.endswith((".", " "))
        or name.casefold() in {_MANIFEST, _PARTIAL}
        or getattr(os.path, "isreserved", lambda value: False)(name)
    ):
        raise W.Problem("invalid_attachment", "附件文件名无效。")
    return name


def _stat(path):
    try:
        value = io_path(path).lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(value.st_mode)
        or getattr(value, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise _conflict()
    return value


def _metadata(root):
    path = root / _MANIFEST
    if _stat(path) is None:
        return None
    try:
        value = json.loads(read_text(path))
        if not isinstance(value, dict) or type(value.get("bytes")) is not int or value["bytes"] < 1:
            raise ValueError
        _name(value.get("name"))
    except (ValueError, OSError, W.Problem):
        raise _conflict() from None
    return value


def _layout(root):
    metadata = _metadata(root)
    if metadata is None or metadata.get("cancelled"):
        raise _conflict("附件暂存不存在或已经取消，请重新选择文件。")
    partial = root / _PARTIAL
    target = root / metadata["name"]
    old = _stat(partial)
    final = _stat(target)
    if (
        final and (old or final.st_size != metadata["bytes"])
        or old and old.st_size > metadata["bytes"]
    ):
        raise _conflict()
    return metadata, partial, target, old, final


def is_pending(root):
    metadata = _metadata(_root(root))
    return metadata is not None and not metadata.get("cancelled")


def begin(root, name, size):
    root = _root(root)
    name = _name(name)
    if type(size) is not int or size < 1:
        raise W.Problem("invalid_attachment", "附件为空或大小无效。")
    metadata = {"name": name, "bytes": size}
    if _metadata(root) is not None:
        current, _, _, old, final = _layout(root)
        if current != metadata:
            raise _conflict("导入标识已经对应其他附件。")
        return {"bytes": size, "received": (final or old).st_size if final or old else 0}
    try:
        io_path(root).mkdir(parents=True)
    except FileExistsError:
        raise _conflict("附件导入已取消或使用了已有标识，请重新选择文件。") from None
    except OSError as error:
        raise _write_failed() from error
    try:
        atomic_json(root / _MANIFEST, metadata)
    except OSError as error:
        raise _write_failed() from error
    return {"bytes": size, "received": 0}


def _decode(encoded):
    if not isinstance(encoded, str) or len(encoded) > 4 * ((CHUNK_BYTES + 2) // 3):
        raise W.Problem("attachment_chunk_limit", "单个传输分块超过 1 MiB，请重试导入。", 413)
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise W.Problem("invalid_attachment", "附件分块编码损坏。") from None
    if not data:
        raise W.Problem("invalid_attachment", "附件分块为空。")
    if len(data) > CHUNK_BYTES:
        raise W.Problem("attachment_chunk_limit", "单个传输分块超过 1 MiB，请重试导入。", 413)
    return data


def _same_file(first, second):
    return (first.st_dev, first.st_ino, first.st_size, first.st_mtime_ns) == (
        second.st_dev, second.st_ino, second.st_size, second.st_mtime_ns
    )


def append(root, offset, encoded):
    if type(offset) is not int or offset < 0:
        raise W.Problem("invalid_attachment", "附件分块位置无效。")
    data = _decode(encoded)
    metadata, partial, target, old, final = _layout(_root(root))
    known = final or old
    received = known.st_size if known else 0
    end = offset + len(data)
    if offset > received or end > metadata["bytes"]:
        raise _conflict("附件分块不连续或超出已登记的文件大小。")
    path = target if final else partial
    mode = "rb" if final else "r+b" if old else "x+b"
    try:
        with io_path(path).open(mode) as stream:
            if known and not _same_file(known, os.fstat(stream.fileno())):
                raise _conflict()
            if offset < received:
                overlap = min(len(data), received - offset)
                stream.seek(offset)
                if stream.read(overlap) != data[:overlap]:
                    raise _conflict("重复的附件分块内容与之前写入的内容不同。")
                if end <= received:
                    return {"bytes": metadata["bytes"], "received": received}
                data = data[overlap:]
            stream.seek(received)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as error:
        raise _write_failed() from error
    return {"bytes": metadata["bytes"], "received": end}


def finish(root):
    metadata, partial, target, old, final = _layout(_root(root))
    known = final or old
    if known is None or known.st_size != metadata["bytes"]:
        raise _conflict("附件还未接收完整，请继续导入或重新选择文件。")
    source = target if final else partial
    try:
        with io_path(source).open("rb") as stream:
            if not _same_file(known, os.fstat(stream.fileno())):
                raise _conflict()
            stamp = W.file_text_stamp(stream)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if W.file_text_stamp(stream) != stamp:
                raise _conflict()
        current = _stat(source)
        if current is None or not _same_file(known, current):
            raise _conflict()
        if not final:
            if _stat(target) is not None:
                raise _conflict()
            io_path(partial).rename(io_path(target))
        info = _stat(target)
        if info is None or not _same_file(known, info):
            raise _conflict()
    except OSError as error:
        raise _write_failed() from error
    return {"path": target, "bytes": info.st_size, "hash": digest, "stat": info}



def cancel(root):
    """Delete only files owned by this import, leaving the ID reserved."""
    root = _root(root)
    metadata = _metadata(root)
    if metadata is None:
        return False
    partial = root / _PARTIAL
    target = root / metadata["name"]
    try:
        # A Windows reader can hold a file open during upload finalization.
        # Record the cancellation before unlink so that reader cannot publish it.
        if not metadata.get("cancelled"):
            atomic_json(root / _MANIFEST, dict(metadata, cancelled=True))
        # Keep the manifest until both payload paths are cleared so a
        # recovered cancellation can retry after any partial failure.
        for path in (partial, target, root / _MANIFEST):
            if _stat(path) is not None:
                io_path(path).unlink()
    except OSError as error:
        raise W.Problem("attachment_cleanup_pending", "附件已取消，请关闭占用文件的程序后重试清理。", 409) from error
    return True


def discard_copy(root, name, owned):
    """Clear the single file owned by an unpublished archive attempt."""
    try:
        root = _root(root)
        target = root / _name(name)
        current = _stat(target)
        if current is not None:
            if owned is None or (current.st_dev, current.st_ino) != (owned.st_dev, owned.st_ino):
                return
            io_path(target).unlink()
        io_path(root).rmdir()
    except (OSError, W.Problem):
        # Preserve the original failure if the attempt's files are busy.
        pass


def copy_original(root, name, source, size):
    """Write the bytes from an already verified read handle in bounded chunks."""
    root = _root(root)
    target = root / _name(name)
    try:
        io_path(root).mkdir(parents=True)
    except FileExistsError:
        raise _conflict("此附件副本的导入标识已被占用。") from None
    except OSError as error:
        raise _write_failed() from error
    completed = False
    written = None
    try:
        digest = hashlib.sha256()
        remaining = size
        with io_path(target).open("xb") as destination:
            written = os.fstat(destination.fileno())
            while remaining:
                try:
                    data = source.read(min(remaining, CHUNK_BYTES))
                except OSError as error:
                    raise W.Problem("attachment_moved", "无法读取原文件，请重新定位。", 409) from error
                if not data:
                    raise W.Problem("attachment_changed", "本地原文件已变化，请重新选择。", 409)
                destination.write(data)
                digest.update(data)
                remaining -= len(data)
            destination.flush()
            os.fsync(destination.fileno())
            written = os.fstat(destination.fileno())
        info = _stat(target)
        if info is None or not _same_file(written, info) or info.st_size != size:
            raise _conflict("附件副本已变化，请重新保存。")
        completed = True
        return {"bytes": size, "hash": digest.hexdigest(), "stat": info}
    except OSError as error:
        raise _write_failed() from error
    finally:
        if not completed:
            discard_copy(root, name, written)
