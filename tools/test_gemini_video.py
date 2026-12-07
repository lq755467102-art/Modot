"""Gemini's private Files and native model requests, with no live credentials."""

from email.message import Message
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from loop import gemini_video
from loop.provider import ProviderError, assistant_tool_calls, stream_reply


ORIGIN = "https://generativelanguage.googleapis.com"
MODEL = "gemini-3.5-flash-lite"
NAME = "files/video-fixture"
URI = f"{ORIGIN}/v1beta/{NAME}"
FIXTURES = Path(__file__).parent / "fixtures" / "video-attachments"


class FilesFixture:
    def __init__(self, mime, upload_url=f"{ORIGIN}/upload/v1beta/files?upload_id=fixture"):
        self.mime = mime
        self.upload_url = upload_url
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append(request)
        command = request.get_header("X-goog-upload-command")
        headers = Message()
        if command == "start":
            headers["X-Goog-Upload-URL"] = self.upload_url
            data = {}
        elif command == "upload, finalize":
            data = {"file": {"name": NAME, "state": "PROCESSING"}}
        elif request.get_method() == "GET" and request.full_url == URI:
            data = {"name": NAME, "state": "ACTIVE", "uri": URI, "mimeType": self.mime}
        elif request.get_method() == "DELETE" and request.full_url == URI:
            data = {}
        else:
            raise AssertionError("Unexpected private file request")
        response = BytesIO(json.dumps(data).encode("utf8"))
        response.headers = headers
        return response


def chunk(*parts, finish=None, usage=None):
    frame = {"candidates": [{"content": {"role": "model", "parts": list(parts)}}]}
    if finish:
        frame["candidates"][0]["finishReason"] = finish
    if usage:
        frame["usageMetadata"] = usage
    return b"data: " + json.dumps(frame).encode("utf8") + b"\n"


