"""子任务引用验收文件时使用的项目相对路径。"""
from pathlib import PurePosixPath, PureWindowsPath

from . import workbench as W


def relative_path(value):
    if not isinstance(value, str):
        raise W.Problem("invalid_review_path", "验收路径必须是相对文件路径", 400)
    path = PurePosixPath(value.replace("\\", "/"))
    if not path.parts or path.is_absolute() or PureWindowsPath(value).drive or ".." in path.parts or "\0" in value:
        raise W.Problem("invalid_review_path", "验收路径必须在候选范围内", 400)
    return path.as_posix()
