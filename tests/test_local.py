"""Calling your own model server: PROMPTX_LOCAL_THINKING in all three front ends.

Run:  python3 -m unittest discover -s tests -v
Stdlib only; the one server used is on loopback.
"""

import http.server
import io
import json
import pathlib
import socket
import sys
import threading
import unittest
import urllib.error
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
import promptx_local as L  # noqa: E402
import server  # noqa: E402
import web  # noqa: E402

OFF = {"reasoning_effort": "none", "chat_template_kwargs": {"enable_thinking": False}}
ON = {"chat_template_kwargs": {"enable_thinking": True}}
ORDER = "1. Edit `app.py`."


class _Response(io.BytesIO):
    def __exit__(self, *a):
        return False


def reply(content=ORDER, **choice):
    return _Response(json.dumps(
        {"choices": [dict({"message": {"content": content}}, **choice)]}).encode())


def rejected(code=400):
    return urllib.error.HTTPError("u", code, "bad", {}, io.BytesIO(
        b'{"error": {"message": "unknown field reasoning_effort"}}'))


class FrontEnds(unittest.TestCase):
    """Each way of reaching a local model: (name, set the setting, call it)."""

    def setUp(self):
        self.sent, self.timeouts, self.answers = [], [], []
        self.refuses = lambda body: False
        for p in (mock.patch("urllib.request.urlopen", self.model),
                  mock.patch("sys.stderr", io.StringIO()),
                  mock.patch.object(main, "LOCAL_MODEL", "m"),
                  mock.patch.object(web, "LOCAL_MODEL", "m"),
                  mock.patch.object(server, "SPARK_MODEL", "m"),
                  mock.patch.object(server, "SPARK_VLLM_MODEL", "m"),
                  mock.patch.object(main, "api_key", return_value="k"),
                  mock.patch.object(web, "api_key", return_value="k"),
                  mock.patch.object(server, "api_key", return_value="k")):
            p.start()
            self.addCleanup(p.stop)

    def model(self, req, timeout=None):
        self.sent.append(json.loads(req.data))
        self.timeouts.append(timeout)
        if self.refuses(self.sent[-1]):
            raise rejected()
        answer = self.answers.pop(0) if self.answers else reply()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def call(self, front, local=True, setting=None):
        """(text, None) or (None, why), with PROMPTX_LOCAL_THINKING=setting."""
        on = L.thinking(setting)
        with mock.patch.object(main, "LOCAL_THINKING", setting), \
             mock.patch.object(web, "LOCAL_THINKING", on), \
             mock.patch.object(server, "LOCAL_THINKING", on):
            if front == "cli":
                try:
                    return main.expand("x", "a/model", local=local), None
                except SystemExit as exc:
                    return None, str(exc.code)
            if front == "page":
                return web.expand("x", "__local__" if local else "a/model", "")
            slot = {"server": "__local__", "server vllm": "__local_vllm__"}[front]
            return server.expand("x", slot if local else "a/model", "")

    FRONTS = ("cli", "page", "server", "server vllm")

    def fields(self, sent):
        return sorted(k for k in sent if k in OFF)

    def test_thinking_is_off_unless_asked_for(self):
        for front in self.FRONTS:
            for setting in (None, "", "off"):
                with self.subTest(front=front, setting=setting):
                    text, err = self.call(front, setting=setting)
                    self.assertIsNone(err)
                    sent = self.sent[-1]
                    self.assertEqual({k: sent.get(k) for k in OFF}, OFF)
                    self.assertEqual(sent["max_tokens"], 2400)
                    self.assertEqual(self.timeouts[-1], 180)

    def test_thinking_on_gets_more_time_and_room(self):
        for front in self.FRONTS:
            with self.subTest(front=front):
                self.call(front, setting="on")
                sent = self.sent[-1]
                self.assertEqual(sent["chat_template_kwargs"], ON["chat_template_kwargs"])
                self.assertNotIn("reasoning_effort", sent)   # Ollama 400s on a level
                self.assertEqual(sent["max_tokens"], 8000)
                self.assertEqual(self.timeouts[-1], 900)

    def test_a_hosted_model_is_sent_neither(self):
        for front in self.FRONTS:
            with self.subTest(front=front):
                self.call(front, local=False, setting="on")
                sent = self.sent[-1]
                self.assertNotIn("reasoning_effort", sent)
                self.assertNotIn("chat_template_kwargs", sent)
                self.assertEqual((sent["max_tokens"], self.timeouts[-1]), (2400, 180))

    BOTH = ["chat_template_kwargs", "reasoning_effort"]

    def test_each_rejection_tries_the_next_combination(self):
        order = [self.BOTH, ["chat_template_kwargs"], ["reasoning_effort"], []]
        for front in self.FRONTS:
            for code in (400, 422):
                with self.subTest(front=front, code=code):
                    for n in (1, 2, 3):
                        self.sent.clear()
                        self.answers = [rejected(code) for _ in range(n)]
                        self.assertEqual(self.call(front)[0].split("\n")[0], ORDER)
                        self.assertEqual([self.fields(s) for s in self.sent], order[:n + 1])
        self.assertIn("asking again", sys.stderr.getvalue())

    def test_a_server_that_takes_only_one_field_still_turns_thinking_off(self):
        for front in self.FRONTS:
            for unknown in OFF:
                with self.subTest(front=front, unknown=unknown):
                    self.sent.clear()
                    self.refuses = lambda body: unknown in body
                    self.assertEqual(self.call(front)[0].split("\n")[0], ORDER)
                    self.assertEqual(self.fields(self.sent[-1]),
                                     [k for k in self.BOTH if k != unknown])

    def test_on_keeps_working_on_a_server_with_a_small_context(self):
        # vLLM refuses a request whose max_tokens does not fit its context.
        for front in self.FRONTS:
            with self.subTest(front=front):
                self.sent.clear()
                self.refuses = lambda body: body["max_tokens"] > 4000
                self.assertIsNone(self.call(front, setting="on")[1])
                self.assertEqual(self.sent[-1]["max_tokens"], 2400)
                self.assertEqual(self.sent[-1]["chat_template_kwargs"], ON["chat_template_kwargs"])

    def test_on_keeps_its_token_budget_when_only_the_field_is_refused(self):
        for front in self.FRONTS:
            with self.subTest(front=front):
                self.sent.clear()
                self.refuses = lambda body: "chat_template_kwargs" in body
                self.assertIsNone(self.call(front, setting="on")[1])
                self.assertEqual(self.fields(self.sent[-1]), [])
                self.assertEqual(self.sent[-1]["max_tokens"], 8000)

    def test_the_retries_are_bounded_and_only_for_that(self):
        for front in self.FRONTS:
            for answers, kw, calls in (([rejected() for _ in range(9)], {}, 4),
                                       ([rejected() for _ in range(9)], {"setting": "on"}, 4),
                                       ([rejected(500)], {}, 1),
                                       ([rejected()], {"local": False}, 1)):
                with self.subTest(front=front, calls=calls, **kw):
                    self.sent.clear()
                    self.answers = answers
                    text, err = self.call(front, **kw)
                    self.assertIsNone(text)
                    self.assertTrue(err)
                    self.assertEqual(len(self.sent), calls)

    def test_a_cut_off_order_names_the_setting_when_thinking_is_on(self):
        for front in self.FRONTS:
            with self.subTest(front=front):
                self.answers = [reply(ORDER, finish_reason="length")]
                self.assertIn("PROMPTX_LOCAL_THINKING=on", self.call(front, setting="on")[0])
                self.answers = [reply(ORDER, finish_reason="length")]
                self.assertNotIn("PROMPTX_LOCAL_THINKING", self.call(front)[0])

    def test_autopilot_turns_thinking_off_the_same_way(self):
        answer = '{"preset": "none", "why": "x"}'
        for setting in (False, True):   # Autopilot never thinks, whatever is set
            with self.subTest(setting=setting), \
                 mock.patch.object(server, "LOCAL_THINKING", setting):
                self.sent.clear()
                self.answers = [rejected(), reply(answer)]
                server.autopilot("fix the bug", "")
                self.assertEqual([self.fields(s) for s in self.sent],
                                 [self.BOTH, ["chat_template_kwargs"]])
                self.assertEqual(self.sent[0]["reasoning_effort"], "none")
                self.assertEqual(self.sent[0]["chat_template_kwargs"], {"enable_thinking": False})
                self.assertEqual(self.sent[0]["max_tokens"], 600)
                self.assertEqual(self.timeouts[-1], server.AUTOPILOT_TIMEOUT)

    def test_a_local_model_that_does_not_answer_in_time_names_the_setting(self):
        for front in self.FRONTS:
            for failure in (TimeoutError("timed out"), socket.timeout("timed out")):
                with self.subTest(front=front, failure=type(failure).__name__):
                    self.answers = [failure]
                    err = self.call(front, setting="on")[1]
                    self.assertIn("PROMPTX_LOCAL_THINKING=on", err)
                    self.assertIn("900", err)
                    self.answers = [failure]
                    err = self.call(front)[1]
                    self.assertIn("PROMPTX_LOCAL_THINKING is off", err)
                    self.assertIn("180", err)

    def test_running_out_of_tokens_says_the_same(self):
        for front in self.FRONTS:
            with self.subTest(front=front):
                self.answers = [reply("", finish_reason="length")]
                self.assertIn("PROMPTX_LOCAL_THINKING=on", self.call(front, setting="on")[1])

    def test_other_failures_are_not_blamed_on_thinking(self):
        for front in self.FRONTS:
            # A time-out while connecting arrives wrapped: nothing was sent.
            for reason in ("Connection refused", socket.timeout("timed out")):
                with self.subTest(front=front, reason=str(reason)):
                    self.answers = [urllib.error.URLError(reason)]
                    self.assertNotIn("THINKING", self.call(front, setting="on")[1])
            with self.subTest(front=front, local=False):
                self.answers = [TimeoutError("timed out")]
                self.assertNotIn("THINKING", self.call(front, local=False)[1])


