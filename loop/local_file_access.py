"""Full-access local reads: page the payload, never restrict access by file size."""

from contextlib import ExitStack
import codecs
import ctypes
from itertools import islice
import os
from pathlib import Path
import stat

from . import leaks, private_keys, projects, workbench as W
from .conversation_access import live_guard
from .tools import Tool
from .workroom_preview import BYTE_PAGE, binary_block, bytes_page

_PAGE = 16 * 1024
_DIRECTORY_PAGE = 100


def _text_page(stream, offset, text):
    """Restore filtering state without loading the preceding file into memory."""
    filt = private_keys.PrivateKeyFilter()
    decoder = codecs.getincrementaldecoder('utf8')(errors='replace')
    stream.seek(0)
    remaining = offset
    while remaining:
        chunk = stream.read(min(65536, remaining))
        if not chunk:
            raise W.Problem('local_file_changed', '读取期间文件发生变化，请重新读取。', 409)
        remaining -= len(chunk)
        filt.feed(decoder.decode(chunk, final=remaining == 0))
    inside = bool(filt.end)
    carried = filt.tail if not inside else ''
    result = filt.feed(text) + filt.finish()
    if carried and result.startswith(carried):
        result = result[len(carried):]
    return leaks.redact_source((private_keys.MASK if inside else '') + result)


def _local_path(value):
    """Resolve normal aliases; devices and network shares are not local files."""
    path = Path(value).expanduser()
    if os.name == 'nt':
        if (not path.is_absolute() or len(path.drive) != 2 or path.drive[1:] != ':'
                or any(os.path.isreserved(part) for part in path.parts[1:])):
            raise W.Problem('invalid_local_path', '请提供普通本机文件或目录的绝对路径。')
    elif not path.is_absolute():
        raise W.Problem('invalid_local_path', '请提供本机文件或目录的绝对路径。')
    path = path.resolve()
    if os.name == 'nt':
        from . import repository_staging
        if repository_staging._kernel().GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) not in {2, 3, 5, 6}:
            raise W.Problem('network_path', '这是网络位置，请通过联网操作访问。', 403)
    return path


def _staged(path, thread):
    """Absolute reads must see the same pending edits as the project's terminal."""
    from . import project_task_view
    resources = projects._scope(thread)['resources']
    for row in sorted(resources, key=lambda r: len(r.get('path', '')), reverse=True):
        if row.get('kind') != 'code' or not row.get('path'):
            continue
        root = Path(row['path'])
        if path.is_relative_to(root):
            stage = project_task_view.lookup(thread['id'], row['id'])
            if stage is not None:
                return stage, path.relative_to(root).as_posix()
    return None, None


def _directory(path, offset, stage, relative):
    # Normal directories are streamed. The overlay merges only its touched entries.
    if stage is None:
        with os.scandir(path) as entries:
            names = [entry.name for entry in islice(entries, offset, offset + _DIRECTORY_PAGE + 1)]
    else:
        names = stage.list('' if relative == '.' else relative)[offset:offset + _DIRECTORY_PAGE + 1]
    rows = []
    for name in names[:_DIRECTORY_PAGE]:
        try:
            info = stage.info('/'.join(p for p in (relative, name) if p != '.')) if stage else (path / name).stat()
            row = dict(name=name, kind='directory' if stat.S_ISDIR(info.st_mode) else 'file')
            if row['kind'] == 'file':
                row['bytes'] = info.st_size
            rows.append(row)
        except OSError:
            rows.append(dict(name=name, kind='unavailable'))
    return dict(ok=True, readKind='directory', entries=rows,
                next=offset + _DIRECTORY_PAGE if len(names) > _DIRECTORY_PAGE else None)


