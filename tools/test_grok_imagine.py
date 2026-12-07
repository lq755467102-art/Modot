"""Exercise Grok Imagine's wire format without sending a request to an account."""

from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch
from urllib.error import HTTPError

from loop import grok_imagine as G


BASE = "https://api.x.ai/v1"
REGIONAL = "https://us.api.x.ai/v1"
KEY = "fixture-grok-key"
CDN = "https://vidgen.x.ai/bucket/video.mp4?signed=fixture"
VIDEO = (Path(__file__).parent / "fixtures" / "video-attachments" / "blue-red.mp4").read_bytes()


class Response(BytesIO):
    status = 200

    def __init__(self, data, headers=None):
        super().__init__(json.dumps(data).encode() if isinstance(data, dict) else data)
        self.headers = headers or {}


class GrokImagineTests(TestCase):
    def setUp(self):
        patcher = patch.object(G.netpath, "opener")
        self.opener = patcher.start()
        self.addCleanup(patcher.stop)
        self.request = self.opener.return_value.open
        self.conn = G.Connection(BASE, KEY)

    def test_official_binding_prefers_configured_run_and_has_no_stale_fallback(self):
        default = {"base_url": BASE, "api_key": KEY, "capabilityDiscovery": True}
        other = {"base_url": REGIONAL, "api_key": "second-fixture", "model": "grok"}
        delegate = SimpleNamespace(**other)
        with patch.object(G.models, "resolve", return_value=default), \
                patch.object(G.models, "load", return_value={"profiles": [other]}):
            self.assertEqual(G.connection(), self.conn)
            chosen = G.connection(selected=delegate)
            self.assertEqual(chosen.base_url, REGIONAL)
            self.assertEqual(G.connection(binding=chosen.identity), chosen)
            self.assertNotIn(KEY, repr(self.conn))
        with patch.object(G.models, "resolve", return_value=default), \
                patch.object(G.models, "load", return_value={"profiles": []}):
            with self.assertRaisesRegex(G.ImagineError, "连接已变化") as failure:
                G.connection(binding=chosen.identity, selected=delegate)
            self.assertEqual(failure.exception.code, "grok_connection_changed")

    def test_alternate_provider_and_ambiguous_accounts(self):
        fallback = {"base_url": BASE, "api_key": KEY}
        duplicate = {**fallback, "base_url": BASE + "/", "model": "another"}
        ignored = {"base_url": "https://api.x.ai.example.org/v1", "api_key": KEY}
        inherited = {"base_url": BASE, "api_key": "foreign-fixture", "capabilityDiscovery": False}
        with patch.object(G.models, "resolve", return_value=inherited), \
                patch.object(G.models, "load", return_value={"profiles": [fallback, duplicate, ignored]}) as profiles:
            self.assertEqual(G.connection(), self.conn)
            profiles.return_value["profiles"].append({**fallback, "api_key": "second-fixture"})
            with self.assertRaises(G.ImagineError) as failure:
                G.connection()
            self.assertEqual(failure.exception.code, "grok_connection_ambiguous")
        self.opener.assert_not_called()

    def test_image_contract_decodes_bytes_and_mime(self):
        samples = ((b"\xff\xd8\xfffixture", "image/jpeg"), (b"\x89PNG\r\n\x1a\nfixture", "image/png"))
        self.request.side_effect = [
            Response({"data": [{"b64_json": b64encode(data).decode(), "respect_moderation": True}]})
            for data, _ in samples
        ]
        for sample in samples:
            self.assertEqual(G.generate_image(self.conn, "画一只企鹅", aspect_ratio="9:19.5"), sample)
        request = self.request.call_args.args[0]
        self.assertEqual(request.full_url, BASE + "/images/generations")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {KEY}")
        self.assertEqual(json.loads(request.data), {
            "model": G.IMAGE_MODEL, "prompt": "画一只企鹅", "aspect_ratio": "9:19.5",
            "n": 1, "response_format": "b64_json",
        })

    def test_video_protocol_submits_once_and_polls(self):
        self.request.side_effect = [
            Response({"request_id": "one-video"}),
            Response({"status": "pending"}),
            Response({"status": "done", "video": {"url": CDN, "duration": 1,
                                                  "respect_moderation": True, "extra": "ignored"}}),
            Response({"status": "failed", "message": "private provider detail"}),
        ]
        with self.assertRaises(G.ImagineError):
            G.submit_video(self.conn, "a ping", duration=True)
        self.request.assert_not_called()
        remote = G.submit_video(self.conn, "一只企鹅跑步", duration=1, aspect_ratio="16:9",
                                resolution="480p", generate_audio=False)
        self.assertEqual(remote, "one-video")
        self.assertEqual(G.poll_video(self.conn, remote), {"status": "pending"})
        self.assertEqual(G.poll_video(self.conn, remote), {"status": "done", "url": CDN, "duration": 1})
        self.assertEqual(G.poll_video(self.conn, remote), {"status": "failed"})
        submit, *polls = (call.args[0] for call in self.request.call_args_list)
        self.assertEqual(submit.full_url, BASE + "/videos/generations")
        self.assertEqual(submit.get_method(), "POST")
        self.assertEqual(json.loads(submit.data), {
            "model": G.VIDEO_MODEL, "prompt": "一只企鹅跑步", "duration": 1,
            "aspect_ratio": "16:9", "resolution": "480p", "generate_audio": False,
        })
        self.assertTrue(all(poll.get_method() == "GET" and poll.full_url == BASE + "/videos/" + remote
                            for poll in polls))

    def test_video_download_is_scoped_streamed_and_unauthenticated(self):
        for untrusted in ("http://vidgen.x.ai/video.mp4", "https://vidgen.x.ai.bad.test/video.mp4",
                          "https://@vidgen.x.ai/video.mp4", "https://vidgen.x.ai:8080/video.mp4"):
            with self.subTest(url=untrusted), self.assertRaises(G.ImagineError) as failure:
                G.download_video(untrusted, BytesIO())
            self.assertEqual(failure.exception.code, "grok_unsafe_media_url")
        self.request.assert_not_called()
        self.request.return_value = Response(VIDEO, {"Content-Length": str(len(VIDEO))})
        target = BytesIO()
        self.assertEqual(G.download_video(CDN, target, max_bytes=len(VIDEO)), len(VIDEO))
        self.assertEqual(target.getvalue(), VIDEO)
        request = self.request.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.get_header("Authorization"))
        redirect_handler, = self.opener.call_args.kwargs["handlers"]
        self.assertIsNone(redirect_handler.redirect_request(None, None, 302, "", {}, "https://bad.test"))

    def test_download_rejects_oversize_cancelled_or_incomplete_video(self):
        requests = [
            (Response(VIDEO, {"Content-Length": str(len(VIDEO))}), {"max_bytes": len(VIDEO) - 1},
             "grok_media_too_large"),
            (Response(VIDEO), {"max_bytes": len(VIDEO) - 1}, "grok_media_too_large"),
            (Response(VIDEO, {"Content-Length": str(len(VIDEO) + 1)}), {}, "grok_network"),
            (Response(b"<html>error</html>"), {}, "grok_invalid_response"),
        ]
        for response, options, code in requests:
            self.request.return_value = response
            with self.subTest(code=code), self.assertRaises(G.ImagineError) as failure:
                G.download_video(CDN, BytesIO(), **options)
            self.assertEqual(failure.exception.code, code)
        self.request.reset_mock()
        with self.assertRaises(G.ImagineError) as failure:
            G.download_video(CDN, BytesIO(), cancelled=lambda: True)
        self.assertEqual(failure.exception.code, "grok_cancelled")
        self.request.assert_not_called()

    def test_errors_hide_provider_details_and_never_offer_post_retry(self):
        self.request.side_effect = [HTTPError(CDN, code, KEY, {}, BytesIO(KEY.encode()))
                                    for code in (503, 503, 403)]
        for action, expected, retryable in (
            (lambda: G.submit_video(self.conn, "one video"), "grok_server", False),
            (lambda: G.poll_video(self.conn, "job-id"), "grok_server", True),
            (lambda: G.generate_image(self.conn, "one image"), "grok_auth", False),
        ):
            with self.assertRaises(G.ImagineError) as failure:
                action()
            self.assertEqual(failure.exception.code, expected)
            self.assertEqual(failure.exception.retryable, retryable)
            self.assertNotIn(KEY, str(failure.exception))
            self.assertNotIn(CDN, str(failure.exception))
        self.assertEqual(self.request.call_count, 3)


if __name__ == "__main__":
    main()
