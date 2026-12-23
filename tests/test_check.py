"""Tests for --snap / --check: the verdict must never claim more than was observed.

Run:  python3 -m unittest discover -s tests -v
Stdlib only, no network. Uses temporary folders and real shell commands.
"""

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
import promptx_index as I  # noqa: E402


class CheckCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.proj = self.tmp / "proj"
        self.cache = self.tmp / "cache"
        self.proj.mkdir()
        self.write("app.py", "x = 1\n")

    def write(self, rel, text):
        p = self.proj / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def cli(self, *argv):
        """(exit code or SystemExit message, stdout) of the real command line."""
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["promptx", *argv]), \
             mock.patch.object(main, "INDEX_DIR", self.cache), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = main.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()


class Verdict(CheckCase):
    def check_with_tests(self, result):
        """Snapshot, then --check where the test run ends with `result`."""
        with mock.patch.object(I, "test_command", return_value="run-tests"), \
             mock.patch.object(I, "run_tests", return_value=result):
            I.scan(self.proj, self.cache)
            I.snapshot(self.proj, self.cache)
            return self.cli("-c", str(self.proj), "--check")

    def test_a_timed_out_run_is_a_failure(self):
        real = I.run_tests(self.proj, "exec sleep 5", timeout=1)
        self.assertIsNone(real["returncode"])
        code, out = self.check_with_tests(real)
        self.assertEqual(code, 1, out)
        self.assertTrue(out.strip().splitlines()[-1].startswith("FAIL:"), out)
        self.assertIn("did not finish", out)

    def test_a_passing_run_still_passes(self):
        ok = {"cmd": "run-tests", "returncode": 0, "summary": "1 passed", "output": ""}
        code, out = self.check_with_tests(ok)
        self.assertEqual(code, 0, out)
        self.assertNotIn("FAIL", out)

    def test_tests_not_run_is_said_out_loud(self):
        I.snapshot(self.proj, self.cache)          # never scanned: no test command
        code, out = self.cli("-c", str(self.proj), "--check")
        self.assertEqual(code, 0, out)
        self.assertIn("not run", out)
        self.assertTrue(out.strip().splitlines()[-1].startswith("OK (unproven)"), out)

    def test_non_utf8_test_output_does_not_crash(self):
        r = I.run_tests(self.proj, "printf 'caf\\351 passed\\n'")
        self.assertEqual(r["returncode"], 0)
        self.assertIn("passed", r["summary"])

    def test_a_work_order_followed_by_no_change_is_not_ok(self):
        I.snapshot(self.proj, self.cache, spec="Make the retry logic better.",
                   with_tests=False)
        code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
        self.assertEqual(code, 1, out)
        self.assertIn("nothing changed", out.strip().splitlines()[-1])
        self.assertIn("not watched", out.strip().splitlines()[-1])


class RecordedWorkOrder(CheckCase):
    def run_check(self, *changed):
        self.write("keep.py", "y = 1\n")
        I.scan(self.proj, self.cache)
        I.snapshot(self.proj, self.cache, spec="Edit `app.py`.", with_tests=False)
        for rel in changed:
            self.write(rel, "changed = True\n")
        return self.cli("-c", str(self.proj), "--check", "--no-tests")

    def test_doing_the_work_passes(self):
        code, out = self.run_check("app.py")
        self.assertEqual(code, 0, out)

    def test_an_unspecified_change_fails(self):
        code, out = self.run_check("app.py", "keep.py")
        self.assertEqual(code, 1, out)
        self.assertIn("unspecified", out.strip().splitlines()[-1])

    def test_skipping_the_work_fails(self):
        code, out = self.run_check()
        self.assertEqual(code, 1, out)
        self.assertIn("never changed", out.strip().splitlines()[-1])


class MissingFolder(CheckCase):
    def test_snapshot_refuses_a_missing_folder(self):
        with self.assertRaises(ValueError):
            I.snapshot(self.tmp / "nope", self.cache)

    def test_cli_snap_of_a_missing_folder_is_an_error(self):
        code, _ = self.cli("-c", str(self.tmp / "nope"), "--snap")
        self.assertIn("not a directory", str(code))

    def test_check_after_the_folder_vanished_is_an_error(self):
        I.snapshot(self.proj, self.cache)
        (self.proj / "app.py").unlink()
        self.proj.rmdir()
        code, out = self.cli("-c", str(self.proj), "--check")
        self.assertEqual(code, 2, out)
        self.assertIn("no longer exists", out)


class RequiredFilesAreNotDropped(unittest.TestCase):
    """A required file that goes missing here lets an agent that skipped it pass.
    A rewrite of the parser did that for each of these and was reverted."""

    def test_the_file_being_worked_on_stays_named(self):
        for spec, path in [
                ("Do not create `src/api.py`; it already exists. Add retry() to it.", "src/api.py"),
                ("Add retry() here:\n- `app.py` (do not delete)", "app.py"),
                ("Create `nginx.conf`.", "nginx.conf"),
                ("Create `templates/page.j2` and `bin/serve`.", "bin/serve"),
                ("npm manifest package.json: add a start script.", "package.json")]:
            with self.subTest(spec):
                self.assertIn(path, I.spec_paths(spec, ["app.py", "src/api.py", "package.json"]))


if __name__ == "__main__":
    unittest.main()
