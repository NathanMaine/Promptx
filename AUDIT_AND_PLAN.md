# promptx audit and remediation plan

**Historical record of 2026-12-23.** Statuses below are as of that day; some
items have been fixed since. See [CHANGELOG.md](CHANGELOG.md) for what changed
and [docs/FIELD-NOTES.md](docs/FIELD-NOTES.md) for the main open problems.

**Status note, 2026-12-27.** Read the tables below as history, not as a to-do
list. Since that day: F2 (the `FILES:` lists) was merged, the local page now
checks `Host` and `Origin` (F5), the test command is chosen from the files on
disk (F20), and hidden files are watched (F15). Rechecked and still open: F6
(input types), F9 (no CI), F10 (1 ruff error with its default rules of that
time, 3 mypy errors). Still unchanged in the code: F8 (no process group for the
test run) and F12 (index and snapshot files are not written atomically). F13
(duplicated prompt and reply code) stands; F16 was not rechecked.

Two runs, both 2026-12-23. Run 1 started at `a95dadd` (0.9.2) and is merged (PR #7).
Run 2 started at `0246fef` on branch `audit/remediation-2026-12-23-run2`.

## 1. Platform intent and definition of good and successful completion

promptx turns a vague software request into an explicit work order for a coding agent, and
can then check what the agent really did. Three front ends (`main.py` command line, `web.py`
local page, `server.py` hosted LAN page) share a structural indexer (`promptx_index.py`);
the hosted page adds output styles (`promptx_styles.py`).

Primary flows:

1. Request, plus optional project folder, to file tree or structural map, to one model call,
   to deterministic post-processing (verification gate, plan lint, stop rules, stage split).
2. `--scan` / browser scan / `--push` to a cached structural map.
3. `--snap` to baseline (hashes, spec paths, test result), then `--check` to a verdict and exit code.

### a. Core outcome

- Every expansion ends in exactly one of: a non-empty work order, or a named error.
- The prompt sent to the model describes the files that are really there, or an error says why not.
- `--check` prints `OK` and exits 0 only when nothing it can observe contradicts the work order.
  When tests did not run, it says so.
- `--check` does not fail finished work over a "named path" that no change could satisfy
  (partly met: see F2 and F17).
- `-x` runs the agent in the project folder and reports its failure.

### b. Reliability and failure semantics

- No automatic retries (one short call; the user retries). 180 s model timeout, 900 s test timeout.
- A timeout, an unrunnable test command or an unreadable model reply is a failure, never a success.
- A cut-off reply is labeled as cut off. An unwritable scan cache does not fail a scan.

### c. Data, security and boundaries

- The hosted server has no authentication by design (LAN only, documented).
- Hosted `dir` scans stay under `PROMPTX_ROOTS`.
- Config values and file bodies never leave the machine in an index; only key names and outlines.
- The local page serves only the person at this machine.

### d. Operational verification

- `python3 -m unittest discover -s tests -v` (stdlib only, no network).
- `ruff check .`, `mypy *.py`, `bash -n` on the shell scripts.
- Live smoke: run each front end against a stub model server on loopback.

## 2. Baseline health

### Run 1, before any change

| Command | Result |
|---|---|
| `python3 -m unittest discover -s tests` | Ran 83 tests, OK (0 failures, 0 errors, 0 skips) |
| `ruff check --no-cache .` | 1 error: E741 `promptx_index.py:413` |
| `mypy --no-incremental *.py` | 3 errors in 3 files: `server.py:28`, `web.py:34`, `main.py:46` (optional import set to None) |
| `bash -n scripts/*.sh scripts/pre-commit install.sh` | OK. `shellcheck` not installed |
| CI | None: no `.github/workflows` |

Coverage gap: no test touched `main.py`, `web.py`, `scan`, `snapshot`, `compare`,
`format_report`, `spec_paths`, `run_tests` or `repo_context`.

### Run 2, before any change (`0246fef`)

| Command | Result |
|---|---|
| `python3 -m unittest discover -s tests` | 106 passed on Python 3.12.8 and on system 3.9.6 |
| `ruff check --no-cache .` | 1 error: E741 `promptx_index.py:413` |
| `mypy --no-incremental *.py` | 3 errors: `server.py:28`, `web.py:35`, `main.py:47` |
| `bash -n scripts/*.sh scripts/pre-commit install.sh` | OK. `shellcheck` not installed |
| CI | None |

## 3. Prioritized findings

### Found or raised in run 2

All reproduced on `0246fef`. Line numbers refer to that commit.

| ID | Sev | Status | Category | Location | Gap or failure mode | Proposed fix | Verification |
|---|---|---|---|---|---|---|---|
| F17 | P1 | COMPLETED for test and inspection commands, folders, suffixes and dot paths, after two review repairs (`tests/test_check.py`). Other commands, such as `./scripts/test.sh --fast`, still count | Correctness | `promptx_index.py:429-434`, `:369-389`, `:773`, `:785`, `:812` | `--check` fails finished work because the order "names" things no change can satisfy: a command containing `/`, a directory such as `tests/`, `app.py:12`, `test.py::name`, and `.github/x.yml` read as `github/x.yml`. Dot-folders and skipped folders are never watched even when named | Repair or drop only entries that can never match a changed file; watch named files wherever they are | `tests/test_check.py` |
| F18 | P1 | COMPLETED after one review repair (`tests/test_check.py` KnownFilesMatchWholePaths) | Correctness | `promptx_index.py:435-437` | An indexed file is matched inside a longer path or word, so an order for `tests/test_api.py` also requires `api.py` | Ignore an occurrence inside a longer listed path. Matching inside a longer word is left as before | `tests/test_check.py` |
| F19 | P1 | COMPLETED (`tests/test_entrypoints.py` ScannedMap, 3 tests) | Wrong context | `main.py:165-176`, `main.py:431-433`, `web.py:151-165` | After one `--scan`, the command line and local page send that map for ever. Files added since are missing from the prompt, so the model can be told to create what exists. A deleted folder still expands from its old map | Refresh the map (incremental) before using it, when the folder was scanned on this machine | `tests/test_entrypoints.py` |
| F11 | P1 (was P3) | COMPLETED (`tests/test_entrypoints.py` Exec, 4 tests) | Silent failure | `main.py:469` | `-x` exits 0 when `opencode` fails, ends in a traceback when it is missing, and runs it in the current folder instead of the `-c` folder, so relative paths land in the wrong project | Pass `cwd`, return the exit code, name the missing tool | `tests/test_entrypoints.py` |
| F20 | P2 | DEFERRED, from run 2 review | Verification | `promptx_index.py` `scan`, `test_command` | In a project at or over the file cap (2000 by default), files added ahead of `tests/` push the tests out of a refreshed map, so `--check` says `OK (unproven): tests were not run`. A manual rescan did the same before | Detect the test command from disk, not only the capped map | `tests/test_check.py` |

### Run 1


All "reproduced" items were run against the unchanged base commit.

| ID | Sev | Status | Category | Location | Gap or failure mode | Proposed fix | Verification |
|---|---|---|---|---|---|---|---|
| F1 | P0 | COMPLETED (`tests/test_check.py`, 7 tests) | False success | `promptx_index.py:610`, `main.py:339`, `promptx_index.py:441` | `--check` prints `OK` and exits 0 when the test run timed out or could not start. `--snap` of a missing folder records 0 files and `--check` says `OK`. Non-UTF-8 test output can raise. Reproduced | One shared verdict function; unrun tests are stated; `--snap` rejects a missing folder; decode with replacement | `tests/test_check.py` |
| F2 | P1 | BUILT on `feat/files-list`. Improves the verdict on a real model but still fails correct work (see "F2: the two lists"). The run 1 rewrite failed three reviews and was reverted. The command, `app.py` and dot-path parts are fixed as F17 and F18 | Correctness | `promptx_index.py:419-438` | Files named under "Do NOT" count as required work: obeying gives `FAIL`, violating counts as done. Backticked commands containing `/` and names such as `json.loads` count as files. A known `app.py` matches inside `src/app.py`. `lstrip("./")` mangles dot-files. Reproduced, still present | Have every work order end with a fixed `FILES:` list and parse that (prompt contract change) | Must keep `RequiredFilesAreNotDropped` in `tests/test_check.py` passing |
| F3 | P1 | COMPLETED (`tests/test_entrypoints.py` ModelReplies) | Silent failure | `server.py:395-412`, `web.py:210-227`, `main.py:264-281` | `content: null`, `choices: null` or a non-JSON reply raises (hosted page: connection drops with no response). An empty reply is returned as success; with an indexed folder it becomes a work order holding only a verification block; `-x` would run it. Reproduced | Validate the reply at the boundary; empty is a named error | `tests/test_entrypoints.py` |
| F4 | P1 | COMPLETED (`tests/test_entrypoints.py` ProjectTree) | Wrong context | `server.py:298`, `web.py:137`, `main.py:149` | A project under any folder named `build`, `dist`, `venv` or `target` is sent to the model as empty, because the skip list is matched against ancestors. CLI `-c` with a typo sends "(empty directory)". Reproduced | Match the skip list below the root only; CLI rejects a missing folder | `tests/test_entrypoints.py` |
| F5 | P1 | COMPLETED (`tests/test_entrypoints.py` LocalPageBoundary) | Security boundary | `web.py:387-406` | The local page accepts any `Host` and any `Origin`. A web page open in the browser can POST to it and spend the API key; through DNS rebinding it could also read file names of any folder (`web.py` has no root restriction). Found by reading; the failing test confirms the missing check, not a browser exploit | Accept only loopback `Host`, and same-origin `Origin` when present | `tests/test_entrypoints.py` |
| F6 | P2 | DEFERRED | Robustness | `server.py:1685-1761`, `server.py:548`, `server.py:315` | Wrong JSON types (`[1]`, `{"dir": 5}`) drop the connection with no response. A push with a non-object file entry is accepted and then breaks every expansion for that folder. Reproduced | Type-check the body and index entries; catch at the handler and return a JSON error | Handler tests per route |
| F7 | P2 | COMPLETED (`tests/test_entrypoints.py` FolderList, 3 tests) | Correctness | `promptx_index.py:315-331` | `presets.json` shows up as a folder named `?` in the picker after saving a preset; snapshot files show as duplicate 0-file rows in `--folders`, and after `--snap` the hosted picker shows the project with 0 files. Reproduced | Skip files whose name is not an index hash | Unit test on `list_indexed` |
| F8 | P2 | DEFERRED | Robustness | `promptx_index.py:401-409` | A test timeout kills the shell but can leave its child processes running. Inferred, not reproduced | Start in a new session and kill the process group | Test with a sleeping child |
| F9 | P2 | DEFERRED | Verification | `.github/` | No CI: the suite, lint and typecheck run only by hand | Add a workflow running the commands in 1d | First green run |
| F10 | P3 | DEFERRED | Static checks | see baseline | 1 ruff and 3 mypy errors | Rename `l`; annotate the optional imports | `ruff`, `mypy` |
| F12 | P3 | DEFERRED | Robustness | `promptx_index.py:305`, `server.py:604` | Index files are written non-atomically; a concurrent read can see half a file and silently fall back to file names | Temp file plus `os.replace` | Unit test |
| F14 | P3 | FIXED for the verdict (F17) | Correctness | `promptx_index.py` `spec_paths` | The PLAN LINT block appended to a work order named files in backticks, which then counted as required work | The block is ignored | `tests/test_check.py` |
| F15 | P2 | DEFERRED, narrowed by F17 | Verification | `promptx_index.py` `_walk_state`, `problems` | Unnamed dot-files and skipped folders are not watched, so editing a forbidden `.env` goes unnoticed. An order that names no file and is carried out only there fails. A bare `.env` or `.gitignore` is never counted as named | Watch every file the order mentions | `tests/test_check.py` |
| F16 | P3 | DEFERRED | Correctness | `promptx_index.py` `lint_plan` | Dot-folders are not indexed, so a real `.github/x.yml` is reported as not existing (and printed as `github/x.yml`) | Skip paths the index cannot see; reuse `_repo_path` | Unit test |
| F13 | P3 | DEFERRED | Duplication | three front ends | System prompt, `repo_context`, key lookup and reply handling are copied per front end, so fixes must be made three times | Shared module; needs `Dockerfile` and `install.sh` changes | Existing suite |

## 4. Selected remediation batch

Run 2: F17, F18, F19, F11. All four landed, F17 and F18 narrower than planned.

A separate reviewer audited run 2 twice. The first pass found that the first
versions of F17 and F18 let skipped work pass, plus faults in the refresh and in
watching named files. The second found that editing during the baseline test run
went unnoticed. All of those are fixed with tests. The last repair (that one,
`--add-noqa`, `-update` and bracketed test paths) was checked by tests and by
20,000 generated orders against `main`, not re-reviewed.

Left as it is, from that review:

- A file mentioned only inside a skipped check command is not required.
- F2 now reaches dot-folders and skipped folders. A "Do NOT" entry such as
  `.github/workflows/ci.yml` used to fail `--check` whatever the agent did; now
  obeying it fails and breaking it passes, as for any other forbidden file.
- A snapshot taken before this change and checked after it can show a named file
  in a skipped folder as added. Run `--snap` again.

### Run 1

F1, F2, F3, F4, F5, in that order, each Red, Green, verify, commit. F1, F3, F4
and F5 landed. F2 did not.

### Independent review

Separate reviewer agents audited the work three times. They found no defect in
F3, F4 or F5. F2 failed all three:

1. First version: "Do not forget to update `README.md`" was read as a
   prohibition, and prose between two code spans was erased, so an agent that
   did nothing could pass. It also found two tests that passed on the old code
   (`env` is in no skip list; a deleted file already failed).
2. Repair 1 (`7b7f057`): "Update `app.py` - do not rename" dropped `app.py`, and
   any colon after "don't" opened a Do NOT list.
3. Repair 2 (`18dd7a4`, `6e914c1`): still dropped required files that `main`
   keeps, for example the file in "Do not create `x`; it already exists", a new
   `nginx.conf`, and a plain line starting with `npm` or `pytest`.

F2 was then reverted: `spec_paths` and `_walk_state` are `main`'s again. The
rule that a recorded work order followed by no change fails stays.

A future attempt also has to handle these, reported by the third reviewer and
not re-run here: loose lists, intro lines and "What NOT to do" headings under
Do NOT, and a prohibition that gives its reason ("Do NOT edit `x` to make tests
pass").

Commit `1773b54` says "build/ or env/"; only `build/` (and `dist/`, `venv/`,
`target/`) was affected.

### Open product decisions (not changed)

1. **`.env` is read only for API keys, and only by `server.py`.** `README.md` says "All settings
   live in one `.env` file", and `install.sh:73` tells command-line users to fill it in. A bare
   `python3 server.py` ignores `PROMPTX_*` lines in it, and `main.py` / `web.py` never read it.
   Docker and systemd work because they load it as environment. Which `.env` a `~/bin` install
   should read is a design choice: reading one from the current folder would let any cloned
   repo redirect your API key.
2. **`/api/expand` accepts any model id.** `docs/documentation.md` says it accepts ids from the
   `MODELS` table. Anyone on the LAN can spend the key on a model you never listed. Enforcing
   the table would break scripts that rely on the current behavior.
3. **The hosted server has no cross-origin check.** A web page visited by a LAN user can POST to
   it (expand, delete presets, overwrite an index). An `Origin` check is cheap but can break
   setups behind an authenticating reverse proxy.
4. **What does "named in the spec" mean for read-only references?** (Also see F2: a fixed `FILES:` list would settle both.) "Read `x.py` first" still
   counts `x.py` as required work, so `--check` reports it `UNTOUCHED`.

5. **`-x` runs a work order that is marked CUT OFF.** The warning goes to the agent along
   with the incomplete steps. Refusing to execute would be safer and changes behavior.
6. **Names such as `json.loads` or `Task.due` still count as files.** No rule can tell them
   from a new file with an unusual extension without risking a dropped requirement. A
   `FILES:` list (F2) settles it.

### Deferred backlog

F2 (built, not merged, below), F20 and F6 to F16 (except F7 and F11) in the table above.

### F2: the two lists

Built after both audit runs, on `feat/files-list`. Work orders carry `FILES:`
(what must change) and `LEAVE UNCHANGED:` (named files that must not). A file is
excused only when it is on the second and not the first; everything else is
judged as on `main`. The table rows and the "Left as it is" notes above describe
orders without readable lists. Open decision 6 (names such as `json.loads`) is
not settled by it.

Two designs were built and rejected first. A `FILES:` list that replaced every
other mention excused whatever the model left off. Excusing a file named only
under "Do NOT" needed code to read the English, and four reviews found wording
that dropped requested work, for example "Do NOT edit `keep.py` because the fix
belongs in `src/k.py`". That reader is deleted, and those sentences are tests.

A separate reviewer fuzzed the parser with 200,000 generated orders. The one
shape that took in an unintended entry is a bare bullet with no heading after the
last list, which reads as part of that list to a person too. It also found that
the first prompt wording told the model to list every other named file as
unchanged, so one omission from `FILES:` would excuse the file. The wording was
narrowed; that last change was checked by tests only.

**Real-model test.** Eight requests, twice each, on a made-up 10-file project,
with `qwen3.6-27b` (Q4_K_M) in Ollama on a laptop, through the real command line.
Thinking was switched off by a proxy the harness added. The same requests were
run through `main`.

| Out of 16 work orders | `main` | branch |
|---|---|---|
| Correct work would fail `--check` | 16 | 8 |
| A needed file is not demanded | 0 | 2 |
| Both lists readable | no lists | 16 |

- **The second list is over-filled.** 12 of 16 orders put files on `LEAVE
  UNCHANGED:` that they named nowhere else. So one omission from `FILES:` can
  excuse a file. No order in this run had a step that changed an excused file.
  Sixteen runs cannot show that is rare.
- **Branch failures:** four orders wrote `LEAVE UNCHANGED: none` although they
  named files; four counted names such as `cart.total` or a bare `test_cart.py`
  as files, which `main` does too (open decision 6).
- **Both undemanded files** were one request, a version bump, where the order
  said not to touch code. `main`'s orders said the same and demanded the file
  only because they named it under "Do NOT".
- **With default settings this model cannot be used, on `main` too:** both tries
  timed out at the fixed 180 seconds. It wrote about 10 tokens a second, mostly
  thinking, under a 2,400 token cap. With thinking off a request took 19 to 47
  seconds. promptx has no setting for any of these.

Limits: one model, one small project, two runs each.

Open:

- A model that lists a needed file under `LEAVE UNCHANGED:` and leaves it off
  `FILES:` excuses that file.
- `FILES: none` turns off the "nothing changed" failure, so an agent that did
  nothing can pass as `OK (unproven)`. `main` failed that when the order named no
  file.
- Local thinking models need a way to turn thinking off, or a longer timeout.
- Safe fallbacks to tune against real output: a folder or a note on
  `LEAVE UNCHANGED:`, headings such as "Verification Steps", `FILES:` notes such
  as `(new test)`, names containing `+`, `$`, `#` or `~`. In each case nothing is
  excused.
- A list split by a blank line, or numbered entries with notes, can raise a false
  plan lint. The verdict is not affected.
- Other models and larger projects are untested.

## 5. Final health (after remediation)

| Check | Baseline | Final |
|---|---|---|
| Tests, Python 3.12.8 | 83 passed | 106 passed, 0 failed, 0 skipped |
| Tests, system Python 3.9.6 | not run | 106 passed |
| `ruff check` | 1 error (E741) | 1 error (same) |
| `mypy *.py` | 3 errors | 3 errors (same three) |
| `bash -n` on shell scripts | OK | OK |
| Live smoke, three front ends against a loopback stub model | not run | passed; `--check` still shows F2 (obeying Do NOT fails, breaking it passes) |

### Run 2

| Check | Baseline | Final |
|---|---|---|
| Tests, Python 3.12.8 | 106 passed | 134 passed |
| Tests, system Python 3.9.6 | 106 passed | 134 passed |
| `ruff check` | 1 error (E741) | 1 error (same) |
| `mypy *.py` | 3 errors | 3 errors (same three) |
| `bash -n` on shell scripts | OK | OK |
| Live smoke, three front ends against a loopback stub model | not run | passed, F2 still visible |

Not exercised: a real model provider, the browser page in a real browser, Docker build, a real
`opencode`.
Line numbers in section 3 refer to the base commit `a95dadd`.
