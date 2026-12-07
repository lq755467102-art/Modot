"""Official Grok Imagine REST calls using a configured xAI connection."""

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.client import HTTPException
import json
import math
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import model_capabilities, models, netpath


IMAGE_MODEL = "grok-imagine-image-2.0"
VIDEO_MODEL = "grok-imagine-video-1.5"
IMAGE_ASPECT_RATIOS = (
    "auto", "1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3",
    "2:1", "1:2", "19.5:9", "9:19.5", "20:9", "9:20", "21:9", "5:2",
)
VIDEO_ASPECT_RATIOS = ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "5:2")
VIDEO_RESOLUTIONS = ("480p", "720p", "1080p")
_VIDEO_HOSTS = frozenset({"vidgen.x.ai", "files-cdn.x.ai"})
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_CHUNK_SIZE = 256 * 1024


class ImagineError(RuntimeError):
    """A safe error for receipts. Provider messages may contain private URLs."""

    def __init__(self, code, message, *, status=None, retryable=False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str = field(repr=False)

    @property
    def identity(self):
        return model_capabilities.binding({"base_url": self.base_url, "api_key": self.api_key})


def _url_text(value):
    return isinstance(value, str) and value.isascii() and not any(
        ord(ch) <= 32 or ord(ch) == 127 or ch == "\\" for ch in value)


def _as_connection(base, key):
    if not isinstance(key, str) or not key or not key.isascii() or not key.isprintable():
        return None
    if not _url_text(base) or model_capabilities.family(base) != "grok":
        return None
    url = urlsplit(base)
    if url.username is None and url.password is None:
        return Connection(f"https://{url.hostname}/v1", key)
    return None


def _configured_connection(route):
    if isinstance(route, Mapping):
        return _as_connection(route.get("base_url"), route.get("api_key"))
    return _as_connection(getattr(route, "base_url", None), getattr(route, "api_key", None))


def connection(binding=None, *, selected=None):
    """Resolve an official xAI connection, prioritizing the configured run selection."""
    main = models.resolve("main")
    active = _configured_connection(main) if main.get("capabilityDiscovery") else None
    preferred = _configured_connection(selected)
    if active and (binding == active.identity or
                   (binding is None and (preferred is None or preferred == active))):
        return active

    candidates = {}
    for profile in models.load()["profiles"]:
        if configured := _configured_connection(profile):
            candidates.setdefault(configured.identity, configured)
    if binding is not None:
        if configured := candidates.get(binding):
            return configured
        raise ImagineError("grok_connection_changed", "这项生成任务的 Grok 连接已变化，请恢复原连接后再查看。")
    if preferred and preferred.identity in candidates:
        return candidates[preferred.identity]
    if active:
        return active
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    if candidates:
        raise ImagineError("grok_connection_ambiguous", "有多个 Grok 连接，请先在模型菜单选中本次要用的连接。")
    raise ImagineError("grok_unconfigured", "请先在模型设置中添加官方 Grok 连接。")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_error(error, *, download=False, retryable=True):
    status = error.code
    error.close()
    if download and status in (403, 404, 410):
        return ImagineError("grok_media_unavailable", "Grok 视频链接不可用或已过期。", status=status)
    if status in (401, 403):
        return ImagineError("grok_auth", "Grok 连接无权调用这个生成接口，请核对 Key 和模型权限。", status=status)
    if status == 402:
        return ImagineError("grok_balance", "Grok 账户额度不足。", status=status)
    if status == 429:
        return ImagineError("grok_rate_limited", "Grok 生成接口当前限流。", status=status, retryable=retryable)
    if status >= 500:
        return ImagineError("grok_server", f"Grok 服务暂时不可用（HTTP {status}）。", status=status, retryable=retryable)
    message = "Grok 视频原件下载失败" if download else "Grok 拒绝了本次生成请求"
    return ImagineError("grok_http", f"{message}（HTTP {status}）。", status=status)


def _network_error(*, retryable):
    return ImagineError("grok_network", "连接 Grok 时网络中断或超时，请检查当前网络。", retryable=retryable)


def _invalid_response():
    return ImagineError("grok_invalid_response", "Grok 返回的数据缺失或格式无效。")


def _api(conn, path, payload=None):
    from . import network_activity

    if _configured_connection(conn) != conn:
        raise ImagineError("grok_unconfigured", "生成服务只接受已配置的官方 Grok 连接。")
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(conn.base_url + path, data=data, method="GET" if data is None else "POST")
    request.add_header("Accept", "application/json")
    request.add_unredirected_header("Authorization", f"Bearer {conn.api_key}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with network_activity.observe("grok-imagine", urlsplit(conn.base_url).hostname, request.get_method()) as observed:
            with netpath.opener(handlers=(_NoRedirect(),)).open(request, timeout=120 if data else 30) as response:
                observed("response", httpStatus=response.status)
                result = json.load(response)
    except urllib.error.HTTPError as error:
        # POST can charge even if its receipt doesn't make it back. Only replay reads.
        raise _http_error(error, retryable=data is None) from None
    except (OSError, HTTPException):
        raise _network_error(retryable=data is None) from None
    except (ValueError, RecursionError):
        raise _invalid_response() from None
    if not isinstance(result, dict):
        raise _invalid_response()
    return result


def _prompt(value):
    if not isinstance(value, str) or not value.strip():
        raise ImagineError("grok_invalid_prompt", "请提供非空的生成提示词。")
    return value


def _optional_choice(payload, field_name, value, choices):
    if value is not None:
        if value not in choices:
            raise ImagineError("grok_invalid_option", f"Grok 不支持所选的 {field_name}。")
        payload[field_name] = value


def image_payload(prompt, *, aspect_ratio=None):
    payload = {"model": IMAGE_MODEL, "prompt": _prompt(prompt), "n": 1, "response_format": "b64_json"}
    _optional_choice(payload, "aspect_ratio", aspect_ratio, IMAGE_ASPECT_RATIOS)
    return payload


def generate_image(conn, prompt, *, aspect_ratio=None):
    """Generate one JPEG or PNG and return the original bytes and MIME type."""
    response = _api(conn, "/images/generations", image_payload(prompt, aspect_ratio=aspect_ratio))
    try:
        entry = response["data"][0]
        if entry.get("respect_moderation") is False:
            raise ImagineError("grok_generation_failed", "Grok 未交付通过检查的生成图片。")
        data = base64.b64decode(entry["b64_json"], validate=True)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        raise _invalid_response() from None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "image/jpeg"
    raise _invalid_response()


def video_payload(prompt, *, duration=None, aspect_ratio=None, resolution=None, generate_audio=None):
    """Validate options before asking permission or persisting a job."""
    payload = {"model": VIDEO_MODEL, "prompt": _prompt(prompt)}
    if duration is not None:
        if type(duration) is not int or not 1 <= duration <= 15:
            raise ImagineError("grok_invalid_option", "Grok 视频时长须为 1 至 15 秒的整数。")
        payload["duration"] = duration
    _optional_choice(payload, "aspect_ratio", aspect_ratio, VIDEO_ASPECT_RATIOS)
    _optional_choice(payload, "resolution", resolution, VIDEO_RESOLUTIONS)
    if generate_audio is not None:
        if type(generate_audio) is not bool:
            raise ImagineError("grok_invalid_option", "Grok 视频的音频选项须为布尔值。")
        payload["generate_audio"] = generate_audio
    return payload


def submit_video(conn, prompt, *, duration=None, aspect_ratio=None, resolution=None, generate_audio=None):
    """Submit once. The caller persists the returned ID before polling."""
    payload = video_payload(prompt, duration=duration, aspect_ratio=aspect_ratio,
                            resolution=resolution, generate_audio=generate_audio)
    ident = _api(conn, "/videos/generations", payload).get("request_id")
    if not isinstance(ident, str) or not _REQUEST_ID.fullmatch(ident):
        raise _invalid_response()
    return ident


def _video_url(value):
    try:
        if _url_text(value):
            url = urlsplit(value)
            if (url.scheme == "https" and url.hostname in _VIDEO_HOSTS and url.port in (None, 443)
                    and url.username is None and url.password is None and not url.fragment
                    and url.path.startswith("/")):
                return value
    except ValueError:
        pass
    raise ImagineError("grok_unsafe_media_url", "Grok 未返回可核对的官方视频下载地址。")


def poll_video(conn, request_id):
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise _invalid_response()
    response = _api(conn, f"/videos/{request_id}")
    status = response.get("status")
    if status in ("pending", "failed", "expired"):
        return {"status": status}
    if status != "done":
        raise _invalid_response()
    video = response.get("video")
    if not isinstance(video, dict):
        raise _invalid_response()
    if video.get("respect_moderation") is False:
        return {"status": "failed"}
    result = {"status": "done", "url": _video_url(video.get("url"))}
    duration = video.get("duration")
    if type(duration) in (int, float) and 0 < duration < math.inf:
        result["duration"] = duration
    return result


def _download_chunk(response):
    try:
        return response.read(_CHUNK_SIZE)
    except (OSError, HTTPException):
        raise _network_error(retryable=True) from None


def download_video(url, output_file, *, cancelled=None, max_bytes=None):
    """Stream an MP4 to an owned binary file, with no API authorization header."""
    from . import network_activity

    request = urllib.request.Request(_video_url(url))
    _check_download(cancelled, max_bytes, 0)
    with network_activity.observe("grok-imagine", urlsplit(url).hostname, "GET") as observed:
        try:
            response = netpath.opener(handlers=(_NoRedirect(),)).open(request, timeout=60)
        except urllib.error.HTTPError as error:
            raise _http_error(error, download=True) from None
        except (OSError, HTTPException):
            raise _network_error(retryable=True) from None
        with response:
            observed("response", httpStatus=response.status)
            content_length = response.headers.get("Content-Length")
            expected = None
            if content_length is not None:
                if not re.fullmatch(r"[0-9]{1,20}", content_length):
                    raise _invalid_response()
                expected = int(content_length)
                _check_download(cancelled, max_bytes, expected)
            chunk = _download_chunk(response)
            if chunk[4:8] != b"ftyp":
                raise _invalid_response()

            size = 0
            while chunk:
                size += len(chunk)
                _check_download(cancelled, max_bytes, size)
                output_file.write(chunk)
                chunk = _download_chunk(response)
            if expected is not None and size != expected:
                raise _network_error(retryable=True)
            observed("received", bytesReceived=size)
            return size


def _check_download(cancelled, max_bytes, size):
    if cancelled and cancelled():
        raise ImagineError("grok_cancelled", "本机已停止获取 Grok 视频。")
    if max_bytes is not None and size > max_bytes:
        raise ImagineError("grok_media_too_large", "Grok 视频超过会话成果剩余容量。")
