"""The FILES: list: what --check requires when a work order states it outright.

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


def order(files, do_not="Do NOT touch `keep.py`."):
    return ("1. Edit `app.py`.\n\nFILES:\n" + files + "\n\n## VERIFICATION\n"
            "Run `git diff --stat`.\n\n" + do_not)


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
        self.assertIn("! keep.py", out)

    def test_skipping_a_listed_file_fails(self):
        code, out = self.run_check(order("- app.py\n- src/new.py"), ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] src/new.py", out)

    def test_a_file_the_list_forgot_is_still_required(self):
        spec = order("- app.py").replace("Run `git diff --stat`.",
                                         "Add a NEW test `tests/test_bug.py`.")
        code, out = self.run_check(spec, ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn('[UNTOUCHED] tests/test_bug.py   <- not in the FILES list, '
                      'but named outside "Do NOT"', out)

    def test_none_does_not_excuse_a_file_the_steps_create(self):
        code, out = self.run_check("1. Create `src/new.py`.\n\nFILES: none", [])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] src/new.py", out)

    def test_a_listed_file_is_required_even_under_do_not(self):
        code, out = self.run_check(order("- app.py\n- keep.py"), ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)

    def test_a_file_that_is_only_read_counts_as_on_main(self):
        """The accepted cost: nothing outside "Do NOT" is ever excused."""
        code, out = self.run_check("1. Read `keep.py` and report.\n\nFILES: none", [])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)

    def test_none_with_no_change_passes_and_claims_nothing(self):
        spec = "Report the Python version.\n\nFILES: none\n\nDo NOT edit `app.py`."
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

    def test_a_cut_off_order_is_not_trusted_for_its_list(self):
        code, out = self.run_check(order("- app.py") + CUT, ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] keep.py", out)

    def test_a_forbidden_dot_folder_file_is_still_watched(self):
        self.write(".github/ci.yml", "on: push\n")
        spec = order("- app.py", "Do NOT edit `.github/ci.yml`.")
        code, out = self.run_check(spec, ["app.py"])
        self.assertEqual(code, 0, out)
        code, out = self.run_check(spec, ["app.py", ".github/ci.yml"])
        self.assertEqual(code, 1, out)
        self.assertIn("! .github/ci.yml", out)

    def test_a_listed_dot_file_is_watched(self):
        self.write(".gitignore", "a\n")
        code, out = self.run_check(order("- .gitignore", ""), [".gitignore"])
        self.assertIn("[changed]   .gitignore", out)

    def test_snap_and_check_from_the_command_line(self):
        reply = order("- app.py") + "\nPaste the output VERBATIM."
        with mock.patch.object(main, "expand", return_value=reply):
            code, out = self.cli("-c", str(self.proj), "--snap", "--no-tests", "edit app")
        self.assertEqual(code, 0, out)
        self.write("app.py", "x = 2\n")
        code, out = self.cli("-c", str(self.proj), "--check", "--no-tests")
        self.assertEqual(code, 0, out)
        self.assertIn('(the FILES list, plus files named outside "Do NOT")', out)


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


class Prohibitions(unittest.TestCase):
    """What counts as "under Do NOT". Anything unsure stays required, as on main."""

    def left(self, text):
        return I.spec_paths(I.outside_do_not(text))

    def test_sections_and_sentences_that_prohibit(self):
        for text in ("Do NOT touch `k.py`.",
                     "Do not edit `k.py` to make the tests pass.",
                     "- **Do NOT** rewrite `k.py`",
                     "1. Fix it. Don't change `k.py`.",
                     "## Do NOT\n- Modify `k.py`.",
                     "Do NOT:\n\n- edit `k.py`\n\n- touch `pkg/k.py`",
                     "**Do NOT:**\n1. touch `k.py`\n2. touch `pkg/k.py`",
                     "## Do NOT\nRewrite `k.py`."):
            with self.subTest(text=text):
                self.assertEqual(self.left(text), [])

    def test_wording_that_asks_for_work_is_not_excused(self):
        for text in ("Do NOT forget to update `k.py`.",
                     "Do not skip `k.py`.",
                     "Do NOT leave `k.py` untested.",
                     "Do NOT commit without updating `k.py`.",
                     "Do NOT touch anything except `k.py`.",
                     "Do NOT edit any file other than `k.py`.",
                     "Do NOT only patch the caller, fix `k.py`.",
                     "Do NOT:\n- forget `k.py`",
                     "## Do NOT\n- Rename it. Update `k.py` too.",
                     "Edit `k.py`, do not rename it."):
            with self.subTest(text=text):
                self.assertEqual(self.left(text), ["k.py"])

    def test_only_one_plain_ban_is_excused(self):
        """A second clause, an exception or another verb may be asking for work."""
        for text in ("Do NOT patch the test, fix `k.py`.",
                     "Do NOT edit `a.py` alone, update `k.py` too.",
                     "Do NOT edit `a.py`, add the helper to `k.py`.",
                     "Do NOT inline the helper (create `k.py` for it).",
                     "Do NOT hardcode the value: define it in `k.py`.",
                     "Do NOT edit `a.py` - put the change in `k.py`.",
                     "Do NOT edit `a.py` \u2014 put the change in `k.py`.",
                     "Do NOT edit `a.py` but do add `k.py`.",
                     "Do NOT edit `a.py` and add `k.py`.",
                     "## Do NOT\n- Patch the caller, fix `k.py`.",
                     "Do NOT touch anything but `k.py`.",
                     "Do NOT change files outside `k.py`.",
                     "Do NOT touch files apart from `k.py`.",
                     "Do NOT touch files aside from `k.py`.",
                     "Do NOT add the helper anywhere else than `k.py`.",
                     "Do NOT ever skip `k.py`.",
                     "Do NOT ignore `k.py`.",
                     "Do NOT overlook the new test `k.py`.",
                     "Do NOT report success if `k.py` is missing.",
                     "Do NOT finish while `k.py` is absent.",
                     "Do NOT assume `k.py` already exists.",
                     "Do NOT run `git add . && git commit`. Add the test in `k.py`.",
                     "Do NOT use `a(); b()` here. Add the test in `k.py`.",
                     "## Do NOT\n- `k.py` must be updated too."):
            with self.subTest(text=text):
                self.assertIn("k.py", self.left(text))

    def test_common_prohibition_layouts(self):
        for text in ("**Do NOT:** edit `k.py`.",
                     "Do NOT modify:\n- `k.py`",
                     "Do NOT touch:\n\n- `k.py`\n- `pkg/k.py`",
                     "## Do NOT section\n- Edit `k.py`.",
                     "## Don't\n- Edit `k.py`.",
                     "5. Do NOT:\n   - edit `k.py`",
                     "Do NOT edit `k.py`, `pkg/k.py`, or `z.py`.",
                     "Do NOT touch `k.py` (generated).",
                     "Do NOT edit the read-only `k.py`."):
            with self.subTest(text=text):
                self.assertEqual(self.left(text), [])

    def test_long_lines_do_not_stall(self):
        start = time.perf_counter()
        self.left("Do not" + " " * 40000 + "x")
        self.left("#" + " " * 40000 + "x")
        self.left("Do NOT edit `a.py`" + " " * 40000 + "`b.py`")
        self.assertLess(time.perf_counter() - start, 1)

    def test_the_section_ends_where_the_list_ends(self):
        head = "## Do NOT\n- Modify `a.py`.\n"
        for tail in ("\n## VERIFICATION\nRun `k.py`", "\nVERIFICATION:\n- run `k.py`",
                     "\n1. Update `k.py`.", "Then update `k.py`.", "  - and add `k.py`",
                     "\nFILES:\n- `k.py`"):
            with self.subTest(tail=tail):
                self.assertEqual(self.left(head + tail), ["k.py"])

    def test_a_prohibition_keeps_the_rest_of_its_line(self):
        self.assertEqual(self.left("Do NOT edit `a.py`; add the test in `k.py`."), ["k.py"])


class Lint(unittest.TestCase):
    def test_a_numbered_list_is_not_read_as_steps(self):
        text = ("1. Read `app.py`.\n2. Read `b.py`.\n3. Create `new.py`.\n\n"
                "FILES:\n1. `new.py`\n\n## VERIFICATION\nVERBATIM")
        index = {"files": {"app.py": {}, "b.py": {}}}
        self.assertEqual(I.lint_plan(text, index), [])


class Prompts(unittest.TestCase):
    def test_every_front_end_asks_for_the_list(self):
        for mod in (main, web, server):
            for name in ("SYSTEM", "SYSTEM_DEEP"):
                with self.subTest(module=mod.__name__, prompt=name):
                    self.assertIn("headed exactly `FILES:`", getattr(mod, name))
                    self.assertIn("`FILES: none`", getattr(mod, name))

    def test_the_requirements_shape_names_the_list_rule(self):
        o = S.normalize({"shape": "requirements"})
        self.assertIn("rules 1 to 3b", S.system_prompt(server.SYSTEM, o))

    def test_styles_that_cannot_carry_one_say_so(self):
        for shape in ("stages", "single", "four_gate"):
            with self.subTest(shape=shape):
                self.assertIn("Do not write a FILES: section",
                              S.system_prompt(server.SYSTEM, S.normalize({"shape": shape})))
        for shape in ("fix_writing", "image"):
            with self.subTest(shape=shape):
                self.assertNotIn("FILES",
                                 S.system_prompt(server.SYSTEM, S.normalize({"shape": shape})))


if __name__ == "__main__":
    unittest.main()
