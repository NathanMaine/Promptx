"""The FILES: list: what --check requires when a work order states it outright.

Run:  python3 -m unittest discover -s tests -v
Stdlib only, no network. A list that cannot be read in full must be ignored,
because a half-read list excuses work the order asked for.
"""

import pathlib
import sys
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
        self.assertIn("ALSO MENTIONED", out)
        self.assertIn("keep.py", out)

    def test_breaking_do_not_fails(self):
        code, out = self.run_check(order("- app.py"), ["app.py", "keep.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("! keep.py", out)

    def test_skipping_a_listed_file_fails(self):
        code, out = self.run_check(order("- app.py\n- src/new.py"), ["app.py"])
        self.assertEqual(code, 1, out)
        self.assertIn("[UNTOUCHED] src/new.py", out)

    def test_none_with_no_change_passes_and_claims_nothing(self):
        spec = order("- none", "Do NOT edit `app.py`.")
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
        self.assertIn("from the FILES list", out)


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
                     "- a.py (new)\n- src/b.py: add the parser",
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
                     "\n\nDo NOT:\n- touch `z.py`", "\n\n**Do NOT** touch `z.py`",
                     "\n\nSTOP RULES\nWARNING: x", "\n\n---\nnotes",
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

    def test_things_that_are_not_the_list(self):
        self.assertUnread("", "1. Edit `a.py`.", "Files:\n- a.py",
                          "FILES to change are below.\n- a.py")

    def test_more_than_one_list_is_ignored(self):
        self.assertUnread("FILES:\n- a.py\n\n## VERIFICATION\n\nFILES:\n- b.py")

    def test_chained_stages_are_ignored(self):
        """One stage's list would excuse every other stage's file."""
        self.assertUnread("### Stage 1: page\nFILES:\n- a.html\n\n### Stage 2: style")


class Prompts(unittest.TestCase):
    def test_every_front_end_asks_for_the_list(self):
        for mod in (main, web, server):
            for name in ("SYSTEM", "SYSTEM_DEEP"):
                with self.subTest(module=mod.__name__, prompt=name):
                    self.assertIn("headed exactly `FILES:`", getattr(mod, name))
                    self.assertIn("`FILES: none`", getattr(mod, name))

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
