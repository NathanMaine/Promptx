"""Tests for --snap / --check: the verdict must never claim more than was observed.

Run:  python3 -m unittest discover -s tests -v
Stdlib only, no network. Uses temporary folders and real shell commands.
"""

import contextlib
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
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
        I.snapshot(self.proj, self.cache)          # no tests on disk: no test command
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


class TestCommandComesFromDisk(CheckCase):
    """The scan map is optional, so it cannot decide whether tests run."""

    def setUp(self):
        super().setUp()
        self.ran = []
        patcher = mock.patch.object(I, "run_tests", self.failing_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def failing_run(self, root, cmd, timeout=900):
        self.ran.append(cmd)
        return {"cmd": cmd, "returncode": 1, "summary": "1 failed", "output": ""}

    def check(self):
        code, out = self.cli("-c", str(self.proj), "--check")
        return code, out.strip().splitlines()[-1]

    def test_a_folder_that_was_never_scanned_still_runs_its_tests(self):
        self.write("tests/test_app.py", "def test_x():\n    assert False\n")
        I.snapshot(self.proj, self.cache, spec="Edit `app.py`.")
        self.write("app.py", "x = 2\n")
        code, verdict = self.check()
        self.assertEqual(code, 1, verdict)
        self.assertIn("tests are failing", verdict)
        self.assertEqual(self.ran, ["python3 -m pytest -q"] * 2)    # before, after

    def test_a_test_the_agent_added_after_a_scan_is_run(self):
        I.scan(self.proj, self.cache)
        I.snapshot(self.proj, self.cache, spec="Create `tests/test_app.py`.")
        self.write("tests/test_app.py", "def test_x():\n    assert False\n")
        code, verdict = self.check()
        self.assertEqual(code, 1, verdict)
        self.assertIn("tests are failing", verdict)

    def test_deleting_the_tests_does_not_stop_the_run(self):
        self.write("tests/test_app.py", "def test_x():\n    assert True\n")
        I.snapshot(self.proj, self.cache, spec="Delete `tests/test_app.py`.")
        (self.proj / "tests" / "test_app.py").unlink()
        code, verdict = self.check()
        self.assertEqual(code, 1, verdict)
        self.assertEqual(self.ran, ["python3 -m pytest -q"] * 2)


class WatchedFiles(CheckCase):
    """An edit nobody asked for must show, wherever an agent is likely to make it."""

    def snap(self):
        I.snapshot(self.proj, self.cache, spec="Edit `app.py`.", with_tests=False)

    def check(self, *changed):
        """(exit code, report) after the asked-for edit and these others."""
        for rel in ("app.py", *changed):
            self.write(rel, "changed by the agent\n")
        return self.cli("-c", str(self.proj), "--check", "--no-tests")

    def test_hidden_files_and_folders(self):
        rels = (".env", ".gitignore", ".github/workflows/ci.yml", ".vscode/tasks.json")
        for rel in rels:
            self.write(rel, "a\n")
        self.snap()
        code, out = self.check(*rels, ".github/workflows/new.yml")
        self.assertEqual(code, 1, out)
        for rel in (*rels, ".github/workflows/new.yml"):
            self.assertIn("! " + rel, out)

    def test_vendored_source_is_watched(self):
        self.write("vendor/lib.go", "a\n")
        self.snap()
        code, out = self.check("vendor/lib.go", "vendor/new.go")
        self.assertEqual(code, 1, out)
        self.assertIn("! vendor/lib.go", out)
        self.assertIn("! vendor/new.go", out)

    def test_what_builds_and_installs_write_is_named_not_judged(self):
        rels = ("build/out.py", "web/dist/b.js", "node_modules/p/i.js",
                "php/vendor/pkg/a.php", "vendor/bundle/gem.rb")
        for rel in (*rels, "php/vendor/composer/installed.json"):
            self.write(rel, "a\n")
        self.snap()
        code, out = self.check(*rels)
        self.assertEqual(code, 0, out)
        for folder in ("build/", "web/dist/", "node_modules/", "php/vendor/",
                       "vendor/bundle/"):
            self.assertIn(folder, out.split("NOT WATCHED")[1])

    def test_a_deleted_build_folder_is_still_named(self):
        self.write("dist/b.js", "a\n")
        self.snap()
        shutil.rmtree(self.proj / "dist")
        code, out = self.check()
        self.assertIn("are not judged): dist/", out)

    def test_tool_folders_are_not_judged_but_are_named(self):
        self.write(".husky/pre-commit", "a\n")
        self.write(".claude/settings.json", "a\n")
        self.snap()
        code, out = self.check(".claude/worktrees/f/a.py", ".husky/_/husky.sh",
                               ".worktrees/f/a.py", ".history/a.py", ".build/x",
                               ".dart_tool/x", ".jj/op")
        self.assertEqual(code, 0, out)
        for folder in (".claude/worktrees/", ".husky/_/", ".worktrees/", ".build/"):
            self.assertIn(folder, out.split("NOT WATCHED")[1])

    def test_a_marker_file_cannot_switch_off_a_config_folder(self):
        self.snap()
        code, out = self.check(".github/pyvenv.cfg", ".github/workflows/evil.yml")
        self.assertEqual(code, 1, out)
        self.assertIn("! .github/workflows/evil.yml", out)

    def test_only_a_real_virtual_environment_is_skipped(self):
        self.write("venv/pyvenv.cfg", "a\n")
        self.snap()
        code, out = self.check("venv/lib/site.py")
        self.assertEqual(code, 0, out)
        code, out = self.check("src/venv/evil.py")
        self.assertEqual(code, 1, out)
        self.assertIn("! src/venv/evil.py", out)

    def test_every_skipped_folder_is_named(self):
        for i in range(14):
            self.write(f"p{i:02}/dist/b.js", "a\n")
        self.snap()
        code, out = self.check()
        for i in range(14):
            self.assertIn(f"p{i:02}/dist/", out)

    def test_hand_written_hidden_folders(self):
        rels = (".githooks/pre-push", ".gitea/workflows/ci.yml", ".forgejo/ci.yml",
                ".woodpecker/ci.yml", ".yarn/releases/yarn.cjs", "app/.server/db.ts",
                ".vitepress/config.ts", ".well-known/security.txt",
                ".claude-plugin/plugin.json", ".agents/a.md")
        for rel in rels:
            self.write(rel, "a\n")
        self.snap()
        code, out = self.check(*rels)
        self.assertEqual(code, 1, out)
        for rel in rels:
            self.assertIn("! " + rel, out)

    def test_a_folder_watched_at_the_snapshot_stays_watched(self):
        self.write("vendor/lib.go", "a\n")
        self.write("env_config/prod.yaml", "a\n")
        self.snap()
        code, out = self.check("vendor/composer/installed.json", "vendor/evil.go",
                               "env_config/pyvenv.cfg", "env_config/evil.yaml")
        self.assertEqual(code, 1, out)
        self.assertIn("! vendor/evil.go", out)
        self.assertIn("! env_config/evil.yaml", out)

    def test_naming_one_file_in_a_build_folder_does_not_judge_the_rest(self):
        self.write("build/gen.py", "a\n")
        self.write("build/out.js", "a\n")
        I.snapshot(self.proj, self.cache, with_tests=False,
                   spec="Edit `app.py` and `build/gen.py`.")
        code, out = self.check("build/gen.py", "build/out.js", "build/new.js")
        self.assertEqual(code, 0, out)

    def test_what_tools_write_as_they_run_is_not_a_change(self):
        self.write(".coverage", "a\n")
        self.snap()
        code, out = self.check(
            ".coverage", ".coverage.host.1", ".DS_Store", ".eslintcache",
            ".aider.chat.history.md", ".aider.tags.cache.v4/tags", ".app.py.swp",
            ".pytest_cache/v/lastfailed", ".mypy_cache/x", ".cache/x", ".idea/workspace.xml",
            "__pycache__/a.pyc", "node_modules/p/i.js", ".venv/x.py", ".env-3.12/pyvenv.cfg",
            "._app.py", ".app.py.swx", ".dmypy.json", ".testmondata", ".rspec_status",
            ".phpunit.result.cache", ".stylelintcache", ".prettiercache",
            ".claude/scheduled_tasks.lock", ".claude/agent-memory/m.md",
            ".claude/ralph-loop.local.md", ".cargo/registry/x", ".yarn/cache/x.zip",
            ".yarn/install-state.gz", ".vitepress/cache/x", "env/conda-meta/history",
            "env/lib/site.py")
        self.assertEqual(code, 0, out)

    def test_hidden_and_vendored_tests_do_not_choose_the_test_command(self):
        self.write("package.json", "{}\n")
        self.write(".tools/test_x.py", "x = 1\n")
        self.write("third/vendor/test_y.py", "x = 1\n")
        ran = []
        with mock.patch.object(I, "run_tests", lambda root, cmd: ran.append(cmd)):
            I.snapshot(self.proj, self.cache,
                       spec="Edit `third/vendor/test_y.py` and `.tools/test_x.py`.")
            I.compare(self.proj, self.cache)
        self.assertEqual(ran, ["npm test", "npm test"])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no named pipes here")
    def test_a_named_pipe_does_not_hang_the_snapshot(self):
        os.mkfifo(self.proj / "pipe")
        worker = threading.Thread(target=self.snap, daemon=True)
        worker.start()
        worker.join(10)
        self.assertFalse(worker.is_alive(), "--snap is stuck reading a pipe")

    def test_a_snapshot_from_an_older_version_is_refused(self):
        self.snap()
        path = I.snap_path(self.proj, self.cache)
        old = json.loads(path.read_text())
        del old["watch"]
        path.write_text(json.dumps(old))
        code, out = self.check()
        self.assertEqual(code, 2, out)
        self.assertIn("older version", out)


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


class NotEveryMentionIsAFile(CheckCase):
    """A route, a type or a command must not fail finished work for ever."""

    def run_order(self, spec, *edits):
        """(exit code, report) after the work `spec` asks for, plus `edits`."""
        self.write("app.py", "x = 1\n")
        self.write("bin/tool", "x\n")
        I.scan(self.proj, self.cache)
        I.snapshot(self.proj, self.cache, spec=spec, with_tests=False)
        for rel in edits:
            self.write(rel, "changed\n")
        return self.cli("-c", str(self.proj), "--check", "--no-tests")

    def passes(self, spec, *edits):
        with self.subTest(spec):
            code, out = self.run_order(spec, "app.py", *edits)
            self.assertEqual(code, 0, out)
            return out

    def test_routes_types_and_scripts_beside_a_files_list(self):
        out = self.passes("1. Fix `app.py` so `GET /health` returns `application/json`.\n"
                          "2. Smoke test with `python3 scripts/smoke.py`.\n\n"
                          "FILES:\n- app.py\n\nLEAVE UNCHANGED: none\n")
        self.assertIn("NOT COUNTED", out)
        self.assertIn("? application/json", out)
        self.assertIn("? scripts/smoke.py", out)

    def test_things_that_only_look_like_paths(self):
        for mention in ("Rebase on `origin/main`.", "Use `os.path.join`.",
                        "Read `process.env`.", "Serve `/health`.", "Add `@types/node`.",
                        "Set `config.DEBUG`.", "See `https://example.com/a.html`."):
            self.passes("Edit `app.py`. " + mention)

    def test_commands_that_only_run_something(self):
        for command in ("`npm ci && npm run build`", "`python3 app.py 2>&1 | grep ok`",
                        "`cd web && node server.js`", "`uvicorn app:app --reload`",
                        "`pytest -q 2>&1`", "`curl -s localhost:8000/health`"):
            self.passes(f"Edit `app.py`. Run {command}.")

    def test_a_missing_file_is_still_required(self):
        for rel in ("src/new.py", "bin/serve", "docs/guide.md"):
            with self.subTest(rel):
                code, out = self.run_order(f"Edit `app.py`. Create `{rel}`.", "app.py")
                self.assertEqual(code, 1, out)
                self.assertIn("[UNTOUCHED] " + rel, out)

    def test_what_is_not_required_may_still_be_created(self):
        out = self.passes("Edit `app.py`. Create `deploy/entrypoint`.", "deploy/entrypoint")
        self.assertIn("[added]     deploy/entrypoint", out)
        self.assertNotIn("[changed]   deploy/entrypoint", out)

    def test_a_file_to_leave_unchanged_may_not_be_created(self):
        spec = ("Edit `app.py`.\n\nFILES:\n- app.py\n\n"
                "LEAVE UNCHANGED:\n- deploy/entrypoint\n")
        code, out = self.run_order(spec, "app.py", "deploy/entrypoint")
        self.assertEqual(code, 1, out)
        self.assertIn("! deploy/entrypoint", out)

    def required(self, text, known=()):
        self.write("src/app.py", "x\n")
        return I.spec_paths(text, known, root=self.proj)

    def test_a_path_written_from_the_top_is_still_required(self):
        for rel in ("/src/new_module.py", "~/code/proj/src/new.py"):
            with self.subTest(rel):
                self.assertTrue(self.required(f"Create `{rel}`."))

    def test_less_common_kinds_of_file_are_still_required(self):
        for rel in ("nginx.conf", ".env.local", "page.mdx", "stubs.pyi",
                    "build.gradle.kts", "data.jsonl", "k8s/app.conf",
                    "force-app/main/Foo.cls", "types/index.mts", "deploy/api.service"):
            with self.subTest(rel):
                self.assertEqual(self.required(f"Create `{rel}`."), [rel])

    def test_code_names_and_addresses_are_not_files(self):
        for mention in ("self.conf", "this.lock", "process.env", "res.json",
                        "request.json", "localhost:8000/openapi.json"):
            with self.subTest(mention):
                self.assertEqual(self.required(f"Use `{mention}`."), [])

    def test_more_commands_that_change_no_file(self):
        for command in ("source .venv/bin/activate && python3 -m pytest -q",
                        ". .venv/bin/activate && pytest",
                        "python3 -m pytest tests/ -q 2>&1 | tail -20",
                        "curl -s localhost:8000/x | jq .",
                        "python3 -c \"import json; json.load(open('data/x.json'))\"",
                        "test -f src/app.py && echo ok", "wc -l src/app.py",
                        "timeout 30 python3 scripts/smoke.py", "black --check src/app.py",
                        "flake8 src/app.py", "git checkout -b fix/health-route",
                        "git push origin fix/x", "mkdir -p src/utils",
                        "chmod +x scripts/run.sh"):
            with self.subTest(command):
                self.assertEqual(self.required(f"Run `{command}`."), [])

    def test_a_check_run_from_a_subfolder_finds_its_file(self):
        self.write("backend/tests/test_api.py", "x\n")
        self.assertEqual(
            self.required("`cd backend && python3 -m pytest tests/test_api.py -q`"), [])
        self.assertEqual(self.required("`cd backend && pytest tests/test_new.py`"),
                         ["backend/tests/test_new.py"])

    def test_a_command_that_rewrites_files_still_counts(self):
        for command in ("python3 -m black src/app.py", "npx prettier -w src/app.py",
                        "python3 scripts/codemod.py src/app.py", "DELETE src/old.py"):
            with self.subTest(command):
                self.assertTrue(self.required(f"Run `{command}`."))

    @unittest.skipIf(not hasattr(os, "geteuid") or os.geteuid() == 0, "needs file modes")
    def test_a_command_under_a_folder_that_cannot_be_read(self):
        locked = self.tmp / "locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.required(f"Run `{locked}/x/y --v`.")           # must not raise

    def test_an_example_or_test_file_does_not_name_its_neighbour(self):
        self.assertEqual(I.spec_paths("Add config.json.example. Keep test_api.py green.",
                                      ["config.json", "api.py", "test"]), [])

    def test_a_new_folder_is_done_when_something_is_put_in_it(self):
        self.passes("Edit `app.py`. Make `bin/helpers` for the new code.\n\n"
                    "FILES:\n- app.py\n- bin/helpers/a.py\n\nLEAVE UNCHANGED: none\n",
                    "bin/helpers/a.py")

    def test_a_file_name_inside_another_word_is_not_a_mention(self):
        self.assertEqual(I.spec_paths("Fix the helper in myapi.py for the latest contest.",
                                      ["api.py", "test"]), [])

    def skipped_fails(self, spec, rel):
        with self.subTest(spec):
            code, out = self.run_order(spec, "app.py")
            self.assertEqual(code, 1, out)
            self.assertIn("[UNTOUCHED] " + rel, out)

    def test_a_new_file_named_like_an_object_is_required(self):
        for rel in ("response.py", "process.py", "request.go", "response.md"):
            self.skipped_fails(f"Edit `app.py`. Create `{rel}`.", rel)
            self.passes(f"Edit `app.py`. Create `{rel}`.", rel)

    def test_a_new_file_with_a_long_ending_is_required(self):
        for rel in (".env.example", ".env.production", "Card.svelte", "schema.graphql",
                    "schema.prisma", "build.gradle", "config.json.example"):
            self.skipped_fails(f"Edit `app.py`. Create `{rel}`.", rel)
            self.passes(f"Edit `app.py`. Create `{rel}`.", rel)

    def test_a_long_method_name_is_still_not_a_file(self):
        for mention in ("users.sample", "schema.properties", "this.template",
                        "user.service", "process.env.NODE_ENV"):
            self.passes(f"Edit `app.py` to use `{mention}`.")

    def test_a_header_or_media_type_is_not_a_file(self):
        for value in ("Content-Type: application/json", "Accept: text/html",
                      "content-type: application/json", "application/json; charset=utf-8"):
            self.passes(f"Edit `app.py` to send `{value}`.")
            self.passes(f"Edit `app.py` to send `{value}`.\n\nFILES:\n- app.py\n\n"
                        "LEAVE UNCHANGED: none\n")

    def test_a_route_with_a_file_ending_is_not_a_file(self):
        for route in ("/openapi.json", "/sitemap.xml", "/api/v1/users.json"):
            self.passes(f"Edit `app.py` to serve `{route}`.")

    def test_a_data_file_written_from_the_top_of_a_real_folder_is_required(self):
        self.write("config/old.json", "{}\n")
        self.skipped_fails("Edit `app.py`. Create `/config/new.json`.", "config/new.json")

    def test_a_test_run_does_not_become_a_file(self):
        """A runner's command is treated like pytest's: the test file it names
        is the requirement, never the whole command, which nothing can change."""
        for command, rel in (("bundle exec rspec spec/user_spec.rb", "spec/user_spec.rb"),
                             ("rspec spec/order_spec.rb", "spec/order_spec.rb"),
                             ("bundle exec rails test test/a_test.rb", "test/a_test.rb"),
                             ("jest src/a.test.js", "src/a.test.js"),
                             ("vitest run src/b.test.ts", "src/b.test.ts"),
                             ("vendor/bin/phpunit tests/ATest.php", "tests/ATest.php"),
                             ("mix test test/a_test.exs", "test/a_test.exs"),
                             ("dotnet test tests/App/AppTests.cs", "tests/App/AppTests.cs")):
            self.skipped_fails(f"Edit `app.py`. Run `{command}`.", rel)
            self.passes(f"Edit `app.py`. Run `{command}`.", rel)
        # a line number is read off a file that is there
        self.write("spec/user_spec.rb", "old\n")     # an edit writes "changed"
        self.passes("Edit `app.py`. Run `rspec spec/user_spec.rb:12`.", "spec/user_spec.rb")

    def test_the_folder_after_cd_is_written_plainly(self):
        self.write("backend/tests/test_old.py", "old\n")
        for command, rel in (("cd ./backend && pytest tests/test_new.py",
                              "backend/tests/test_new.py"),
                             ("cd . && pytest tests/test_top.py", "tests/test_top.py")):
            self.skipped_fails(f"Edit `app.py`. Run `{command}`.", rel)
            self.passes(f"Edit `app.py`. Run `{command}`.", rel)

    def test_a_quoted_folder_after_cd_is_read(self):
        self.write("my dir/notes.txt", "x\n")
        for command, rel in (('cd "my dir" && pytest tests/test_one.py',
                              "my dir/tests/test_one.py"),
                             ("cd 'my dir' && pytest tests/test_two.py",
                              "my dir/tests/test_two.py"),
                             ('cd "my dir"/sub && pytest tests/test_three.py',
                              "my dir/sub/tests/test_three.py")):
            self.skipped_fails(f"Edit `app.py`. Run `{command}`.", rel)
            self.passes(f"Edit `app.py`. Run `{command}`.", rel)

    def test_a_quoted_test_file_is_still_required(self):
        for command, rel in (('pytest "tests/test_double.py"', "tests/test_double.py"),
                             ("pytest 'tests/test_single.py' -q", "tests/test_single.py")):
            self.skipped_fails(f"Edit `app.py`. Run `{command}`.", rel)
            self.passes(f"Edit `app.py`. Run `{command}`.", rel)

    def test_text_inside_quotes_is_not_read_as_a_command_or_a_file(self):
        for command in ('python3 -c "import a; a.f(1 > 0)"', 'grep "a/b.py|c" app.py',
                        'echo "see docs/missing.md"',
                        'pytest -k "one or two"'):
            self.passes(f"Edit `app.py`. Run `{command}`.")

    def test_a_quoted_path_with_a_space_is_still_required(self):
        self.write("my dir/tests/__init__.py", "")
        for command, rel in (('pytest "my dir/tests/test_space.py"',
                              "my dir/tests/test_space.py"),
                             ('cd "my dir" && pytest "tests/test under.py"',
                              "my dir/tests/test under.py")):
            self.skipped_fails(f"Edit `app.py`. Run `{command}`.", rel)
            self.passes(f"Edit `app.py`. Run `{command}`.", rel)
        # a message that happens to end like a path is not one
        self.passes("Edit `app.py`. Run `pytest -m \"not slow or see a/b.py\"`.")


class CommandsInAWorkOrder(unittest.TestCase):
    def test_a_command_that_can_write_still_requires_something(self):
        for spec in ("Run `cat > src/schema.py <<'EOF'`.", "`python3 -m app > docs/schema.json`",
                     "`curl -s http://x/y -o static/x.js`", "`pip freeze > deploy/lock.txt`",
                     "`git rm .github/workflows/old.yml`", "`rm build/stale.js`",
                     "`ruff check --fix src/app.py`", "`pytest -q | tee docs/out.txt`",
                     "`pytest --snapshot-update tests/unit`",
                     "`ruff check --add-noqa build/gen.py`", "`go test ./pkg -update`"):
            with self.subTest(spec):
                self.assertTrue(I.spec_paths(spec))

    def test_checks_are_not_files(self):
        for spec in ("`.venv/bin/pytest tests/ -q`", "`python3.12 -m pytest tests/ -q`",
                     "`poetry run pytest tests/unit`", "`PYTHONPATH=. pytest tests/unit`",
                     "`bun test tests/unit`", "`git diff origin/main..HEAD -- src/`",
                     "`$ pytest tests/unit`"):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec), [])

    def test_a_file_a_check_needs_that_is_not_there_is_required(self):
        self.assertEqual(I.spec_paths("`pytest tests/test_new.py -q`"), ["tests/test_new.py"])
        self.assertEqual(I.spec_paths("`pytest tests/test_old.py -q`", ["tests/test_old.py"]),
                         ["tests/test_old.py"])   # mentioned by path, as before

    def test_a_new_file_with_brackets_in_its_folder_is_required(self):
        self.assertEqual(I.spec_paths("`npm test -- app/[id]/page.test.tsx`"),
                         ["app/[id]/page.test.tsx"])

    def test_a_path_prefix_does_not_hide_a_file_without_an_extension(self):
        for spec in ("Edit `./Makefile`.", "Edit `/Makefile`.", "Edit `.../Makefile`."):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec), ["Makefile"])

    def test_a_port_is_not_a_line_number(self):
        for spec in ("Serve on `127.0.0.1:8000`.", "Bind `0.0.0.0:5000`.",
                     "Send through `smtp.gmail.com:587`."):
            with self.subTest(spec):
                self.assertEqual(I.spec_paths(spec), [])


