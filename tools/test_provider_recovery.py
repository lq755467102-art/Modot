"""Actual HTTP failure injection through the production response boundary."""
import json
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote
from unittest.mock import patch
from loop.provider import OpenAICompatProvider, Msg, ProviderError, Interrupted, FallbackProvider

OK = b'data: {"choices":[{"delta":{"content":"recovered"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


class RecoveryTests(unittest.TestCase):
    def fixture(self, responses, retries=1):
        observed=[]
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                observed.append(self.rfile.read(int(self.headers.get('Content-Length',0))))
                code, body = responses[min(len(observed)-1,len(responses)-1)]
                if code is None:
                    self.close_connection = True
                    return
                self.send_response(code)
                self.send_header('Content-Type','text/event-stream')
                if callable(body):
                    self.end_headers()
                    body(self)
                    return
                self.send_header('Content-Length',str(len(body)))
                self.end_headers(); self.wfile.write(body)
            def log_message(self,*args): pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        t=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True);t.start()
        self.addCleanup(lambda: (server.shutdown(),server.server_close(),t.join()))
        pv=object.__new__(OpenAICompatProvider)
        pv.base_url='http://127.0.0.1:%d'%server.server_port
        pv.model='fixture'
        pv.api_key='fixture'
        pv._opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        pv.timeout=2;pv.retries=retries;pv.recovery_seconds=2;pv.proxy='offline'
        pv._body=lambda *a,**kw: dict(messages=[dict(role='user',content='fixture')])
        pv._request=lambda body: urllib.request.Request('http://127.0.0.1:%d/'%server.server_port,data=json.dumps(body).encode())
        cm=patch('loop.context_manager.prepare',side_effect=lambda p,b,s:b);cm.start();self.addCleanup(cm.stop)
        delay=patch('loop.provider.backoff',return_value=.01);delay.start();self.addCleanup(delay.stop)
        return pv,observed

    def test_empty_embedded_error_truncation_and_503_recover(self):
        for first in ((200,b''),(200,b'data: {"error":{"type":"server_error"}}\n\n'),
                      (200,b'data: {"choices":['),(503,b'busy')):
            with self.subTest(first=first):
                pv,seen=self.fixture([first,(200,OK)])
                self.assertEqual(pv.chat_stream([Msg('user','fixture')],[]).text,'recovered')
                self.assertEqual(len(seen),2); self.assertEqual(seen[0],seen[1])

    def test_sse_request_deadline_closes_heartbeat_stream_without_replaying(self):
        disconnected = threading.Event()

        def unfinished(response):
            response.wfile.write(b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n')
            until = time.monotonic() + 1.25
            while time.monotonic() < until:
                try:
                    response.wfile.write(b": keep-alive\n\n")
                except OSError:
                    disconnected.set()
                    return
                time.sleep(.02)

        provider, seen = self.fixture([(200, unfinished), (200, OK)])
        with self.assertRaises(ProviderError) as caught:
            provider.chat_stream([Msg("user", "fixture")], [], request_timeout=.3)
        self.assertEqual(caught.exception.kind, "request_deadline")
        self.assertEqual(len(seen), 1)
        self.assertTrue(disconnected.wait(.5))
        self.assertEqual(provider.chat_stream([], []).text, "recovered")

    def test_partial_tool_not_returned_and_text_is_reset(self):
        body=b'data: {"choices":[{"delta":{"content":"partial","tool_calls":[{"index":0,"function":{"name":"write_file","arguments":"{bad"}}]}}]}\n\n'
        pv,seen=self.fixture([(200,body),(200,OK)])
        deltas=[]
        result=pv.chat_stream([],[],on_delta=lambda k,t:deltas.append((k,t)))
        self.assertEqual(result.tool_calls,[]); self.assertEqual(result.text,'recovered')
        self.assertIn(('interrupted',''),deltas);self.assertEqual(len(seen),2)

    def test_auth_no_retry_and_exhaustion_is_distinct(self):
        pv,seen=self.fixture([(401,b'invalid')])
        with self.assertRaises(ProviderError) as err: pv.chat_stream([],[])
        self.assertEqual(err.exception.kind,'auth');self.assertEqual(len(seen),1)
        pv,seen=self.fixture([(200,b'')])
        with self.assertRaises(ProviderError) as err: pv.chat_stream([],[])
        self.assertEqual(err.exception.kind,'recovery_exhausted');self.assertEqual(len(seen),2)

    def test_upstream_error_masks_the_sent_key_before_writing_recovery_receipts(self):
        from loop.context_inspection import request_owner
        from loop.session import Session

        key = "fixture%8/opaque+account"
        encoded_key = quote(key, safe="")
        header_token = "fixture-other-opaque-token"
        structured = json.dumps({"error": {
            "status": "RESOURCE_EXHAUSTED",
            "message": f"Quota denied for supplied key {key}. Retry later.",
        }}).encode()
        plaintext = f"Quota denied for {encoded_key}. Authorization: Bearer {header_token}; retry later.".encode()
        authorizations = []

        def reply(body):
            def send(handler):
                authorizations.append(handler.headers.get("Authorization") == "Bearer " + key)
                handler.wfile.write(body)
            return send

        for method in ("chat", "chat_stream"):
            with self.subTest(method=method):
                authorizations.clear()
                provider, seen = self.fixture([(429, reply(structured)), (429, reply(plaintext))])
                provider.api_key = key
                del provider._request  # Use the real request builder and Authorization header.
                with tempfile.TemporaryDirectory() as directory:
                    session = Session(directory)
                    with (request_owner(session, "executor"), patch("loop.context_inspection.capture", return_value=None),
                          self.assertRaises(ProviderError) as caught):
                        getattr(provider, method)([Msg("user", "fixture")], [])
                    events_text = session.events_path.read_text(encoding="utf8")
                self.assertEqual(len(seen), 2)
                self.assertEqual(authorizations, [True, True])
                self.assertEqual(caught.exception.kind, "recovery_exhausted")
                self.assertEqual(caught.exception.__cause__.status, 429)
                rows = [json.loads(line) for line in events_text.splitlines()]
                events = [row for row in rows if row["act"] == "provider_recovery"]
                self.assertEqual([(row["state"], row["httpStatus"]) for row in events],
                                 [("waiting", 429), ("exhausted", 429)])
                self.assertIn("RESOURCE_EXHAUSTED: Quota denied", events[0]["detail"])
                self.assertIn("Quota denied", events[1]["detail"])
                self.assertIn("retry later", str(caught.exception))
                output = events_text + str(caught.exception) + str(caught.exception.__cause__)
                for secret in (key, encoded_key, header_token):
                    self.assertNotIn(secret, output)

    def test_stop_during_backoff_starts_no_new_request(self):
        pv,seen=self.fixture([(503,b'busy'),(200,OK)])
        with self.assertRaises(Interrupted): pv.chat_stream([],[],should_stop=lambda: bool(seen))
        self.assertEqual(len(seen),1)

    def test_owned_dialogue_reconnects_after_original_attempt_budget(self):
        from loop.context_inspection import request_owner
        from loop.session import Session

        pv, seen = self.fixture([(None, b'')] * 4 + [(200, OK)], retries=2)
        pv.wait_for_network = True
        with tempfile.TemporaryDirectory() as directory:
            session = Session(directory)
            with request_owner(session, 'executor'):
                reply = pv.chat_stream([Msg('user', 'keep this request')], [], should_stop=lambda: False)
            rows = [json.loads(line) for line in session.events_path.read_text(encoding='utf8').splitlines()]
        self.assertEqual(reply.text, 'recovered')
        self.assertEqual(reply.recovered_transport['retries'], 4)
        self.assertEqual(len(seen), 5)
        self.assertEqual(len(set(seen)), 1)
        self.assertEqual([row['state'] for row in rows if row['act'] == 'provider_recovery'],
                         ['waiting'] * 4 + ['recovered'])

    def test_offline_backoff_yields_to_user_followup(self):
        from loop.context_inspection import request_owner
        from loop.control import request_stop
        from loop.session import Session

        pv, seen = self.fixture([(None, b''), (200, OK)], retries=0)
        pv.wait_for_network = True
        with tempfile.TemporaryDirectory() as directory:
            session = Session(directory)

            def follow_up(event):
                if event.get('state') == 'waiting':
                    request_stop(session.dir, after_turn=True)

            session.on_event = follow_up
            with request_owner(session, 'executor'), self.assertRaises(Interrupted):
                pv.chat_stream([], [], should_stop=lambda: False)
        self.assertEqual(len(seen), 1)

    def test_fallback_wrapper_returns_reply_not_generator(self):
        pv,seen=self.fixture([(200,OK)])
        self.assertEqual(FallbackProvider([pv],quiet=True).chat_stream([],[]).text,'recovered')

    def test_nonstream_empty_and_bad_tool_args_recover(self):
        complete=json.dumps({'choices':[{'message':{'content':'recovered'},'finish_reason':'stop'}]}).encode()
        for broken in (b'{}',b'{broken',json.dumps({'choices':[{'message':{'tool_calls':[{'function':{'name':'edit','arguments':'{bad'}}]}}]}).encode()):
            pv,seen=self.fixture([(200,broken),(200,complete)])
            self.assertEqual(pv.chat([],[]).text,'recovered')
            self.assertEqual(len(seen),2)

    def test_recovery_deadline_and_balance_are_not_silent_empty_success(self):
        pv,seen=self.fixture([(503,b'busy')],retries=100)
        pv.recovery_seconds=.025
        with self.assertRaises(ProviderError) as error:pv.chat_stream([],[])
        self.assertEqual(error.exception.kind,'recovery_exhausted')
        self.assertLess(len(seen),10)
        pv,seen=self.fixture([(402,b'insufficient balance')])
        with self.assertRaises(ProviderError) as error:pv.chat_stream([],[])
        self.assertEqual(error.exception.kind,'balance');self.assertEqual(len(seen),1)

    def test_reasoning_only_retries_but_budget_exhaustion_does_not(self):
        for finish,kind in (('stop','empty_response'),('length','budget')):
            body=('data: '+json.dumps({'choices':[{'delta':{'reasoning_content':'thinking'},'finish_reason':finish}]})+'\n\ndata: [DONE]\n\n').encode()
            pv,seen=self.fixture([(200,body),(200,OK)])
            if kind=='empty_response':
                self.assertEqual(pv.chat_stream([],[]).text,'recovered');self.assertEqual(len(seen),2)
            else:
                with self.assertRaises(ProviderError) as error:pv.chat_stream([],[])
                self.assertEqual(error.exception.kind,kind);self.assertEqual(len(seen),1)

    def test_deepseek_thinking_history_preserves_assistant_summary_and_reasoning_fields(self):
        provider = OpenAICompatProvider(base_url='https://api.deepseek.com', api_key='fixture',
                                       model='deepseek-flash')
        provider.reasoning_effort = 'low'
        summary = '[context-update:working-summary:fixture]\nWorking summary'
        history = [Msg('user', 'User task'), Msg('assistant', 'Earlier answer', reasoning='retained'),
                   Msg('assistant', summary)]
        final = dict(choices=[dict(message=dict(content='recovered'), finish_reason='stop')])
        with patch.object(provider, '_once', return_value=final) as transport:
            self.assertEqual(provider.chat(history, []).text, 'recovered')
        from loop.context_inspection import model_request_parameters

        packet = json.loads(transport.call_args.args[0].data)
        sent = packet['messages']
        self.assertEqual(sent[-2]['reasoning_content'], 'retained')
        self.assertEqual(sent[-1], dict(role='assistant',content=summary,reasoning_content=''))
        self.assertEqual(model_request_parameters(packet), {
            "protocol": "chat_completions", "reasoningEffort": "low", "thinkingMode": "enabled",
            "maxOutputTokens": provider.max_tokens,
        })

        provider.reasoning_effort = "none"
        packet = provider._body(history, [])
        self.assertEqual(packet["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", packet)
        self.assertEqual(model_request_parameters(packet)["thinkingMode"], "disabled")

        provider.reasoning_effort = ""
        self.assertNotIn("thinkingMode", model_request_parameters(provider._body(history, [])))

    def test_parallel_tool_calls_sharing_zero_index_with_distinct_ids_do_not_corrupt(self):
        # Gemini's OpenAI-compatible SSE stream emits index=0 on every parallel tool call
        # while differentiating each call by id (and may attach extra_content thought signatures).
        frames = [
            {"choices": [{"delta": {"content": "我先查看上下文和代码。"}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_a", "type": "function",
                "extra_content": {"google": {"thought_signature": "sig-a"}},
                "function": {"name": "search_conversation_history", "arguments": "{\"kind\":"}
            }]}}]},
            # Follow-up chunk for call_a without id must append to call_a, not open a new slot.
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "function": {"arguments": "\"dialogue\"}"}
            }]}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_b", "type": "function",
                "function": {"name": "read_task_requirements", "arguments": "{}"}
            }]}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_c", "type": "function",
                "function": {"name": "inspect_project_work", "arguments": "{}"}
            }]}}]},
            {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_d", "type": "function",
                "function": {"name": "read_project_resource", "arguments": "{\"resource_id\":\"r1\"}"}
            }]}, "finish_reason": "stop"}]},
        ]
        stream = b"".join(
            b"data: " + json.dumps(frame, ensure_ascii=False).encode("utf-8") + b"\n\n"
            for frame in frames
        ) + b"data: [DONE]\n\n"
        pv, seen = self.fixture([(200, stream)])
        reply = pv.chat_stream([Msg("user", "继续排查")], [])
        self.assertEqual(len(seen), 1)
        self.assertEqual(reply.text, "我先查看上下文和代码。")
        self.assertEqual([c["id"] for c in reply.tool_calls], ["call_a", "call_b", "call_c", "call_d"])
        self.assertEqual(
            [c["name"] for c in reply.tool_calls],
            ["search_conversation_history", "read_task_requirements", "inspect_project_work", "read_project_resource"],
        )
        self.assertEqual(reply.tool_calls[0]["args"], {"kind": "dialogue"})
        self.assertEqual(reply.tool_calls[0]["extra_content"], {"google": {"thought_signature": "sig-a"}})
        self.assertEqual(reply.tool_calls[3]["args"], {"resource_id": "r1"})
        self.assertTrue(all("_bad_args" not in c for c in reply.tool_calls))

    def test_same_id_repeated_across_chunks_merges_into_single_call(self):
        from loop.provider import StreamAcc

        acc = StreamAcc()
        acc.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "function": {"name": "read_file", "arguments": "{\"path\":"}}
        ]}}]})
        acc.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "function": {"arguments": "\"a.py\"}"}}
        ]}, "finish_reason": "tool_calls"}]})
        reply = acc.reply()
        self.assertEqual(len(reply.tool_calls), 1)
        self.assertEqual(reply.tool_calls[0]["id"], "call_1")
        self.assertEqual(reply.tool_calls[0]["name"], "read_file")
        self.assertEqual(reply.tool_calls[0]["args"], {"path": "a.py"})


if __name__=='__main__': unittest.main()
