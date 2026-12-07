"""Fixed parser workers get trusted code and one approved input."""
# 主要引用方包括 `documents.py` 和 `image_processing.py`。
from contextlib import contextmanager
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from . import workbench as W, safe_executor as X


# 包装 `safe_executor.py` 创建的原进程。
# 后台线程持续读完管道，`result` 或 `error` 随 `done` 发布给调用方。
class ParserProcess:
    isolation = 'appcontainer-parser'

    def __init__(self, process):
        self.process = process
        self.done = threading.Event()
        self.result = self.error = None
        def collect():
            try:
                self.result = process.communicate()
            except Exception as error:
                self.error = error
            finally:
                self.done.set()
        threading.Thread(target=collect, daemon=True).start()

    def __getattr__(self, name):
        return getattr(self.process, name)

    def communicate(self, input=None, timeout=None):
        if not self.done.wait(timeout):
            raise subprocess.TimeoutExpired('isolated parser', timeout)
        if self.error:
            raise self.error
        return self.result


@contextmanager
def open_attachment(item):
    """Give the fixed worker one read-only seekable handle for a bound attachment."""
    from . import attachment_references
    from .windows_paths import io_path

    path = attachment_references.verify(item)
    try:
        stream = io_path(path).open("rb")
    except OSError as error:
        raise W.Problem("attachment_moved", "资料已移动或无法打开，请重新定位。", 409) from error
    with stream:
        attachment_references.verify(item, opened=stream)
        try:
            yield stream
        finally:
            attachment_references.verify(item, opened=stream)


# 已保存的原件可使用只读句柄。小文件沿用原有输入副本。
def start(kind, request, *, readonly_input=None):
    if kind not in {'document', 'image', 'video'}:
        raise ValueError('Unknown fixed worker')
    if readonly_input is None:
        with Path(request['path']).open('rb') as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        if len(raw)>2*1024*1024 or hashlib.sha256(raw).hexdigest()!=request['hash']:
            raise W.Problem('parser_source', '解析输入已变化，未运行', 409)
    with tempfile.TemporaryDirectory(prefix='harness-parser-source-') as directory:
        root = Path(directory)
        if readonly_input is None:
            (root/'input').write_bytes(raw)
            worker_request = dict(request, path='input')
        else:
            worker_request = {**request, 'file_input': True}
            worker_request.pop('path', None)
        (root/'request.json').write_text(json.dumps(worker_request), encoding='utf8')
        worker = kind+'_worker.py'
        shutil.copyfile(W.P.app_root()/'loop'/worker, root/worker)
        if kind == 'image':
            dependencies = ('PIL',)
        elif kind == 'video':
            dependencies = ('av', 'PIL')
        else:
            dependencies = {'pdf': ('pypdf',), 'xlsx': ('openpyxl', 'et_xmlfile', 'defusedxml')}.get(request.get('format'), ())
        for dependency in dependencies:
            spec = importlib.util.find_spec(dependency)
            if spec is None or not spec.submodule_search_locations:
                raise W.Problem('parser_dependency', '缺少随程序安装的解析依赖', 503)
            package = Path(next(iter(spec.submodule_search_locations)))
            X._copy(package, root/dependency)
            if dependency == 'av' and (package.parent/'av.libs').is_dir():
                X._copy(package.parent/'av.libs', root/'av.libs')
        options = {"readonly_input": readonly_input} if readonly_input is not None else {}
        process = X.start(['python',worker,'request.json'],cwd=root,
                          memory=256*1024*1024,processes=1,time_limit=8,minimal_runtime=True, **options)
    return ParserProcess(process)
