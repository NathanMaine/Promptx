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
        self.assertEqual(code, 2, out)
        self.assertIn("no longer exists", out)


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
                ("Edit `a.py` and do not change `b.py`.", ["a.py", "b.py"]),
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


KNOWN = ["app.py", "b.py", "config.py", "src/config.py", "tests/test_app.py", "README.md"]


class SpecPathsReview(unittest.TestCase):
    """Cases from the independent review. Missing a required file is the worse
    error: it lets an agent that did nothing pass."""

    def check(self, cases):
        for spec, want in cases:
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec, KNOWN), want)

    def test_instructions_that_only_sound_negative_are_kept(self):
        self.check([
            ("1. Do not forget to update `README.md`.", ["README.md"]),
            ("1. Add a guard and leave a comment in `app.py`.", ["app.py"]),
            ("Modify `app.py`, and don't forget to update `tests/test_app.py`.",
             ["app.py", "tests/test_app.py"]),
            ("Avoid duplication: move the helper into `config.py` and update `app.py`.",
             ["app.py", "config.py"]),
            ("Do not modify `b.py`, but do update `app.py`.", ["app.py", "b.py"]),
            ("If the file is missing, do not fail: create `app.py`.", ["app.py"]),
            ("Do not create a new file: add it to `app.py`.", ["app.py"]),
            ("Do not add a helper module, put it in `app.py`.", ["app.py"]),
            ("Do not modify anything except `app.py`.", ["app.py"]),
            ("Don't touch files other than `app.py`.", ["app.py"]),
            ("Modify `app.py`: do not change the public signature.", ["app.py"])])

    def test_prose_between_two_code_spans_is_not_erased(self):
        self.check([
            ("1. In `load_config` (src/config.py) add `timeout`.", ["src/config.py"]),
            ("1. Update `Foo.bar` in app.py and `Baz.qux`.", ["app.py"]),
            ("Use `argparse` in app.py, not `sys.argv`.", ["app.py"]),
            ("Set `n` in `app.py`.", ["app.py"])])

    def test_a_do_not_list_does_not_swallow_later_steps(self):
        self.check([
            ("## Do NOT\nAdd new dependencies.\n## Steps\n1. Edit `app.py`.", ["app.py"]),
            ("Do NOT:\n- touch `b.py`\n\n- Edit `app.py`.", ["app.py"])])

    def test_common_ways_of_forbidding_a_file(self):
        forbidden = [
            "## 4. Do NOT\n- Modify `config.py`.",
            "## Do NOT (likely wrong turns)\n- Rewrite `config.py`.",
            "## Don'ts\n- Modify `config.py`.",
            "Do NOT do any of the following:\n- Modify `config.py`.",
            "2) Do not modify `config.py`.",
            "`config.py` must not be modified.",
            "Keep `config.py` unchanged.",
            "- `config.py`: do not touch.",
            "- `config.py` (do not edit)",
            "Do not create, modify or delete `config.py`.",
            "<do_not>\n- Modify `config.py`.\n</do_not>",
            "<constraints>\n- No changes to `config.py`.\n</constraints>"]
        self.check([("Edit `app.py`.\n\n" + f, ["app.py"]) for f in forbidden])

    def test_commands_outside_shell_fences(self):
        self.check([
            ("Edit `app.py`.\nRun: python3 -m pytest tests/test_app.py", ["app.py"]),
            ("Edit `app.py`.\n```\npython3 -m pytest tests/test_app.py\n```", ["app.py"])])


class SpecPathsClauses(unittest.TestCase):
    def test_a_prohibition_stops_at_a_when_clause(self):
        for spec in ("Do not remove the guard when you edit `app.py`.",
                     "Do not create a new module when `app.py` already has one. Extend it."):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec, KNOWN), ["app.py"])

    def test_should_not_change(self):
        self.assertEqual(I.spec_paths("Edit `app.py`. `config.py` should not change.", KNOWN),
                         ["app.py"])

    def test_long_lines_do_not_stall_the_parser(self):
        import time
        start = time.monotonic()
        I.spec_paths(", ".join(["a.py"] * 4000) + " must not be modified", KNOWN)
        I.spec_paths("a." * 4000 + " unchanged", KNOWN)
        self.assertLess(time.monotonic() - start, 1.5)


