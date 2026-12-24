"""Tests for the three front ends: main.py, web.py and server.py.

Run:  python3 -m unittest discover -s tests -v
Stdlib only. The model call is replaced with a fake; HTTP tests use loopback.
"""

import http.client
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
import promptx_index  # noqa: E402
import promptx_styles  # noqa: E402
import server  # noqa: E402
import web  # noqa: E402


def reply(content, **choice):
    return json.dumps({"choices": [dict({"message": {"content": content}}, **choice)]}).encode()


class _Response(io.BytesIO):
    def __exit__(self, *a):
        return False


BAD_REPLIES = {
    "null content": reply(None),
    "empty content": reply(""),
    "only thinking": reply("<think>hmm</think>"),
    "cut off while thinking": reply("<think>hmm", finish_reason="length"),
    "content is a list": reply(["a"]),
    "not JSON": b"<html>gateway timeout</html>",
    "null choices": b'{"choices": null}',
    "no choices": b'{"choices": []}',
    "a JSON list": b"[1]",
}


class ModelReplies(unittest.TestCase):
    """A reply with no usable text is a named error, never a work order."""

    def setUp(self):
        for p in (mock.patch.object(server, "api_key", return_value="k"),
                  mock.patch.object(web, "api_key", return_value="k"),
                  mock.patch.object(main, "api_key", return_value="k")):
            p.start()
            self.addCleanup(p.stop)

    def answer(self, body):
        return mock.patch("urllib.request.urlopen", lambda *a, **k: _Response(body))

    def test_server_and_local_page_return_an_error(self):
        for name, body in BAD_REPLIES.items():
            for label, fn in (("server", lambda: server.expand("x", "m", "")),
                              ("web", lambda: web.expand("x", "m", ""))):
                with self.subTest(f"{label}: {name}"), self.answer(body):
                    text, err = fn()
                    self.assertIsNone(text)
                    self.assertTrue(err)

    def test_command_line_exits_with_a_message(self):
        for name, body in BAD_REPLIES.items():
            with self.subTest(name), self.answer(body):
                with self.assertRaises(SystemExit) as cm:
                    main.expand("x", "m")
                self.assertTrue(str(cm.exception.code).startswith("promptx:"))

    def test_truncated_reading_of_the_reply_is_an_error(self):
        def broken(*a, **k):
            raise http.client.IncompleteRead(b"half")
        with mock.patch("urllib.request.urlopen", broken):
            self.assertIsNone(server.expand("x", "m", "")[0])
            self.assertIsNone(web.expand("x", "m", "")[0])
            with self.assertRaises(SystemExit):
                main.expand("x", "m")

    def test_an_empty_reply_is_not_padded_into_a_work_order(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "proj").mkdir()
            (root / "proj" / "a.py").write_text("x = 1\n")
            promptx_index.scan(root / "proj", root / "ix")
            with mock.patch.object(server, "INDEX_DIR", root / "ix"), \
                 mock.patch.object(web, "INDEX_DIR", root / "ix"), self.answer(reply("")):
                self.assertIsNone(server.expand("x", "m", str(root / "proj"))[0])
                self.assertIsNone(web.expand("x", "m", str(root / "proj"))[0])

    def test_good_replies_still_work(self):
        with self.answer(reply("<think>t</think>\n1. Create `a.py`.")):
            self.assertEqual(server.expand("x", "m", "")[0], "1. Create `a.py`.")
            self.assertEqual(web.expand("x", "m", "")[0], "1. Create `a.py`.")
            self.assertEqual(main.expand("x", "m"), "1. Create `a.py`.")