def _file(path, backing, offset, view, revision, *, verify_opened=None):
    with backing.open('rb') as stream:
        if verify_opened is not None:
            verify_opened(stream)
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise W.Problem('invalid_local_path', '此位置不是普通文件。')
        stamp = W.file_text_stamp(stream)
        actual = W.digest(repr((str(path), stamp)).encode())
        if revision is not None and revision != actual:
            raise W.Problem('local_file_changed', '文件版本已变化，请重新选择读取位置。', 409)
        size = info.st_size
        if offset > size:
            raise W.Problem('invalid_offset', '读取位置超过文件末尾。')
        stream.seek(offset)
        raw = stream.read(_PAGE if view == 'text' else BYTE_PAGE)
        count = len(raw)
        inspected = 0
        if view == 'bytes' or binary_block(raw, first=offset == 0):
            page = bytes_page(raw, offset, size)
            result = dict(readKind='bytes', hex=page['hex'], next=page['nextOffset'] if page['hasMore'] else None)
        else:
            try:
                text, end = W.decode_utf8_page(raw, offset, size)
            except UnicodeDecodeError:
                page = bytes_page(raw, offset, size, 'encoding')
                result = dict(readKind='bytes', hex=page['hex'], next=page['nextOffset'] if page['hasMore'] else None,
                              notice='此段不是 UTF-8，已返回原始字节，可交给相应格式解析工具。')
            else:
                if offset == 0:
                    text = text.removeprefix('\ufeff')
                # Existing output redaction applies to content, not directory names or access.
                text = _text_page(stream, offset, text)
                inspected = offset
                result = dict(readKind='text', text=text, next=end if end < size else None)
        if verify_opened is not None:
            verify_opened(stream)
        if W.file_text_stamp(stream) != stamp:
            raise W.Problem('local_file_changed', '读取期间文件发生变化，请重新读取。', 409)
    return dict(result, ok=True, bytes=size, offset=offset, readBytes=count + inspected,
                pageBytes=count, inspectedPrefixBytes=inspected, contentRead=True, revision=actual)


def install(registry, session):
    def read(local_path, offset=0, view='text', revision=None):
        check = live_guard(session, full=True)
        if (not isinstance(local_path, str) or not 0 < len(local_path) <= 32767 or '\0' in local_path
                or type(offset) is not int or offset < 0 or view not in {'text', 'bytes'}
                or revision is not None and not isinstance(revision, str)):
            raise W.Problem('invalid_arguments', '请填写绝对路径和非负位置；续读使用返回的 next 和 revision。')
        try:
            path = _local_path(local_path)
            stage, relative = _staged(path, check())
            with ExitStack() as stack:
                if stage is not None:
                    stack.enter_context(stage.lock)
                    stage.guard()
                    if relative == '.':
                        info, backing = stage.info(), path
                    else:
                        backing, info = stack.enter_context(stage.existing(relative))
                else:
                    backing, info = path, path.stat()
                result = (_directory(path, offset, stage, relative) if stat.S_ISDIR(info.st_mode)
                          else _file(path, backing, offset, view, revision))
                check()
                if stage is not None:
                    stage.guard()
                return dict(result, path=str(path), sourceVersion='staged' if stage else 'original')
        except FileNotFoundError:
            raise W.Problem('local_path_missing', '所给本机路径不存在。', 404) from None
        except PermissionError:
            raise W.Problem('local_path_inaccessible', '操作系统拒绝读取此位置。', 403) from None

    registry.add(Tool('read_local_file', '完全访问下按绝对路径列本机目录或分块读取文件，无整文件大小门槛。'
                      '每次最多返回 16 KiB 文本，offset/next 是字节位置（目录是条目位置），可直接定位大文件后部。'
                      '续读带回 revision 校验版本；view=bytes 读取二进制字节。项目内自动读取本轮暂存版本。',
                      dict(type='object', properties=dict(local_path=dict(type='string'),
                           offset=dict(type='integer', minimum=0),
                           view=dict(type='string', enum=['text', 'bytes']), revision=dict(type='string')),
                           required=['local_path'], additionalProperties=False),
                      read, zone='offflow', kind='read', readonly=True))