class KnownFilesMatchWholePaths(unittest.TestCase):
    """An indexed file is required only when it is itself mentioned."""

    KNOWN = ["api.py", "app.py", "README.md", "CHANGELOG.md", "src/app.py",
             "tests/test_api.py", "LICENSE", "webapp.py", "config.yaml"]

    def check(self, spec, want):
        with self.subTest(spec):
            self.assertEqual(I.spec_paths(spec, self.KNOWN), want)

    def test_part_of_a_longer_path_or_word_is_not_a_mention(self):
        self.check("Extend `tests/test_api.py`.", ["tests/test_api.py"])
        self.check("Extend tests/test_api.py.", ["tests/test_api.py"])
        self.check("Edit `src/app.py`.", ["src/app.py"])
        self.check("Create `tests/test_app.py`.", ["tests/test_app.py"])
        self.check("Update webapp.py and `docs/README.md`.", ["docs/README.md", "webapp.py"])

    def test_a_real_mention_is_still_found(self):
        self.check("Edit app.py.", ["app.py"])
        self.check("Edit src/app.py and app.py, then `api.py`'s callers.",
                   ["api.py", "app.py", "src/app.py"])
        self.check("Update README.md/CHANGELOG.md", ["CHANGELOG.md", "README.md"])
        self.check("Fix (app.py): **api.py**", ["api.py", "app.py"])
        self.check("Edit myproj/src/app.py", ["src/app.py"])

    def test_a_file_written_against_other_text_is_still_found(self):
        self.check("Also make the app.py-level retry change.", ["app.py"])
        self.check("Make the config.yaml-driven loader validate keys.", ["config.yaml"])
        self.check("\u4fee\u6539app.py\u6dfb\u52a0\u91cd\u8bd5\u3002", ["app.py"])
        self.check("Edit _app.py_ to add retry.", ["app.py"])
        self.check("Edit `.../app.py`.", ["app.py"])


