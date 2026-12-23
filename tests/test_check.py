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
        self.assertNotEqual(code, 0, out)


class SpecPaths(unittest.TestCase):
    """Which paths the work order asks to change."""

    def test_forbidden_files_are_not_required_work(self):
        spec = ("1. Modify `src/app.py`.\n"
                "Do not touch `config.py`.\n\n"
                "## Do NOT\n- Modify `src/loader.py`.\n- Rewrite legacy.py.\n\n"
                "## VERIFICATION\n1. Extend `tests/test_app.py`.\n")
        known = ["config.py", "src/app.py", "src/loader.py", "legacy.py"]
        self.assertEqual(I.spec_paths(spec, known), ["src/app.py", "tests/test_app.py"])

    def test_do_not_list_ends_where_the_next_steps_start(self):
        spec = "Do NOT:\n- edit `a.py`\n\n1. Create `b.py`.\n"
        self.assertEqual(I.spec_paths(spec), ["b.py"])

    def test_inline_forms(self):
        for spec, want in [
                ("Edit `a.py`; do NOT edit `b.py`.", ["a.py"]),
                ("Edit `a.py` and do not change `b.py`.", ["a.py"]),
                ("- Don't modify `b.py`.\n- Never delete `c.py`.\n", []),
                ("**Do NOT**: rewrite `b.py`.", []),
                ("If you don't find it, create `a.py`.", ["a.py"]),
                ("Do not add dependencies. Edit `a.py`.", ["a.py"])]:
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec), want)

    def test_commands_routes_and_attribute_names_are_not_files(self):
        spec = ("Run `python3 -m pytest tests/ -q` and `python3 -m unittest discover -s tests/`.\n"
                "Use `json.loads`, `Task.due` and the `/api/index` route. Keep `src/`.\n"
                "```bash\npython3 -m pytest tests/test_app.py\n```\n")
        self.assertEqual(I.spec_paths(spec, ["tests/test_app.py"]), [])

    def test_suffixes_and_dot_paths_are_kept_right(self):
        spec = ("Edit `./src/a.py:12`, `tests/test_a.py::test_x`, `.env.example` and "
                "`.github/workflows/ci.yml`.")
        self.assertEqual(I.spec_paths(spec),
                         [".env.example", ".github/workflows/ci.yml", "src/a.py",
                          "tests/test_a.py"])

    def test_known_files_match_whole_paths_only(self):
        self.assertEqual(I.spec_paths("Edit src/app.py.", ["app.py", "src/app.py"]),
                         ["src/app.py"])
        self.assertEqual(I.spec_paths("Edit data.py", ["a.py"]), [])


class SpecVerdict(CheckCase):
    def run_check(self, spec, *changed):
        self.write("keep.py", "y = 1\n")
        I.scan(self.proj, self.cache)
        I.snapshot(self.proj, self.cache, spec=spec, with_tests=False)
        for rel in changed:
            self.write(rel, "changed = True\n")
        return self.cli("-c", str(self.proj), "--check", "--no-tests")

    SPEC = "1. Modify `app.py`.\n\n## Do NOT\n- Modify `keep.py`.\n"

    def test_obeying_do_not_passes(self):
        code, out = self.run_check(self.SPEC, "app.py")
        self.assertEqual(code, 0, out)

    def test_breaking_do_not_fails(self):
        code, out = self.run_check(self.SPEC, "app.py", "keep.py")
        self.assertEqual(code, 1, out)
        self.assertIn("! keep.py", out)

    def test_a_named_dot_file_is_observed(self):
        self.write(".env.example", "A=\n")
        code, out = self.run_check("Edit `.env.example`.", ".env.example")
        self.assertEqual(code, 0, out)
        self.assertIn("[changed]   .env.example", out)


if __name__ == "__main__":
    unittest.main()