class ProjectTree(unittest.TestCase):
    """The file list sent to the model must describe what is really there."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()

    def make(self, under):
        root = self.tmp / under / "proj"
        for rel in ("app.py", "src/a.py", "src.py", "node_modules/x.js",
                    "src/build/out.js", "dist/y.js"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x\n")
        return root

    def trees(self, root, max_files=600):
        with mock.patch.object(server, "PROJECT_ROOTS", [str(self.tmp)]):
            return (server.repo_context(str(root), max_files)[0],
                    web.repo_context(str(root), max_files)[0],
                    main.repo_context(root, max_files))

    def test_skip_names_above_the_project_do_not_hide_it(self):
        for under in ("build", "dist", "venv", "target"):
            with self.subTest(under):
                for tree in self.trees(self.make(under)):
                    self.assertEqual(tree, "app.py\nsrc/a.py\nsrc.py")

    def test_truncation_keeps_path_order(self):
        for tree in self.trees(self.make("ok"), max_files=2):
            self.assertEqual(tree, "app.py\nsrc/a.py\n... (truncated)")

    def test_command_line_refuses_a_missing_folder(self):
        with self.assertRaises(SystemExit) as cm:
            main.repo_context(self.tmp / "nope")
        self.assertIn("not a directory", str(cm.exception.code))


class ScannedMap(unittest.TestCase):
    """The map sent to the model must describe the files that are there now."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.proj, self.cache = self.tmp / "proj", self.tmp / "cache"
        self.proj.mkdir()
        (self.proj / "app.py").write_text("def old(): pass\n")
        promptx_index.scan(self.proj, self.cache)
        self.sent = []
        for p in (mock.patch.object(main, "INDEX_DIR", self.cache),
                  mock.patch.object(web, "INDEX_DIR", self.cache),
                  mock.patch.object(main, "api_key", return_value="k"),
                  mock.patch.object(web, "api_key", return_value="k"),
                  mock.patch("urllib.request.urlopen", self.model)):
            p.start()
            self.addCleanup(p.stop)

    def model(self, req, timeout=None):
        self.sent.append(json.loads(req.data)["messages"][-1]["content"])
        return _Response(reply("1. Edit `app.py`."))

    def cli(self):
        argv = ["promptx", "--raw", "-c", str(self.proj), "add a thing"]
        with mock.patch.object(sys, "argv", argv), mock.patch("sys.stdout", io.StringIO()):
            main.main()

    def page(self):
        text, err = web.expand("add a thing", "some/model", str(self.proj))
        self.assertIsNone(err)

    def test_a_file_added_since_the_scan_is_in_the_prompt(self):
        for name, ask in (("cli", self.cli), ("page", self.page)):
            with self.subTest(name):
                (self.proj / f"added_{name}.py").write_text("def new(): pass\n")
                ask()
                self.assertIn(f"added_{name}.py", self.sent[-1])

    def test_a_deleted_folder_is_an_error_not_its_old_map(self):
        (self.proj / "app.py").unlink()
        self.proj.rmdir()
        with self.assertRaises(SystemExit) as cm:
            self.cli()
        self.assertIn("not a directory", str(cm.exception.code))
        self.assertIsNotNone(web.expand("add a thing", "some/model", str(self.proj))[1])
        self.assertEqual(self.sent, [])

    def test_a_pushed_map_is_used_as_it_is(self):
        cached = promptx_index.cache_path(self.proj, self.cache)
        data = json.loads(cached.read_text())
        data.update(remote=True, files={"from_the_laptop.py": {"size": 1, "mtime": 1}})
        cached.write_text(json.dumps(data))
        for ask in (self.cli, self.page):
            ask()
            self.assertIn("from_the_laptop.py", self.sent[-1])
            self.assertNotIn("app.py  (", self.sent[-1])
        self.assertEqual(json.loads(cached.read_text()), data)


@unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs symlinks")
class Symlinks(unittest.TestCase):
    """A cloned repository can hold a link to any file on this machine. The map
    goes to the model, so nothing is read through a link."""

    SECRETS = ("KEY-IN-A-NOTE", "PASSWORD-IN-A-DOCSTRING", "DEFAULT-IN-A-SIGNATURE",
               "NAME-IN-A-CONFIG", "KEY-IN-DOT-ENV")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.proj, self.cache = self.tmp / "proj", self.tmp / "cache"
        outside = self.tmp / "outside"
        self.proj.mkdir()
        outside.mkdir()
        (outside / "a.txt").write_text("KEY-IN-A-NOTE\n")
        (outside / "b.py").write_text('"""PASSWORD-IN-A-DOCSTRING"""\n')
        (outside / "c.js").write_text(
            'export function connect(p = "DEFAULT-IN-A-SIGNATURE") {}\n')
        (outside / "d.json").write_text('{"NAME-IN-A-CONFIG": 1}\n')
        (self.proj / ".env").write_text("KEY-IN-DOT-ENV\n")
        (self.proj / "real.py").write_text("def real_function(): pass\n")
        self.links = {"NOTES.txt": outside / "a.txt", "helpers.py": outside / "b.py",
                      "db.js": outside / "c.js", "conf.json": outside / "d.json",
                      "env.md": self.proj / ".env", "alias.py": self.proj / "real.py"}
        for name, target in self.links.items():
            (self.proj / name).symlink_to(target)

    def assertNothingLeaked(self, text):
        for secret in self.SECRETS:
            self.assertNotIn(secret, text)

    def poisoned_index(self):
        """What the previous version stored: the target's text under the link."""
        idx = promptx_index.scan(self.proj, self.cache)
        idx.pop("format", None)                       # it wrote no format number
        for name, target in self.links.items():
            if not (self.proj / name).is_symlink():
                (self.proj / name).symlink_to(target)
            st = (self.proj / name).stat()
            idx["files"][name] = {"size": st.st_size, "mtime": int(st.st_mtime),
                                  "imports": [], "defs": [], "doc": "KEY-IN-A-NOTE"}
        promptx_index.cache_path(self.proj, self.cache).write_text(json.dumps(idx))

    def test_a_scan_lists_a_link_and_reads_nothing_through_it(self):
        idx = promptx_index.scan(self.proj, self.cache)
        text = promptx_index.render(idx)
        self.assertNothingLeaked(text)
        self.assertNothingLeaked(promptx_index.cache_path(self.proj, self.cache).read_text())
        for name in self.links:
            self.assertIn(name, idx["files"])
            self.assertIn(name, text)
        self.assertIn("real_function", text)          # the real file is still mapped

    def test_a_rescan_does_not_reuse_what_an_older_version_read(self):
        self.poisoned_index()
        promptx_index.scan(self.proj, self.cache)
        self.assertNothingLeaked(promptx_index.cache_path(self.proj, self.cache).read_text())

    def test_a_stored_map_is_cleaned_before_it_is_used(self):
        """The hosted server builds prompts from the stored map without a rescan."""
        self.poisoned_index()
        with mock.patch.object(server, "INDEX_DIR", self.cache):
            self.assertNothingLeaked(server.deep_context(str(self.proj)))
            for mode in ("summary", "full"):
                self.assertNothingLeaked(server.project_map(str(self.proj), mode)["text"])

    def test_an_old_map_is_cleaned_even_when_the_link_is_gone(self):
        """A branch switch, a removed folder: the disk no longer shows the link."""
        for change in ("link deleted", "folder removed"):
            with self.subTest(change):
                self.poisoned_index()
                if change == "link deleted":
                    for name in self.links:
                        (self.proj / name).unlink()
                else:
                    for child in self.proj.iterdir():
                        child.unlink()
                    self.proj.rmdir()
                with mock.patch.object(server, "INDEX_DIR", self.cache):
                    self.assertNothingLeaked(server.deep_context(str(self.proj)) or "")

    def test_a_rescan_restores_what_cleaning_an_old_map_dropped(self):
        self.poisoned_index()
        idx = promptx_index.scan(self.proj, self.cache)
        self.assertIn("real_function", promptx_index.render(idx))
        self.assertIn("real_function",
                      promptx_index.render(promptx_index.load_index(self.proj, self.cache)))

    def test_a_link_to_nothing_is_listed_like_any_other(self):
        """Listing only links whose target exists would tell which files exist."""
        (self.proj / "gone.txt").symlink_to(self.tmp / "no-such-file")
        self.assertIn("gone.txt", promptx_index.scan(self.proj, self.cache)["files"])

    @unittest.skipIf(getattr(os, "geteuid", lambda: 0)() == 0, "needs file permissions")
    def test_a_folder_that_became_unreadable_does_not_break_the_map(self):
        locked = self.proj / "locked"
        locked.mkdir()
        (locked / "x.py").write_text("def x(): pass\n")
        for stamp in (True, False):
            with self.subTest(stamped=stamp):
                locked.chmod(0o700)
                idx = promptx_index.scan(self.proj, self.cache)
                if not stamp:
                    idx.pop("format", None)
                    promptx_index.cache_path(self.proj, self.cache).write_text(json.dumps(idx))
                locked.chmod(0)
                try:
                    self.assertIsNotNone(promptx_index.load_index(self.proj, self.cache))
                    promptx_index.scan(self.proj, self.cache)
                finally:
                    locked.chmod(0o700)


