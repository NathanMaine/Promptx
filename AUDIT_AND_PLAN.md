# promptx audit and remediation plan

Date: 2026-12-23. Base commit: `a95dadd` (0.9.2). Branch: `audit/remediation-2026-12-23`.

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

## 2. Baseline health (before any change)

| Command | Result |
|---|---|
| `python3 -m unittest discover -s tests` | Ran 83 tests, OK (0 failures, 0 errors, 0 skips) |
| `ruff check --no-cache .` | 1 error: E741 `promptx_index.py:413` |
| `mypy --no-incremental *.py` | 3 errors in 3 files: `server.py:28`, `web.py:34`, `main.py:46` (optional import set to None) |
| `bash -n scripts/*.sh scripts/pre-commit install.sh` | OK. `shellcheck` not installed |
| CI | None: no `.github/workflows` |

Coverage gap: no test touched `main.py`, `web.py`, `scan`, `snapshot`, `compare`,
`format_report`, `spec_paths`, `run_tests` or `repo_context`.

## 3. Prioritized findings

All "reproduced" items were run against the unchanged base commit.

| ID | Sev | Status | Category | Location | Gap or failure mode | Proposed fix | Verification |
|---|---|---|---|---|---|---|---|
| F1 | P0 | COMPLETED (`tests/test_check.py`, 7 tests) | False success | `promptx_index.py:610`, `main.py:339`, `promptx_index.py:441` | `--check` prints `OK` and exits 0 when the test run timed out or could not start. `--snap` of a missing folder records 0 files and `--check` says `OK`. Non-UTF-8 test output can raise. Reproduced | One shared verdict function; unrun tests are stated; `--snap` rejects a missing folder; decode with replacement | `tests/test_check.py` |
| F2 | P1 | COMPLETED after two review repairs (`tests/test_check.py`); limits in F14 | Correctness | `promptx_index.py:419-438` | Files named under "Do NOT" count as required work: obeying gives `FAIL`, violating counts as done. Backticked commands count as files. A known `app.py` matches inside `src/app.py`. `lstrip("./")` mangles dot-files. Reproduced | Parse paths only from non-prohibition text; reject non-paths; match whole paths; watch named dot-files | `tests/test_check.py` |
| F3 | P1 | COMPLETED (`tests/test_entrypoints.py` ModelReplies) | Silent failure | `server.py:395-412`, `web.py:210-227`, `main.py:264-281` | `content: null`, `choices: null` or a non-JSON reply raises (hosted page: connection drops with no response). An empty reply is returned as success; with an indexed folder it becomes a work order holding only a verification block; `-x` would run it. Reproduced | Validate the reply at the boundary; empty is a named error | `tests/test_entrypoints.py` |
| F4 | P1 | COMPLETED (`tests/test_entrypoints.py` ProjectTree) | Wrong context | `server.py:298`, `web.py:137`, `main.py:149` | A project under any folder named `build`, `dist`, `venv` or `target` is sent to the model as empty, because the skip list is matched against ancestors. CLI `-c` with a typo sends "(empty directory)". Reproduced | Match the skip list below the root only; CLI rejects a missing folder | `tests/test_entrypoints.py` |
| F5 | P1 | COMPLETED (`tests/test_entrypoints.py` LocalPageBoundary) | Security boundary | `web.py:387-406` | The local page accepts any `Host` and any `Origin`. A web page open in the browser can POST to it and spend the API key; through DNS rebinding it could also read file names of any folder (`web.py` has no root restriction). Found by reading; the failing test confirms the missing check, not a browser exploit | Accept only loopback `Host`, and same-origin `Origin` when present | `tests/test_entrypoints.py` |
| F6 | P2 | DEFERRED | Robustness | `server.py:1685-1761`, `server.py:548`, `server.py:315` | Wrong JSON types (`[1]`, `{"dir": 5}`) drop the connection with no response. A push with a non-object file entry is accepted and then breaks every expansion for that folder. Reproduced | Type-check the body and index entries; catch at the handler and return a JSON error | Handler tests per route |
| F7 | P2 | DEFERRED | Correctness | `promptx_index.py:315-331` | `presets.json` shows up as a folder named `?` in the picker after saving a preset; snapshot files show as duplicate 0-file rows in `--folders`. Reproduced | Skip files whose name is not an index hash | Unit test on `list_indexed` |
| F8 | P2 | DEFERRED | Robustness | `promptx_index.py:401-409` | A test timeout kills the shell but can leave its child processes running. Inferred, not reproduced | Start in a new session and kill the process group | Test with a sleeping child |
| F9 | P2 | DEFERRED | Verification | `.github/` | No CI: the suite, lint and typecheck run only by hand | Add a workflow running the commands in 1d | First green run |
| F10 | P3 | DEFERRED | Static checks | see baseline | 1 ruff and 3 mypy errors | Rename `l`; annotate the optional imports | `ruff`, `mypy` |
| F11 | P3 | DEFERRED | Robustness | `main.py:433` | `-x` ignores the `opencode` exit code, and a missing `opencode` ends in a traceback | Check the return code; name the missing tool | CLI test |
| F12 | P3 | DEFERRED | Robustness | `promptx_index.py:305`, `server.py:604` | Index files are written non-atomically; a concurrent read can see half a file and silently fall back to file names | Temp file plus `os.replace` | Unit test |
| F14 | P2 | DEFERRED | Correctness | `promptx_index.py` `spec_paths` | Which files the order asks for is read from English. Left counted on purpose: a forbidden file in a mixed sentence ("do not add features or modify `x`") or after "e.g."; changing it then counts as work done, as before this work. Missed: a new file with no extension (`Procfile`) or an uncommon extension with no folder | Have the work order end with a fixed `FILES:` list and parse that (prompt contract change) | `tests/test_check.py` |
| F15 | P2 | DEFERRED | Verification | `promptx_index.py` `_walk_state` | Dot-files are watched only when the order asks to change them, so editing a forbidden `.env` goes unnoticed. Same before this work | Watch dot-files named anywhere in the order | `tests/test_check.py` |
| F16 | P3 | DEFERRED | Correctness | `promptx_index.py` `lint_plan` | `lstrip("./")` turns `.github/x.yml` into `github/x.yml` and can warn that a real path does not exist | Strip only a leading `./` | Unit test |
| F13 | P3 | DEFERRED | Duplication | three front ends | System prompt, `repo_context`, key lookup and reply handling are copied per front end, so fixes must be made three times | Shared module; needs `Dockerfile` and `install.sh` changes | Existing suite |

