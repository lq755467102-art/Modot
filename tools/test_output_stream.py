"""Unit tests for backpressure-safe streaming delta batching in OrderedOutput."""

import threading
import time
import unittest

from loop.output_stream import OrderedOutput


class OrderedOutputTests(unittest.TestCase):
    def test_coalesces_fast_bursts_into_bounded_chunks(self):
        emitted = []
        out = OrderedOutput(lambda k, s: emitted.append((k, s)), max_chars=24, max_interval=0.2)
        try:
            for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
                out.add("say", ch)
            out.flush()
        finally:
            out.flush()
        # First char flushes immediately (kind change), remaining 35 chars coalesce into 2 bounded emits.
        self.assertEqual("".join(s for _, s in emitted), "abcdefghijklmnopqrstuvwxyz0123456789")
        self.assertLessEqual(len(emitted), 4)
        self.assertTrue(all(k == "say" for k, _ in emitted))

    def test_trailing_timer_flushes_small_tail_without_stalling(self):
        emitted = []
        done = threading.Event()

        def emit(kind, text):
            emitted.append((kind, text))
            if "".join(s for _, s in emitted) == "hello world":
                done.set()

        out = OrderedOutput(emit, max_chars=48, max_interval=0.04)
        try:
            out.add("say", "hello")
            out.add("say", " world")
            self.assertTrue(done.wait(0.6), f"Trailing tail stalled: {emitted}")
            self.assertEqual(emitted, [("say", "hello"), ("say", " world")])
        finally:
            out.flush()

    def test_kind_switch_preserves_order_and_cancels_timer(self):
        emitted = []
        out = OrderedOutput(lambda k, s: emitted.append((k, s)), max_chars=48, max_interval=0.05)
        try:
            out.add("think", "step1")
            out.add("think", " step2")
            out.add("say", "answer")
            out.add(None, "")
            time.sleep(0.08)
        finally:
            out.flush()
        self.assertEqual(emitted, [("think", "step1"), ("think", " step2"), ("say", "answer")])
        self.assertEqual(out.received, {"think", "say"})

    def test_timer_delivery_completes_before_next_kind_or_flush_returns(self):
        for operation in ("add", "flush"):
            with self.subTest(operation=operation):
                emitted = []
                tail_started = threading.Event()
                release_tail = threading.Event()
                advance_started = threading.Event()
                advance_finished = threading.Event()

                def emit(kind, text):
                    if text == " tail":
                        tail_started.set()
                        release_tail.wait(5)
                    emitted.append((kind, text))

                out = OrderedOutput(emit, max_interval=0.05)

                def advance():
                    advance_started.set()
                    if operation == "add":
                        out.add("say", "answer")
                    else:
                        out.flush()
                        emitted.append(("boundary", "turn complete"))
                    advance_finished.set()

                writer = threading.Thread(target=advance)
                try:
                    out.add("think", "reasoning")
                    out.add("think", " tail")
                    self.assertTrue(tail_started.wait(2), "The trailing timer never started delivery")
                    writer.start()
                    self.assertTrue(advance_started.wait(2), "The next operation did not start")
                    self.assertFalse(advance_finished.wait(0.15), "The next operation overtook the timer tail")
                finally:
                    release_tail.set()
                    if writer.ident is not None:
                        writer.join(2)
                    out.flush()

                self.assertFalse(writer.is_alive())
                last = ("say", "answer") if operation == "add" else ("boundary", "turn complete")
                self.assertEqual(emitted, [("think", "reasoning"), ("think", " tail"), last])


if __name__ == "__main__":
    unittest.main()