class SnapshotObservation(CheckCase):
    def test_output_of_the_baseline_test_run_is_not_the_agents_work(self):
        def build(root, cmd, timeout=900):
            self.write("dist/bundle.js", "built\n")
            return {"cmd": cmd, "returncode": 0, "summary": "1 passed", "output": ""}
        with mock.patch.object(I, "test_command", return_value="build"), \
             mock.patch.object(I, "run_tests", build):
            I.scan(self.proj, self.cache)
            I.snapshot(self.proj, self.cache,
                       spec="Edit `app.py`, then rebuild `dist/bundle.js`.")
        self.write("app.py", "x = 2\n")
        rep = I.compare(self.proj, self.cache, with_tests=False)
        self.assertEqual(rep["spec_untouched"], ["dist/bundle.js"])

    def test_an_edit_made_while_the_baseline_tests_run_is_still_seen(self):
        def slow(root, cmd, timeout=900):
            self.write("other.py", "edited by an agent that did not wait\n")
            return {"cmd": cmd, "returncode": 0, "summary": "1 passed", "output": ""}
        self.write("other.py", "y = 1\n")
        with mock.patch.object(I, "test_command", return_value="slow"), \
             mock.patch.object(I, "run_tests", slow):
            I.scan(self.proj, self.cache)
            I.snapshot(self.proj, self.cache, spec="Edit `app.py`.")
        self.write("app.py", "x = 2\n")
        rep = I.compare(self.proj, self.cache, with_tests=False)
        self.assertEqual(rep["unspecified"], ["other.py"])

    def test_a_linked_folder_is_not_followed_out_of_the_project(self):
        (self.tmp / "outside").mkdir()
        (self.tmp / "outside" / "s.pem").write_text("secret\n")
        (self.proj / "link").symlink_to(self.tmp / "outside")
        snap = I.snapshot(self.proj, self.cache, spec="Read `link/s.pem`.", with_tests=False)
        self.assertNotIn("link/s.pem", snap["files"])

    def test_a_refresh_keeps_the_limit_the_map_was_scanned_with(self):
        for i in range(6):
            self.write(f"m{i}.py", "x = 1\n")
        with mock.patch.object(I, "MAX_FILES", 50):
            I.scan(self.proj, self.cache)
        self.write("late.py", "x = 1\n")
        with mock.patch.object(I, "MAX_FILES", 3):
            idx = I.current_index(self.proj, self.cache)
        self.assertEqual(idx["file_count"], 8)
        self.assertFalse(idx["truncated"])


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
