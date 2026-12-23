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


class NamedPathsCanBeSatisfied(CheckCase):
    """A named entry that no change can satisfy fails finished work for ever."""

    def finished(self, spec, *edits):
        """--check problems after the work `spec` asks for was really done."""
        (self.proj / "app.py").unlink(missing_ok=True)   # that is F18's case
        for rel in ("src/app.py", "tests/test_app.py", ".github/workflows/ci.yml",
                    "build/gen.py"):
            self.write(rel, "old = 1\n")
        I.scan(self.proj, self.cache)
        I.snapshot(self.proj, self.cache, spec=spec, with_tests=False)
        for rel in edits:
            self.write(rel, "new = 2\n")
        rep = I.compare(self.proj, self.cache, with_tests=False)
        return I.problems(rep), rep["spec_named"]

    def check(self, spec, *edits):
        with self.subTest(spec):
            found, named = self.finished(spec, *edits)
            self.assertEqual(found, [])
            self.assertEqual(named, sorted(edits))

    def test_commands_and_folders_are_not_files(self):
        self.check("Edit `src/app.py`. Run `python3 -m pytest tests/ -q`.", "src/app.py")
        self.check("Edit `src/app.py`. Run `npm test -- tests/unit`.", "src/app.py")
        self.check("Edit `src/app.py`; tests live in `tests/`.", "src/app.py")
        self.check("Edit `src/app.py`, the only module under `src`.", "src/app.py")

    def test_line_and_test_suffixes_name_the_file(self):
        self.check("Fix `src/app.py:12`.", "src/app.py")
        self.check("Fix `src/app.py:12-20` and `tests/test_app.py::Case::test_x[a.b]`.",
                   "src/app.py", "tests/test_app.py")

    def test_dot_folders_keep_their_name_and_are_watched(self):
        self.check("Edit `.github/workflows/ci.yml`.", ".github/workflows/ci.yml")
        self.check("Add `.github/workflows/release.yml`.", ".github/workflows/release.yml")

    def test_a_named_file_in_a_skipped_folder_is_watched(self):
        self.check("Edit `build/gen.py`.", "build/gen.py")

    def test_absolute_paths_inside_the_project(self):
        self.check(f"Edit `{self.proj}/src/app.py`.", "src/app.py")

    def test_a_skipped_named_file_still_fails(self):
        for spec in ("Edit `.github/workflows/ci.yml`.", "Edit `./src/app.py:3`.",
                     "Create `bin/serve` and `docs/my notes.md`."):
            with self.subTest(spec):
                found, _ = self.finished(spec)
                self.assertTrue(found and "never changed" in found[0], found)

    def test_a_path_outside_the_project_is_never_read(self):
        (self.tmp / "secret.txt").write_text("x\n")
        found, _ = self.finished("Read `../secret.txt`.")
        snap = I.load_snapshot(self.proj, self.cache)
        self.assertFalse([k for k in snap["files"] if "secret" in k], snap["files"])

    def test_the_lint_block_adds_nothing_of_its_own(self):
        lint = I.lint_block(["`gone/x.py` is referenced but does not exist"])
        self.check("Edit `src/app.py`.\n" + lint, "src/app.py")


class KnownFilesMatchWholePaths(unittest.TestCase):
    """An indexed file is required only when it is itself mentioned."""

    KNOWN = ["api.py", "app.py", "README.md", "CHANGELOG.md", "src/app.py",
             "tests/test_api.py", "LICENSE"]

    def check(self, spec, want):
        with self.subTest(spec):
            self.assertEqual(I.spec_paths(spec, self.KNOWN), want)

    def test_part_of_a_longer_path_or_word_is_not_a_mention(self):
        self.check("Extend `tests/test_api.py`.", ["tests/test_api.py"])
        self.check("Extend tests/test_api.py.", ["tests/test_api.py"])
        self.check("Edit `src/app.py`.", ["src/app.py"])
        self.check("Create `tests/test_app.py`.", ["tests/test_app.py"])
        self.check("Update webapp.py and `docs/README.md`.", ["docs/README.md"])
        self.check("Compare the LICENSES.", [])

    def test_a_real_mention_is_still_found(self):
        self.check("Edit app.py.", ["app.py"])
        self.check("Edit src/app.py and app.py, then `api.py`'s callers.",
                   ["api.py", "app.py", "src/app.py"])
        self.check("Update README.md/CHANGELOG.md", ["CHANGELOG.md", "README.md"])
        self.check("Fix (app.py): **api.py**", ["api.py", "app.py"])
        self.check("Edit myproj/src/app.py", ["src/app.py"])
        self.check("Run `rm src/app.py`.", ["src/app.py"])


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