## 4. Selected remediation batch

F1, F2, F3, F4, F5, in that order, each Red, Green, verify, commit.

### Independent review

A separate reviewer agent audited the diff twice. It found no defect in F3, F4
or F5. F2 failed review both times:

1. First version: "Do not forget to update `README.md`" was read as a
   prohibition, and prose between two code spans was erased, so an agent that
   did nothing could pass. Repair 1 (`7b7f057`). It also found two tests that
   passed on the old code (`env` is in no skip list; a deleted file already
   failed).
2. Repair 1: "Update `app.py` - do not rename" dropped `app.py`, and any
   colon after "don't" opened a Do NOT list. Repair 2 (`18dd7a4`) replaced
   clause parsing with a narrower rule: exclude only under a Do NOT title, or
   in a sentence that is only the prohibition.

Repair 2 and the follow-up for folder names with spaces were **not** re-reviewed.
They are checked by the reviewer's own inputs as tests and by 7,915 generated
work orders (0 lost a required file or counted a listed Do NOT file).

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
4. **What does "named in the spec" mean for read-only references?** (Also see F14: a fixed `FILES:` list would settle both.) "Read `x.py` first" still
   counts `x.py` as required work, so `--check` reports it `UNTOUCHED`.

### Deferred backlog

F6 to F16 in the table above.

## 5. Final health (after remediation)

| Check | Baseline | Final |
|---|---|---|
| Tests, Python 3.12.8 | 83 passed | 129 passed, 0 failed, 0 skipped |
| Tests, system Python 3.9.6 | not run | 129 passed |
| `ruff check` | 1 error (E741) | 1 error (same, line moved to `promptx_index.py:420`) |
| `mypy *.py` | 3 errors | 3 errors (same three) |
| `bash -n` on shell scripts | OK | OK |
| Live smoke, three front ends against a loopback stub model | not run | passed |

Not exercised: a real model provider, the browser page in a real browser, Docker build.
Line numbers in section 3 refer to the base commit `a95dadd`.
