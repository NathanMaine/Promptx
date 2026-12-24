"""The FILES: and LEAVE UNCHANGED: lists: what --check requires and excuses.

Run:  python3 -m unittest discover -s tests -v
Stdlib only, no network. A list that cannot be read in full must be ignored,
because a half-read list excuses work the order asked for.
"""

import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import main  # noqa: E402
import promptx_index as I  # noqa: E402
import promptx_styles as S  # noqa: E402
import server  # noqa: E402
import web  # noqa: E402
from test_check import CheckCase  # noqa: E402

CUT = ("\n\n**WARNING: this work order was CUT OFF at the token limit "
       "and is incomplete.**")


def order(files, keep="- keep.py", do_not="Do NOT touch `keep.py`."):
    kept = "" if keep is None else "LEAVE UNCHANGED:\n" + keep + "\n\n"
    return ("1. Edit `app.py`.\n\nFILES:\n" + files + "\n\n" + kept +
            "## VERIFICATION\nRun `git diff --stat`.\n\n" + do_not)


class Verdict(CheckCase):
    def setUp(self):
        super().setUp()
        self.write("keep.py", "k = 1\n")

    def run_check(self, spec, changes):
        """Snapshot with `spec`, apply `changes`, run --check."""
        I.snapshot(self.proj, self.cache, spec=spec, with_tests=False)
        for rel in changes:
            self.write(rel, "changed = True\n")
        return self.cli("-c", str(self.proj), "--check", "--no-tests")

    def test_obeying_do_not_passes(self):
        code, out = self.run_check(order("- app.py"), ["app.py"])
        self.assertEqual(code, 0, out)
        self.assertIn("NOT REQUIRED (1)", out)
        self.assertIn("? keep.py", out)

    def test_breaking_do_not_fails(self):
        code, out = self.run_check(order("- app.py"), ["app.py", "keep.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("! keep.py   <- on the LEAVE UNCHANGED list", out)

    def test_skipping_a_listed_file_fails(self):
        code, out = self.run_check(order("- app.py\n- src/new.py"), ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] src/new.py", out)

    def test_a_file_on_neither_list_is_still_required(self):
        spec = order("- app.py").replace("Run `git diff --stat`.",
                                         "Add a NEW test `tests/test_bug.py`.")
        code, out = self.run_check(spec, ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] tests/test_bug.py   <- on neither list, "
                      "but named in the order", out)

    def test_wording_under_do_not_never_excuses_a_file(self):
        """Each of these asks for src/k.py, and reading the English dropped it."""
        for line in ("**Do NOT edit `keep.py`.** Add the regression test in `src/k.py`.",
                     "Do NOT edit `keep.py` because the fix belongs in `src/k.py`.",
                     "Do NOT edit `keep.py` -- put the change in `src/k.py`.",
                     "Do NOT rewrite `src/k.py` (append a new section).",
                     "Do NOT touch `src/k.py`."):
            for keep in (None, "- keep.py"):
                with self.subTest(line=line, keep=keep):
                    I.snapshot(self.proj, self.cache, with_tests=False,
                               spec=order("- app.py", keep, line))
                    self.write("app.py", f"# {line} {keep}\n")
                    code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
                    self.assertEqual(code, 1, out)
                    self.assertIn("[UNTOUCHED] src/k.py", out)

    def test_none_does_not_excuse_a_file_the_steps_create(self):
        code, out = self.run_check("1. Create `src/new.py`.\n\nFILES: none\n\n"
                                   "LEAVE UNCHANGED: none", [])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] src/new.py", out)

    def test_a_listed_file_is_required_even_if_also_left_unchanged(self):
        code, out = self.run_check(order("- app.py\n- keep.py"), ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)

    def test_a_file_that_is_only_read_is_excused_when_listed(self):
        spec = "1. Read `keep.py` and report.\n\nFILES: none\n\nLEAVE UNCHANGED:\n- keep.py"
        code, out = self.run_check(spec, [])
        self.assertEqual(code, 0, out)
        self.assertIn("lists no files", out.splitlines()[-1])
        self.assertNotIn("files changed", out.splitlines()[-1])

    def test_none_with_a_change_fails(self):
        code, out = self.run_check("Report only.\n\nFILES: none", ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("! app.py", out)

    def test_without_a_list_every_mentioned_file_still_counts(self):
        spec = "1. Edit `app.py`.\n\nDo NOT touch `keep.py`."
        code, out = self.run_check(spec, ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)
        self.assertIn("no readable FILES list", out)

    def test_leave_unchanged_without_a_files_list_excuses_nothing(self):
        spec = "1. Edit `app.py`.\n\nLEAVE UNCHANGED:\n- `keep.py`"
        code, out = self.run_check(spec, ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)

    def test_a_missing_or_unreadable_leave_unchanged_list_excuses_nothing(self):
        for keep in (None, "- keep.py (except the header)", "- the tests",
                     "- keep.py\nBut do update these:\n- src/k.py"):
            with self.subTest(keep=keep):
                I.snapshot(self.proj, self.cache, with_tests=False,
                           spec=order("- app.py", keep))
                self.write("app.py", f"# {keep!r}\n")
                code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
                self.assertEqual(code, 1, out)
                self.assertIn("[UNTOUCHED] keep.py", out)
                self.assertIn("no readable LEAVE UNCHANGED list", out)

    def test_a_cut_off_order_is_not_trusted_for_its_lists(self):
        code, out = self.run_check(order("- app.py") + CUT, ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)

    def test_an_unchanged_file_is_watched_wherever_it_is(self):
        """Dot-folders and dot-files are only watched when the order names them."""
        for rel in (".github/ci.yml", ".env"):
            with self.subTest(rel=rel):
                self.write(rel, "a\n")
                spec = order("- app.py", "- " + rel, "")
                I.snapshot(self.proj, self.cache, spec=spec, with_tests=False)
                self.write("app.py", f"# {rel}\n")
                code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
                self.assertEqual(code, 0, out)
                self.write(rel, "changed\n")
                code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
                self.assertEqual(code, 1, out)
                self.assertIn("! " + rel, out)

    def test_a_file_that_must_not_be_created(self):
        spec = order("- app.py", "- requirements.txt", "Do NOT create `requirements.txt`.")
        code, out = self.run_check(spec, ["app.py"])
        self.assertEqual(code, 0, out)
        code, out = self.run_check(spec, ["app.py", "requirements.txt"])
        self.assertEqual(code, 1, out)
        self.assertIn("! requirements.txt", out)

    def test_a_listed_dot_file_is_watched(self):
        self.write(".gitignore", "a\n")
        code, out = self.run_check(order("- .gitignore", None, ""), [".gitignore"])
        self.assertIn("[changed]   .gitignore", out)

    def test_snap_and_check_from_the_command_line(self):
        reply = order("- app.py") + "\nPaste the output VERBATIM."
        with mock.patch.object(main, "expand", return_value=reply):
            code, out = self.cli("-c", str(self.proj), "--snap", "--no-tests", "edit app")
        self.assertEqual(code, 0, out)
        self.write("app.py", "x = 2\n")
        code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
        self.assertEqual(code, 0, out)
        self.assertIn("(the FILES list, plus files named that are not on "
                      "LEAVE UNCHANGED)", out)


class Parser(unittest.TestCase):
    def read(self, text, **kw):
        return I.files_list(text, **kw)

    def assertUnread(self, *texts):
        for text in texts:
            with self.subTest(text=text):
                self.assertIsNone(self.read(text))

    def test_the_shapes_a_model_writes(self):
        for body in ("- a.py\n- src/b.py", "- `a.py`\n- `src/b.py`", "* a.py\n* src/b.py",
                     "1. a.py\n2. src/b.py", "- ./a.py\n\n- src/b.py:12",
                     "- a.py (new)\n- src/b.py: modified",
                     "- `a.py` - delete\n- **`src/b.py`**"):
            with self.subTest(body=body):
                self.assertEqual(self.read("FILES:\n" + body), ["a.py", "src/b.py"])

    def test_heading_dressing_and_inline_forms(self):
        for head in ("FILES:\n", "**FILES:**\n", "## FILES\n", "### FILES:\n\n"):
            with self.subTest(head=head):
                self.assertEqual(self.read(head + "- a.py"), ["a.py"])
        self.assertEqual(self.read("FILES: `a.py`, `src/b.py`"), ["a.py", "src/b.py"])
        for none in ("FILES: none", "FILES: None.", "FILES: none (read-only audit)",
                     "FILES:\n- none", "**FILES:** none"):
            with self.subTest(none=none):
                self.assertEqual(self.read(none), [])

    def test_names_without_an_extension(self):
        self.assertEqual(self.read("FILES:\n- Makefile\n- Dockerfile\n- .gitignore"),
                         [".gitignore", "Dockerfile", "Makefile"])

    def test_absolute_paths_inside_the_project(self):
        self.assertEqual(self.read("FILES:\n- /work/p/a.py", root="/work/p"), ["a.py"])
        self.assertIsNone(self.read("FILES:\n- /etc/hosts", root="/work/p"))

    def test_where_the_list_ends(self):
        for tail in ("\n\n## VERIFICATION\n- run it", "\nVERIFICATION:\n- run it",
                     "\n\nDo NOT:\n- touch `z.py`", "\n\n**Do NOT** touch `z.py`.",
                     "\n</steps>\n\n<verification>\nrun it\n</verification>",
                     "\n\nSTOP RULES\nWARNING: x", "\n\n---\n\n## VERIFICATION",
                     "\n\n## Verification (paste output)", "\nDO NOT:\n- touch `z.py`",
                     "\n\nLEAVE UNCHANGED:\n- z.py", "\n\n## LEAVE UNCHANGED\n- `z.py`",
                     "\n**LEAVE UNCHANGED:** none", "\nLEAVE UNCHANGED: `z.py`",
                     I.lint_block(["`z.py` is odd"])):
            with self.subTest(tail=tail):
                self.assertEqual(self.read("FILES:\n- a.py" + tail), ["a.py"])

    def test_a_list_that_cannot_be_read_in_full_is_ignored(self):
        self.assertUnread(
            "FILES:\n- a.py\n- the tests",
            "FILES:\n- a.py, b.py",
            "FILES:\n- a.py and b.py",
            "FILES:\n- a.py (and b.py)",
            "FILES:\n- a.py: also update b.py",
            "FILES:\n- a.py\n  - add a function",
            "FILES:\n- a.py\nAlso:\n- b.py",
            "FILES:\n- a.py\n\nb.py",
            "FILES:\n- a.py\n\n1. b.py",
            "FILES:\n- src/",
            "FILES:\n- src/*.py",
            "FILES:\n- ../a.py",
            "FILES:\n- ~/a.py",
            "FILES:\n- N/A",
            "FILES:\n- none\n- a.py",
            "FILES:\n```\na.py\n```",
            "FILES:\n- a.py\n```\nb.py\n```",
            "FILES:\n\n## VERIFICATION",
            "FILES: a.py, b.py",
            "FILES:")

    def test_nothing_after_the_entries_is_silently_dropped(self):
        more = "- tests/test_app.py"
        self.assertUnread(
            "FILES:\n- app.py\n\n### Tests\n" + more,
            "FILES:\n- app.py\n# tests\n" + more,
            "FILES:\n- app.py\nVerification tests (new):\n" + more,
            "FILES:\n- app.py\n\n## Verification tests\n" + more,
            "FILES:\n- app.py\nDo not forget the tests:\n" + more,
            "FILES:\n- app.py\nDo NOT forget these:\n" + more,
            "FILES:\n- app.py\nDo NOT forget these\n" + more,
            "FILES:\n- app.py\n\n## Step 2\nEdit `b.py`.",
            "FILES:\n- none\n\n### Tests\n" + more)
        self.assertEqual(self.read("FILES:\n- app.py\n\n---\n\n" + more),
                         ["app.py", "tests/test_app.py"])

    def test_only_a_prohibition_sentence_ends_the_list(self):
        more = "\n- tests/t.py"
        self.assertUnread(
            "FILES:\n- app.py\nDo NOT forget the test below." + more,
            "FILES:\n- none\nDo NOT forget to create `tests/t.py`.",
            "FILES:\n- app.py\nDo NOT forget to also update `README.md`.",
            "FILES:\n- app.py\nDo NOT skip `tests/t.py`; it is new.")
        for line in ("Do NOT touch `keep.py`.", "**Do NOT** edit `keep.py`."):
            with self.subTest(line=line):
                self.assertEqual(self.read("FILES:\n- app.py\n\n" + line), ["app.py"])

    def test_more_paths_after_a_section_name_discard_the_list(self):
        for head in ("Verification (tests):", "## Verification (test files)",
                     "Verification: also update these", "</steps>",
                     "Do NOT (under any circumstances) skip:"):
            with self.subTest(head=head):
                self.assertUnread(f"FILES:\n- app.py\n{head}\n\n- tests/t.py")
        self.assertEqual(
            self.read("FILES:\n- app.py\n\n## VERIFICATION\n- `git diff --stat`"), ["app.py"])

    def test_verification_commands_do_not_discard_the_list(self):
        for command in ("`pytest`", "`mypy`", "`./run_tests.sh`"):
            for head in ("## VERIFICATION", "VERIFICATION:", "**Verification**"):
                with self.subTest(command=command, head=head):
                    self.assertEqual(
                        self.read(f"FILES:\n- app.py\n\n{head}\n- {command}"), ["app.py"])

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs file permissions")
    def test_a_folder_that_cannot_be_read_does_not_crash(self):
        with tempfile.TemporaryDirectory() as d:
            locked = pathlib.Path(d) / "locked"
            locked.mkdir()
            locked.chmod(0)
            try:
                self.assertIsNone(self.read("FILES:\n- locked/a.py", root=d))
            finally:
                locked.chmod(0o700)

    def test_none_with_an_exception_is_not_none(self):
        for line in ("FILES: none (except README.md)", "FILES: none (only app.py changes)",
                     "FILES:\n- none (besides README.md)", "FILES: none (but the README)",
                     "FILES: none (read-only except the README)"):
            with self.subTest(line=line):
                self.assertIsNone(self.read(line))

    def test_a_note_that_may_name_a_second_file(self):
        for entry in ("app.py (and the README)", "app.py - also the CHANGELOG",
                      "app.py (and .gitignore)", "app.py: plus its test",
                      "app.py: add the parser"):
            with self.subTest(entry=entry):
                self.assertIsNone(self.read("FILES:\n- " + entry))

    def test_punctuation_is_not_part_of_a_path(self):
        for entry in ("app.py;", '"app.py"', "'app.py'", "[app.py]", "_app.py_", "app.py!",
                      "app.py;b.py", "app.py+b.py", "`app.py;b.py`"):
            with self.subTest(entry=entry):
                self.assertIsNone(self.read("FILES:\n- " + entry))
        self.assertEqual(self.read("FILES:\n- app/[id]/page.tsx\n- pkg/__init__.py"),
                         ["app/[id]/page.tsx", "pkg/__init__.py"])

    def test_oversized_lines_neither_crash_nor_stall(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(self.read("FILES:\n- " + "a" * 300 + ".py", root=d))
        start = time.perf_counter()
        self.read("FILES" + " " * 40000 + "x")
        self.read("FILES:\n- a" + " " * 40000 + "x")
        self.assertLess(time.perf_counter() - start, 1)

    def test_things_that_are_not_the_list(self):
        self.assertUnread("", "1. Edit `a.py`.", "Files:\n- a.py",
                          "FILES to change are below.\n- a.py")

    def test_more_than_one_list_is_ignored(self):
        self.assertUnread("FILES:\n- a.py\n\n## VERIFICATION\n\nFILES:\n- b.py")

    def test_chained_stages_are_ignored(self):
        """One stage's list would excuse every other stage's file."""
        self.assertUnread("### Stage 1: page\nFILES:\n- a.html\n\n### Stage 2: style")


class LeaveUnchanged(unittest.TestCase):
    def read(self, text, **kw):
        return I.unchanged_list(text, **kw)

    def test_the_shapes_a_model_writes(self):
        for body in ("- a.py\n- src/b.py", "- `a.py`\n- `src/b.py`", "1. a.py\n2. src/b.py",
                     "* **`a.py`**\n* ./src/b.py"):
            with self.subTest(body=body):
                self.assertEqual(self.read("LEAVE UNCHANGED:\n" + body), ["a.py", "src/b.py"])
        self.assertEqual(self.read("LEAVE UNCHANGED: `a.py`, `src/b.py`"), ["a.py", "src/b.py"])
        for none in ("LEAVE UNCHANGED: none", "## LEAVE UNCHANGED\n- none"):
            with self.subTest(none=none):
                self.assertEqual(self.read(none), [])

    def test_it_sits_between_the_files_list_and_the_verification(self):
        self.assertEqual(self.read(order("- app.py", "- keep.py\n- z.py")), ["keep.py", "z.py"])
        self.assertEqual(self.read("LEAVE UNCHANGED:\n- z.py\n\nFILES:\n- app.py"), ["z.py"])

    def test_anything_short_of_a_whole_file_discards_the_list(self):
        """A note or a suffix means the ban is partial, so the file is not excused."""
        for body in ("- a.py (tests only)", "- a.py (new)", "- a.py: modified",
                     "- a.py - delete", "- a.py::test_old", "- `a.py::test_old`",
                     "- a.py:12", "- `a.py:12`", "- tests/", "- src/*.py", "- the tests",
                     "- a.py and b.py", "- a.py\n  - except the header",
                     "- a.py\nExcept:\n- b.py", "- a.py\n\n### Update\n- b.py"):
            with self.subTest(body=body):
                self.assertIsNone(self.read("LEAVE UNCHANGED:\n" + body))

    def test_what_is_not_the_list(self):
        for text in ("", "Do NOT touch `a.py`.", "Leave unchanged:\n- a.py",
                     "LEAVE UNCHANGED except:\n- a.py", "LEAVE UNCHANGED: none\n- a.py",
                     "LEAVE UNCHANGED:\n- a.py\n\nLEAVE UNCHANGED:\n- b.py",
                     "### Stage 1\nLEAVE UNCHANGED:\n- a.py",
                     "LEAVE UNCHANGED:\n- a.py" + CUT):
            with self.subTest(text=text):
                self.assertIsNone(self.read(text))

    def test_oversized_lines_do_not_stall(self):
        start = time.perf_counter()
        self.read("LEAVE UNCHANGED" + " " * 40000 + "x")
        self.read("LEAVE UNCHANGED:\n- a" + " " * 40000 + "x")
        self.read("FILES:\n- a.py\nLEAVE UNCHANGED" + " " * 40000 + "x")
        self.assertLess(time.perf_counter() - start, 1)


class Lint(unittest.TestCase):
    def test_a_numbered_list_is_not_read_as_steps(self):
        text = ("1. Read `app.py`.\n2. Read `b.py`.\n3. Create `new.py`.\n\n"
                "FILES:\n1. `new.py`\n\n## VERIFICATION\nVERBATIM")
        index = {"files": {"app.py": {}, "b.py": {}}}
        self.assertEqual(I.lint_plan(text, index), [])

    def test_leave_unchanged_entries_are_not_plan_steps(self):
        index = {"files": {"app.py": {}}}
        for body in ("- `secrets/local.yml`", "1. `secrets/local.yml`\n2. `app.py`"):
            with self.subTest(body=body):
                text = ("1. Edit `app.py`.\n\nLEAVE UNCHANGED:\n" + body +
                        "\n\n## VERIFICATION\nVERBATIM")
                self.assertEqual(I.lint_plan(text, index), [])


class Prompts(unittest.TestCase):
    def test_every_front_end_asks_for_both_lists(self):
        for mod in (main, web, server):
            for name in ("SYSTEM", "SYSTEM_DEEP"):
                with self.subTest(module=mod.__name__, prompt=name):
                    self.assertIn("headed exactly `FILES:`", getattr(mod, name))
                    self.assertIn("`FILES: none`", getattr(mod, name))
                    self.assertIn("headed exactly `LEAVE UNCHANGED:`", getattr(mod, name))

    def test_the_requirements_shape_names_the_list_rule(self):
        o = S.normalize({"shape": "requirements"})
        self.assertIn("rules 1 to 3b", S.system_prompt(server.SYSTEM, o))

    def test_styles_that_cannot_carry_one_say_so(self):
        for shape in ("stages", "single", "four_gate"):
            with self.subTest(shape=shape):
                self.assertIn("Do not write a FILES: or LEAVE UNCHANGED: section",
                              S.system_prompt(server.SYSTEM, S.normalize({"shape": shape})))
        for shape in ("fix_writing", "image"):
            with self.subTest(shape=shape):
                self.assertNotIn("FILES",
                                 S.system_prompt(server.SYSTEM, S.normalize({"shape": shape})))


if __name__ == "__main__":
    unittest.main()