class GeminiVideoTests(unittest.TestCase):
    def provider(self, **overrides):
        settings = {"base_url": ORIGIN + "/v1beta/openai", "model": MODEL,
                    "api_key": "test-only-value", "proxy": "", "timeout": 5}
        return SimpleNamespace(**(settings | overrides))

    def body(self, mime="video/mp4", **overrides):
        media = {"type": "modot_video", "modot_video": {
            "id": "video-1", "mime": mime, "start_seconds": 0.625, "end_seconds": 1.75,
        }}
        return {
            "model": MODEL,
            "stream": True,
            "max_tokens": 128000,
            "messages": [
                {"role": "system", "content": "Work in the selected session."},
                {"role": "user", "content": [{"type": "text", "text": "What changes in this clip?"}, media]},
            ],
        } | overrides

    def files(self, mime, **kwargs):
        transport = FilesFixture(mime, **kwargs)
        opener = patch.object(gemini_video.netpath, "opener", return_value=transport)
        opener.start()
        self.addCleanup(opener.stop)
        delay = patch.object(gemini_video.time, "sleep")
        delay.start()
        self.addCleanup(delay.stop)
        return transport

    def test_private_video_wire_and_cleanup(self):
        for extension in ("mp4", "webm"):
            with self.subTest(extension=extension):
                mime = f"video/{extension}"
                transport = self.files(mime)
                original = (FIXTURES / f"blue-red.{extension}").read_bytes()
                read = Mock(return_value=original)
                authorize = Mock()
                with gemini_video.open_request(self.provider(), self.body(mime), read,
                                               authorize=authorize) as request:
                    self.assertEqual(request.full_url, f"{ORIGIN}/v1beta/models/{MODEL}:streamGenerateContent?alt=sse")
                    self.assertEqual(request._gemini_video_ids, {"video-1"})
                    wire = json.loads(request.data)
                    self.assertEqual(wire["contents"], [
                        {"role": "user", "parts": [
                            {"text": "What changes in this clip?"},
                            {"fileData": {"fileUri": URI, "mimeType": mime}, "videoMetadata": {
                                "startOffset": "0.625s", "endOffset": "1.75s", "contentLayers": ["FRAMES"],
                            }},
                        ]},
                    ])
                    self.assertEqual(wire["generationConfig"]["maxOutputTokens"], 65536)
                    self.assertEqual([req.get_method() for req in transport.requests], ["POST", "POST", "GET"])
                start, finalize, poll, cleanup = transport.requests
                self.assertEqual([req.get_method() for req in (start, finalize, poll, cleanup)],
                                 ["POST", "POST", "GET", "DELETE"])
                self.assertEqual(urlsplit(start.full_url).path, "/upload/v1beta/files")
                self.assertEqual(start.get_header("X-goog-upload-header-content-length"), str(len(original)))
                self.assertEqual(start.get_header("X-goog-upload-header-content-type"), mime)
                self.assertEqual(finalize.data, original)
                self.assertIsNone(finalize.get_header("X-goog-api-key"))
                self.assertEqual(finalize.get_header("X-goog-upload-offset"), "0")
                self.assertEqual(poll.full_url, URI)
                self.assertEqual(cleanup.full_url, URI)
                self.assertEqual(request._gemini_file_cleanup_failures, 0)
                read.assert_called_once()
                self.assertEqual(authorize.call_count, 2)

    def test_revoke_before_bytes_or_during_processing(self):
        for checks, methods in [
            ([PermissionError("revoked")], ["POST"]),
            ([None, PermissionError("revoked")], ["POST", "POST", "GET", "DELETE"]),
        ]:
            with self.subTest(methods=methods):
                transport = self.files("video/mp4")
                with self.assertRaisesRegex(PermissionError, "revoked"):
                    with gemini_video.open_request(self.provider(), self.body(), lambda _: b"video",
                                                   authorize=Mock(side_effect=checks)):
                        self.fail("Revoked media must not reach model dispatch")
                self.assertEqual([request.get_method() for request in transport.requests], methods)
                if methods == ["POST"]:
                    self.assertNotEqual(transport.requests[0].data, b"video")
                if "DELETE" in methods:
                    self.assertEqual(transport.requests[-1].full_url, URI)

    def test_validate_endpoint_model_and_callback_before_transfer(self):
        transport = self.files("video/mp4", upload_url="https://other.invalid/upload")
        read = Mock(return_value=b"video")
        for provider in (self.provider(base_url="https://other.invalid/v1"),
                         self.provider(model="gemini-3.5-transcribe")):
            with self.assertRaises(ProviderError) as raised:
                with gemini_video.open_request(provider, self.body(model=provider.model), read):
                    self.fail("Unsupported connection must not open the native request")
            self.assertEqual(raised.exception.kind, "video_input")
        read.assert_not_called()
        self.assertEqual(transport.requests, [])
        with self.assertRaises(ProviderError):
            with gemini_video.open_request(self.provider(), self.body(), read):
                self.fail("Unverified resumable URL must not receive original bytes")
        self.assertEqual(len(transport.requests), 1)

    def test_streamed_parallel_calls_and_signatures_replay(self):
        first = {"functionCall": {"id": "call_1", "name": "locate", "args": {"needle": "red"}},
                 "thoughtSignature": "opaque-signature"}
        second = {"functionCall": {"id": "call_2", "name": "locate", "args": {"needle": "blue"}}}
        lines = [chunk({"text": "Inspecting", "thought": True}), chunk(first, second),
                 chunk(finish="STOP", usage={
                     "promptTokenCount": 200, "candidatesTokenCount": 13,
                     "thoughtsTokenCount": 4, "totalTokenCount": 217,
                 })]
        reply = stream_reply(gemini_video.normalize_stream(lines, model=MODEL), strict=True)
        self.assertEqual(reply.reasoning, "Inspecting")
        self.assertEqual(reply.finish_reason, "tool_calls")
        self.assertEqual(reply.usage["completion_tokens"], 17)
        self.assertEqual([call["args"] for call in reply.tool_calls], [{"needle": "red"}, {"needle": "blue"}])
        calls = assistant_tool_calls(reply.tool_calls)
        self.assertEqual(calls[0]["extra_content"]["google"]["thought_signature"], "opaque-signature")
        self.assertNotIn("extra_content", calls[1])
        self.files("video/mp4")
        body = self.body(stream=False, tools=[{"function": {"name": "locate", "parameters": {"type": "object"}}}])
        body["messages"] += [
            {"role": "assistant", "content": "", "tool_calls": calls},
            {"role": "tool", "tool_call_id": "call_1", "content": '{"found":true}'},
            {"role": "tool", "tool_call_id": "call_2", "content": '{"found":false}'},
        ]
        with gemini_video.open_request(self.provider(), body, lambda _: b"video") as request:
            self.assertEqual(request.full_url, f"{ORIGIN}/v1beta/models/{MODEL}:generateContent")
            native = json.loads(request.data)
        self.assertEqual(native["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"], {"type": "object"})
        _, model, results = native["contents"]
        self.assertEqual(model["parts"], [first, second])
        self.assertEqual(results["parts"], [
            {"functionResponse": {"name": "locate", "id": "call_1", "response": {"found": True}}},
            {"functionResponse": {"name": "locate", "id": "call_2", "response": {"found": False}}},
        ])

    def test_native_thinking_uses_model_specific_wire_settings(self):
        cases = [
            (MODEL, "low", {"thinkingLevel": "LOW"}, {"thinkingLevel": "LOW"}),
            ("gemini-4-hydrogen", "xhigh", {"thinkingLevel": "XHIGH"}, {"thinkingLevel": "XHIGH"}),
            ("gemini-2.5-flash-lite", "medium", {"thinkingBudget": 8192}, {"thinkingBudget": 8192}),
            ("gemini-2.5-flash-lite", "none", {"thinkingBudget": 0}, {"thinkingBudget": 0}),
            ("gemini-4-hydrogen", "none", None, {}),
        ]
        for model, effort, expected, snapshot in cases:
            with self.subTest(model=model, effort=effort):
                opener = FilesFixture("video/mp4")
                with patch.object(gemini_video.netpath, "opener", return_value=opener),                      patch.object(gemini_video.time, "sleep"):
                    with gemini_video.open_request(
                        self.provider(model=model),
                        self.body(model=model, reasoning_effort=effort),
                        lambda _: b"fixture",
                    ) as req:
                        body = json.loads(req.data)
                        self.assertEqual(body["generationConfig"].get("thinkingConfig"), expected)
                        self.assertEqual(req._model_request_parameters, {
                            "protocol": "gemini_generate_content", "maxOutputTokens": 65536, **snapshot,
                        })

    def test_incomplete_stream_and_unsupported_media_are_distinct(self):
        partial = {"functionCall": {"id": "partial", "name": "locate", "willContinue": True}}
        for lines in ([chunk(partial, finish="STOP")], [chunk({"text": "incomplete"})]):
            with self.subTest(lines=lines), self.assertRaises(ProviderError) as raised:
                stream_reply(gemini_video.normalize_stream(lines), strict=True)
            self.assertEqual(raised.exception.kind, "incomplete_stream")
        detail = {"message": f"Invalid videoMetadata start_offset for {URI}"}
        with self.assertRaises(ProviderError) as unsupported:
            gemini_video.normalize_response({"error": detail})
        self.assertEqual(unsupported.exception.kind, "video_input")
        self.assertNotIn(URI, str(unsupported.exception))
        self.assertIsNone(gemini_video.video_failure({"message": "Invalid API key"}, 401))


if __name__ == "__main__":
    unittest.main()