class Setting(unittest.TestCase):
    def test_values(self):
        for value in (None, "", "  ", "off", "OFF", "false", "0", "no"):
            self.assertIs(L.thinking(value), False, value)
        for value in ("on", "True", "1", "yes"):
            self.assertIs(L.thinking(value), True, value)
        with self.assertRaises(SystemExit):
            L.thinking("maybe")

    def test_a_typo_does_not_break_commands_that_call_no_model(self):
        with mock.patch.object(main, "LOCAL_THINKING", "maybe"), \
             mock.patch.object(sys, "argv", ["promptx", "--models"]), \
             mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(main.main(), 0)

    def test_both_installers_ship_the_module(self):
        for name in ("install.sh", "Dockerfile"):
            self.assertIn("promptx_local.py", (ROOT / name).read_text(), name)


class RealServer(unittest.TestCase):
    """The retry over real HTTP, not a mocked urlopen."""

    def test_retry_over_loopback(self):
        seen = []

        class Strict(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(sorted(body))
                bad = "reasoning_effort" in body
                out = b'{"error": "no"}' if bad else b'{"ok": true}'
                self.send_response(400 if bad else 200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Strict)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}/v1/chat/completions"
        with mock.patch("sys.stderr", io.StringIO()), \
             L.urlopen(url, {"model": "m", "max_tokens": 2400}, {}, False, 10) as r:
            self.assertEqual(json.load(r), {"ok": True})
        self.assertEqual(seen, [["chat_template_kwargs", "max_tokens", "model", "reasoning_effort"],
                                ["chat_template_kwargs", "max_tokens", "model"]])


if __name__ == "__main__":
    unittest.main()