class Exec(unittest.TestCase):
    """-x hands the work order to opencode, in the project, and reports how it went."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proj = pathlib.Path(tmp.name).resolve()
        (self.proj / "app.py").write_text("x = 1\n")
        for p in (mock.patch.object(main, "api_key", return_value="k"),
                  mock.patch.object(main, "INDEX_DIR", self.proj / ".cache"),
                  mock.patch("urllib.request.urlopen",
                             lambda *a, **k: _Response(reply("1. Edit `app.py`.")))):
            p.start()
            self.addCleanup(p.stop)

    def run_x(self, outcome, *args):
        argv = ["promptx", "-x", *args, "add a thing"]
        with mock.patch.object(sys, "argv", argv), \
             mock.patch.object(main.subprocess, "run", side_effect=outcome) as run, \
             mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            return main.main(), run

    def done(self, code):
        return lambda *a, **k: subprocess.CompletedProcess(a, code)

    def test_it_runs_in_the_context_folder(self):
        code, run = self.run_x(self.done(0), "-c", str(self.proj))
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.kwargs.get("cwd"), str(self.proj))

    def test_without_a_context_folder_it_runs_here(self):
        _, run = self.run_x(self.done(0))
        self.assertIsNone(run.call_args.kwargs.get("cwd"))

    def test_a_failing_agent_is_not_success(self):
        for agent, expected in ((3, 3), (-9, 137)):
            with self.subTest(agent):
                self.assertEqual(self.run_x(self.done(agent))[0], expected)

    def test_a_missing_opencode_is_named(self):
        with self.assertRaises(SystemExit) as cm:
            self.run_x(FileNotFoundError("opencode"))
        self.assertIn("opencode", str(cm.exception.code))


class FolderList(unittest.TestCase):
    """Snapshots and presets live beside the indexes; they are not folders."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.proj, self.cache = self.tmp / "proj", self.tmp / "cache"
        self.proj.mkdir()
        for name in ("app.py", "b.py"):
            (self.proj / name).write_text("x = 1\n")
        promptx_index.scan(self.proj, self.cache)
        promptx_index.snapshot(self.proj, self.cache, with_tests=False)
        saved = promptx_styles.change_preset(self.cache, "save", "mine", {}, "test")
        self.assertNotIn("error", saved)
        self.assertTrue((self.cache / "presets.json").is_file())

    def test_the_hosted_picker_keeps_the_real_file_count(self):
        with mock.patch.object(server, "INDEX_DIR", self.cache), \
             mock.patch.object(server, "PROJECT_ROOTS", [str(self.tmp / "none")]):
            rows = server.list_folders()
        self.assertEqual([(r["path"], r["indexed"], r["file_count"]) for r in rows],
                         [(str(self.proj), True, 2)])

    def test_the_command_line_lists_each_folder_once(self):
        out = io.StringIO()
        with mock.patch.object(main, "INDEX_DIR", self.cache), \
             mock.patch.object(sys, "argv", ["promptx", "--folders"]), \
             mock.patch("sys.stdout", out):
            main.main()
        rows = [line.split() for line in out.getvalue().splitlines() if "files" in line]
        self.assertEqual([(r[0], r[-1]) for r in rows], [("2", str(self.proj))])

    def test_a_snapshot_without_a_scan_is_not_a_scanned_folder(self):
        other = self.tmp / "unscanned"
        other.mkdir()
        promptx_index.snapshot(other, self.cache, with_tests=False)
        self.assertEqual([r["root"] for r in promptx_index.list_indexed(self.cache)],
                         [str(self.proj)])


class LocalPageBoundary(unittest.TestCase):
    """promptx-web spends your key and lists your folders: only you may ask."""

    def setUp(self):
        self.srv = web.Server(("127.0.0.1", 0), web.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.calls = []

        def fake(request, model, ctx_dir):
            self.calls.append(request)
            return "ok", None
        p = mock.patch.object(web, "expand", fake)
        p.start()
        self.addCleanup(p.stop)

    def send(self, method, host, origin=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.putrequest(method, "/api/expand" if method == "POST" else "/", skip_host=True)
        c.putheader("Host", host)
        if origin:
            c.putheader("Origin", origin)
        body = b'{"request": "x"}' if method == "POST" else b""
        c.putheader("Content-Type", "text/plain")
        c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        return c.getresponse().status

    def test_the_local_page_and_curl_are_accepted(self):
        for host in (f"localhost:{self.port}", f"127.0.0.1:{self.port}"):
            with self.subTest(host):
                self.assertEqual(self.send("GET", host), 200)
                self.assertEqual(self.send("POST", host), 200)
                self.assertEqual(self.send("POST", host, f"http://{host}"), 200)

    def test_another_web_page_cannot_post(self):
        host = f"localhost:{self.port}"
        for origin in ("https://evil.example", "null", "http://localhost:1"):
            with self.subTest(origin):
                self.assertEqual(self.send("POST", host, origin), 403)
        self.assertEqual(self.calls, [])

    def test_a_rebound_host_name_is_refused(self):
        host = f"evil.example:{self.port}"
        self.assertEqual(self.send("GET", host), 403)
        self.assertEqual(self.send("POST", host, f"http://{host}"), 403)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