class SpecPathsNeverLosesAFile(unittest.TestCase):
    """Second review: mixed sentences must keep every path in them."""

    def test_how_not_to_edit_a_file_does_not_drop_it(self):
        for spec in ("Fix the bug in `app.py`: do not refactor.",
                     "1. Edit `app.py` (do not rewrite).",
                     "1. Refactor; the public API of `app.py` must remain unchanged.",
                     "1. Update `app.py` - do not rename.",
                     "2. Do not create a second parser, extend the one in `app.py`.",
                     "Do not hardcode the values, move them into these files:\n- `app.py`",
                     "bash handling in `app.py` needs a guard."):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec, KNOWN), ["app.py"])

    def test_a_following_instruction_is_not_part_of_the_verb_list(self):
        for spec in ("Do not refactor, edit `app.py`.", "Do not rename and update `app.py`."):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec, KNOWN), ["app.py"])

    def test_an_instruction_ending_in_a_colon_is_not_a_do_not_title(self):
        spec = ("1. Edit `app.py`.\n2. Don't stop there; also update these:\n"
                "   - `tests/test_app.py`\n   - `README.md`")
        self.assertEqual(I.spec_paths(spec, KNOWN),
                         ["README.md", "app.py", "tests/test_app.py"])

    def test_a_do_not_list_under_a_bullet_ends_at_the_next_bullet(self):
        spec = "- **Do NOT:**\n  - Modify `config.py`.\n- Edit `app.py`."
        self.assertEqual(I.spec_paths(spec, KNOWN), ["app.py"])

    def test_more_ways_of_forbidding_a_file(self):
        for forbidding in (
                "Do NOT: reformat `config.py`.",
                "Do not make changes to `config.py`.",
                "<constraints>\n- Do NOT modify:\n  - `config.py`\n</constraints>",
                "Files you must not modify:\n- `config.py`",
                "- **Do NOT:**\n  - Modify `config.py`.",
                "R2. The change shall not modify `config.py`."):
            with self.subTest(forbidding):
                self.assertEqual(I.spec_paths("Edit `app.py`.\n\n" + forbidding, KNOWN),
                                 ["app.py"])

    def test_a_mixed_prohibition_stays_counted(self):
        """Known limit, on purpose: never cut a sentence that might ask for work."""
        for spec in ("Do NOT add features or modify `config.py`.",
                     "Do not modify other modules (e.g. `config.py`)."):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec, KNOWN), ["config.py"])

    def test_runs_of_spaces_do_not_stall_the_parser(self):
        import time
        start = time.monotonic()
        for spec in ("do not" + " " * 20000 + "x", "`a.py`" + " " * 20000 + "x"):
            I.spec_paths(spec, KNOWN)
        self.assertLess(time.monotonic() - start, 1.5)


class SpecOnDisk(CheckCase):
    def named(self, spec):
        return I.snapshot(self.proj, self.cache, spec=spec, with_tests=False)["spec_files"]

    def test_existing_files_without_an_extension_are_named(self):
        self.write("LICENSE", "x\n")
        self.write("scripts/pre-commit", "x\n")
        self.assertEqual(self.named("Edit `LICENSE` and `scripts/pre-commit`."),
                         ["LICENSE", "scripts/pre-commit"])

    def test_absolute_paths_inside_the_project_are_named(self):
        self.assertEqual(self.named(f"Edit `{self.proj}/app.py`."), ["app.py"])

    def test_a_new_file_in_a_folder_with_a_space_is_named(self):
        self.write("my app/old.py", "x\n")
        self.assertEqual(self.named("Create `my app/new.py`. Check with `cat my app/new.py`."),
                         ["my app/new.py"])

    def test_a_work_order_followed_by_no_change_is_not_ok(self):
        I.snapshot(self.proj, self.cache, spec="Make the retry logic better.",
                   with_tests=False)
        code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
        self.assertEqual(code, 1, out)
        self.assertIn("nothing changed", out.strip().splitlines()[-1])


if __name__ == "__main__":
    unittest.main()
