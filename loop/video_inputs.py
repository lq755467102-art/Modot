"""Video references kept local until a Provider prepares the actual request."""

from copy import copy
import math

from . import projects, video_frames, workbench as W
from .windows_paths import io_path

_BLOCK_TYPE = "modot_video"
# The provider upload buffers the video. This does not govern local attachment storage.
_NATIVE_VIDEO_MAX_BYTES = 20 * 1024 * 1024


def part(reference):
    return {"type": _BLOCK_TYPE, _BLOCK_TYPE: reference}


def marker(block):
    if isinstance(block, dict) and block.get("type") == _BLOCK_TYPE:
        value = block.get(_BLOCK_TYPE)
        if isinstance(value, dict):
            return value
    return None


def for_run(messages, run_id, *, origins=None):
    """Exclude prior-run media and track modified rows for legacy adoption."""
    result = []
    changed = False
    for message in messages:
        if not isinstance(message.content, list):
            result.append(message)
            continue
        content = [
            block for block in message.content
            if (reference := marker(block)) is None or reference.get("run") == run_id
        ]
        if len(content) == len(message.content):
            result.append(message)
        else:
            changed = True
            if content or message.tool_calls or message.tool_call_id:
                projected = copy(message)
                projected.content = content
                if origins is not None:
                    origins[id(projected)] = message
                result.append(projected)
    return result if changed else messages


def _reference(attachment, duration):
    return dict(
        name=attachment["name"],
        mime=attachment["mime"],
        bytes=attachment["bytes"],
        duration_seconds=duration,
        source=dict(resourceId=attachment["id"], originalHash=attachment["hash"]),
    )


def _duration(value):
    return value if type(value) in (int, float) and 0 < value < math.inf else None


def submission_message(ident, item, run_id):
    from . import attachment_references

    if (attachment_references.is_reference(item) or item["mime"] not in video_frames.FORMAT_BY_MIME
            or item["bytes"] > _NATIVE_VIDEO_MAX_BYTES):
        return None
    from .provider import Msg

    metadata = projects.read_resource(ident, item["id"])
    duration = _duration(metadata["durationSeconds"])
    if duration is None:
        return None
    _, _, attachment, _ = projects._read_scope(ident, item["id"])
    if metadata["source"]["hash"] != attachment.get("hash"):
        raise W.Problem("resource_changed", "视频原件已变化，请重新导入", 409)
    reference = _reference(attachment, duration)
    reference.update(id=attachment["id"], run=run_id, attachment=True)
    return Msg("user", [part(reference)])


def deferred_read(ident, attachment, path, query):
    if attachment["bytes"] > _NATIVE_VIDEO_MAX_BYTES:
        return None
    interval = video_frames._range(query)
    start, end = interval["start_seconds"], interval["end_seconds"]
    if start == end:
        return None
    result = video_frames.read(ident, attachment, path)
    duration = _duration(result["durationSeconds"])
    if duration is None:
        return None
    if end > duration + 0.001:
        raise W.Problem("video_range_outside", "请求时间超出视频时长（%.3f 秒）" % duration, 409)
    reference = dict(_reference(attachment, duration), **interval)
    # Keep the tool receipt tied to the requested time range. Delivery is
    # separate and can only be confirmed by the provider request path.
    result["source"]["locator"] = f"{start}–{end} s"
    result.pop("notice", None)
    return dict(result, readKind="video_reference", summary="定位视频片段", _modot_video=reference)


def _authorized_path(ident, reference):
    source = reference["source"]
    _, _, attachment, root = projects._read_scope(ident, source["resourceId"])
    if (
        attachment.get("kind") != "attachment"
        or attachment.get("mime") not in video_frames.FORMAT_BY_MIME
        or attachment.get("mime") != reference["mime"]
        or attachment.get("hash") != source["originalHash"]
        or attachment.get("bytes") != reference["bytes"]
    ):
        raise W.Problem("resource_denied", "此视频已不在当前读取范围", 403)
    candidate = W.file_path({"path": str(root)}, attachment["file"])
    if candidate != root / attachment["file"]:
        raise W.Problem("attachment_file_mismatch", "此附件引用仅允许读取原文件", 403)
    from . import baseline

    if baseline.hit("read", candidate, scoped_app_resource=True):
        raise W.Problem("protected_resource", "该资料命中系统读取保护规则，请由用户提供必要内容", 403)
    return attachment, candidate


def authorize(ident, reference):
    attachment, _ = _authorized_path(ident, reference)
    return attachment


def resolve(ident, reference):
    from . import attachment_references, parser_process

    attachment, candidate = _authorized_path(ident, reference)
    size = attachment["bytes"]
    local_reference = attachment_references.is_reference(attachment)
    try:
        source = (parser_process.open_attachment(attachment) if local_reference
                  else io_path(candidate).open("rb"))
        with source as stream:
            data = stream.read(size + 1)
    except OSError as error:
        raise W.Problem("resource_changed", "视频原件无法读取，请重新导入", 409) from error
    if len(data) != size or (not local_reference and W.digest(data) != attachment["hash"]):
        raise W.Problem("resource_changed", "视频原件已变化，请重新导入", 409)
    authorize(ident, reference)
    return data


def frames(ident, reference):
    attachment, candidate = _authorized_path(ident, reference)
    interval = {
        key: reference[key]
        for key in ("start_seconds", "end_seconds", "frame_count")
        if key in reference
    }
    return video_frames.read(ident, attachment, candidate, interval or None)


def estimated_tokens(reference):
    """Reserve for default sampling with room for the audio track and timestamps."""
    start = reference.get("start_seconds", 0)
    end = reference.get("end_seconds", reference["duration_seconds"])
    return math.ceil(max(1, end - start)) * 320 + 1024


def summary_content(content):
    """An auxiliary summary can cite the local video without replaying it."""
    if not isinstance(content, list):
        return content
    result = []
    for block in content:
        reference = marker(block)
        if reference is None:
            result.append(block)
            continue
        locator = "指定片段" if "start_seconds" in reference else "整段"
        result.append(dict(type="text", text=f"（历史资料：视频「{reference['name']}」，{locator}）"))
    return result
