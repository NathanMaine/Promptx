# promptx: complete reference

Three programs share one idea, with slightly different system prompts:

| File | Installed as | What it is |
|---|---|---|
| `main.py` | `promptx` | Command line. Clipboard, piping, `-x` to execute. |
| `web.py` | `promptx-web` | Local browser UI. Opens a tab on localhost. |
| `server.py` | (none) | Hosted version for a NAS or server. Model descriptions, history, LAN access. |

All three are Python 3.9+ standard library only. No pip, no venv, no lockfile.
That constraint is deliberate: `server.py` has to run on a NAS whose Python you
do not control.

```mermaid
flowchart LR
    U["Your request"] --> CLI["main.py: promptx"]
    U --> WEB["web.py: promptx-web"]
    U --> SRV["server.py: hosted page"]
    IDX["promptx_index.py: scan, map, snap, check"] --- CLI
    IDX --- WEB
    IDX --- SRV
    STY["promptx_styles.py: styles, lint, presets"] --- SRV
    CLI --> M["OpenRouter or your own model server"]
    WEB --> M
    SRV --> M
    SRV --> DS["DeepSeek, optional"]
    CLI -->|"--scan --push"| SRV
    CLI -->|"--snap, then --check"| V["Verdict and exit code"]
```

Calls to your own model server go through `promptx_local.py` in all three.

To check a change: `python3 -m unittest discover -s tests` (standard library
only, no network). There is no CI.

One test fails if a tracked file holds a private or VPN address, or a NAS share
path such as a numbered volume. Use a placeholder host name in examples. It also
rejects names that only you know are private. Add each one to your clone's git
config, which is never committed: `git config --add promptx.private my-host`.

`test_huge_default_is_fast` has a 10 second limit, so it can fail on a heavily
loaded machine. Check the load before treating it as a regression.

---

## The CLI (`promptx`)

```
promptx [-c DIR] [-x] [-m MODEL] [--local] [--copy] [--raw] REQUEST...
promptx -c DIR --scan [--push] | --snap [REQUEST...] | --check [--no-tests]
promptx --models | --folders | --version
```

| Flag | Effect |
|---|---|
| `-c DIR`, `--context DIR` | Send `DIR`'s file tree with the request. **Use this.** |
| `-x`, `--exec` | Pipe the expanded prompt straight into `opencode run`, in the `-c` folder, and exit with its exit code. |
| `-m MODEL`, `--model` | Any OpenRouter model id. Default `google/gemini-2.5-flash-lite`. |
| `--local` | Use your own endpoint instead of OpenRouter. Free, more verbose. |
| `--copy` | Copy the result to the clipboard via `pbcopy` (macOS). |
| `--raw` | Print the work order with no header or separators. Good for piping. |
| `--models` | Print the suggested-model table and exit. |
| `--version` | Print the version and exit. |
| `--scan` | Build/refresh the structural index for `-c DIR`. Incremental. |
| `--push` | Also upload that index to the hosted instance (`PROMPTX_HOSTED_URL`). |
| `--folders` | List indexed folders, with file counts and scan times. |
| `--snap` | Record `-c DIR`'s state and this work order, for `--check` to compare against. With no request it reads the work order from the macOS clipboard. |
| `--check` | Compare against the last `--snap`. Exits 1 on mismatch, 2 when it cannot check. |
| `--no-tests` | With `--snap`/`--check`, skip running the suite. |

### Which install sees which filesystem

If you run both a local copy and a hosted one, this catches people out: **each
install can only see the filesystem of the machine it runs on.**

| Install | Reached at | Can send a tree for |
|---|---|---|
| Local (`promptx`, `promptx-web`) | your own terminal / `localhost:7331` | your laptop's filesystem |
| Hosted (`server.py`) | `http://<server>:7331` from any device | folders under the configured project roots on that host |

The hosted UI's project-folder field is not a file picker for your computer:
it takes an absolute path **on the server**, and reads nothing outside the
project roots (`PROMPTX_ROOTS`, or `/projects` in Docker). A map already stored
or pushed for another path can still be used under that path. Typing
`/Users/you/myproject` into the hosted page will not work, because that path
does not exist on the server: use **Local folder…** instead.

**Local folder…** reads the folder in your browser. For Python
files it sends a skeleton: imports, def, class and method names with
argument names, a plain-text start of each top-level docstring's first line
(at most 160 characters), top-level UPPERCASE names and the last argument of
`sys.path` calls, with every body replaced by `...`. The server parses that
with the same code the command line uses, so both build the same map, except
that a docstring summary can come out shorter. No Python
function bodies, assigned values or default argument values are uploaded. Other
files are outlined in the browser, and those outlines carry the first line of a
text or Markdown file and JavaScript default values.
`scripts/parity-report.py <folder>` shows how closely the two agree on your
own code.

So: hosted copy for projects that live on the server, and for reaching promptx
from a phone or a machine with nothing installed. Local copy for whatever you
are actually coding on. Leaving the folder blank works in either, and gets you
generic invented paths: fine for a quick one-liner, wrong for real work.

### `-c` is the flag that matters

Without it, the expander is guessing at your project layout, and it guesses
*confidently*. It will produce `src/services/auth_service.py` because that is
what such a project usually looks like, not because you have one.

With `-c .`, it gets the real tree and names real paths. It also gains the
ability to notice that something is missing, which is the whole point:

> *"`strategy_council.py` is imported by `__init__.py` but does not exist in the
> tree. Create it first."*

That single sentence is what breaks the loop described in the README.

### What `-c` actually sends

`repo_context()` walks the directory, sorts the results, and sends **relative
paths only**, no file contents, ever. It caps at 600 files and appends
`... (truncated)` at that point. (With a `--scan` index, the structural map is
sent instead.)

Skipped directories: `.git`, `node_modules`, `__pycache__`, `.venv`, `venv`,
`dist`, `build`, `.next`, `target`, `.mypy_cache`, `.pytest_cache`,
`.ruff_cache`.

**The 600-file cap is a real limitation on large repos.** Past it, the expander
sees an alphabetical prefix of your tree and nothing else, so it may "notice"
that a file is missing when it simply got truncated away. On a big monorepo,
point `-c` at the subdirectory you are working in rather than the root.

### Examples

```bash
# the normal loop: expand, eyeball, paste
promptx -c . --copy "add retry logic with exponential backoff to the api client"

# hand it straight to opencode without reading it (bolder than it sounds)
promptx -c . -x "add a health check endpoint"

# pipe it somewhere else
promptx -c . --raw "add rate limiting" | pbcopy
promptx -c . --raw "add rate limiting" > /tmp/spec.md

# harder task, better model
promptx -c . -m anthropic/claude-haiku-4.5 "split the monolith service into three modules"

# offline / sensitive
promptx -c . --local "add auth to the internal admin tool"
```

---

## The local web UI (`promptx-web`)

```
promptx-web [--port 7331] [--no-open]
```

Starts a server on `127.0.0.1` and opens a browser tab. `--no-open` suppresses
that if you are on a headless box or already have the tab.

Type, press **Cmd/Ctrl-Enter**, read the result, hit **Copy**. **Try again**
re-runs the same request so you can compare two expansions of the same idea.

---

## The hosted server (`server.py`)

```
python3 server.py [--port 7331] [--host 0.0.0.0]
```

Binds `0.0.0.0` by default so it is reachable across the LAN. Threaded, so more
than one person can use it at once.

Difference from `web.py`: a richer model picker (each option shows its cost, and
the **?** button beside it gives a one-line strength and a paragraph on what the
model is actually good for), plus output styles, presets, scanning and the map
viewer. Both pages start light and do not follow the system's dark setting; each
has a toggle whose choice the browser remembers.

### HTTP API

The page plus a small JSON API: `/api/expand`, `/api/autopilot`, `/api/lint`,
`/api/guide`, `/api/map`, `/api/presets`, `/api/folders`, `/api/scan`, `/api/index`, `/api/version`.

**`GET /`** (or `/index.html`) → the HTML page. The other GET routes are `/api/folders`,
`/api/version` and `/api/presets`; anything else returns 404.

**[PARTIAL]** Input types are not checked. A JSON body that is not an object, or
a `dir` that is not a string, closes the connection with no reply.

**`POST /api/expand`**

```json
{
  "request": "add retry logic to the api client",
  "model":   "google/gemini-2.5-flash-lite",
  "dir":     "/projects/myapp"
}
```

Optional since 0.4.0: an `opts` object choosing the output style, for example
`{"shape": "stages", "small_model": true, "addons": ["loop_guard"], "plain": "strict"}`.
Keys: `shape` (work_order, stages, single, requirements, four_gate,
fix_writing, image),
`addons` (verify, cot, plan_wait, test_first, loop_guard, ask_first,
self_review, alternatives, fact_check), `plain` (off, pragmatic, strict),
`format` (markdown, xml, plain), `small_model`, `general_vague`, and the text
fields `role`, `audience`, `exclude`, `examples`, `failure` (2,000 characters
each). Unknown keys and values are ignored. Omit `opts` for 0.3.0 behavior.

Response is either `{"text": "1. Create ...", "opts": {...}, "version": "0.10.0",
"lint": [...], "parts": null, "rules_added": false}` or `{"error": "..."}`. For the chained-stages
shape, `parts` is `{"intro", "stages": [{"n", "title", "text"}], "rules",
"rules_attached", "tail"}` when the output has at least 2 stage headings.

**`POST /api/map`** with `{"dir": "...", "mode": "summary" | "full"}` returns
`{"text", "mode", "file_count"}` for an indexed folder, or `{"error"}`. Both come
back as HTTP 200, so check for the `error` key, not the status code.

`model` is meant to be an id from the `MODELS` table, or `__local__` /
`__local_vllm__` for your own servers (`PROMPTX_SPARK_URL`,
`PROMPTX_SPARK_VLLM_URL`). **The server does not check it.** Any other id is
forwarded as sent (`deepseek-...` to DeepSeek, the rest to OpenRouter), so a
caller can choose a paid model that is not in the picker.

```bash
curl -s http://<server>:7331/api/expand \
  -H 'Content-Type: application/json' \
  -d '{"request":"add retry logic","model":"google/gemini-2.5-flash-lite","dir":""}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("text","")) '
```

**`POST /api/lint`** with `{"text": "...", "opts": {...}, "kind": "input"}`
returns `{"lint": [{"rule", "source", "term", "count", "hint"}]}`. `kind`
"input" checks only for vague words; anything else applies every rule that
fits the chosen shape and language level.

**`POST /api/guide`** with `{"opts": {...}, "request": "..."}` returns
`{"guide": {"output", "effects", "warnings", "length"}, "system", "user"}`:
a plain-English description of the options and the exact system prompt and
user message they produce (without any project folder map). No model call.

**`POST /api/autopilot`** with `{"request": "...", "dir": "..."}` asks the
local vLLM model (`PROMPTX_SPARK_VLLM_MODEL`, thinking off, temperature 0,
60 s timeout) to suggest settings. Returns `{"opts": {shape, small_model,
addons, plain, format}, "why": {...}, "dropped": [...], "seconds", "model"}`,
or `{"error"}`. Its answer is validated like any other options: an unknown
shape is an error; add-ons, language or format that are unknown or do not fit
the shape are dropped and listed in `dropped`. Without a local model it
returns an error and makes no call. `dir` only tells it whether a project is
selected; no files are sent.

**`GET /api/presets`** lists built-in and saved presets. **`POST /api/presets`**
with `{"action": "save" | "delete", "name": "...", "opts": {...}}` changes one.
Names are 1 to 60 characters and cannot reuse a built-in name. Saved presets
live in `<index dir>/presets.json`; each change first copies the old file to
`<index dir>/presets-history/` (last 20 kept).

### Security

`promptx-web` (the local page) listens on `127.0.0.1` and answers only requests
addressed to `localhost` or `127.0.0.1`, from its own page or from a tool that
sends no `Origin` header. Everything below is about the hosted server.

**There is no authentication.** Anyone who can reach the port can:

- spend your API keys, with any model, listed or not;
- list and scan any folder under the project roots;
- read every stored map (signatures, docstrings, first lines of text files);
- overwrite a map, which feeds later work orders, and change presets.

Keep it on the LAN. Do not port-forward it.

**A LAN is not enough on its own.** The server checks none of `Origin`, `Host`
or `Content-Type`, so a hostile web page open in a browser on your network may
be able to do all of the above, and with DNS rebinding read the replies.

Disk access through `dir` is limited to the project roots: `PROMPTX_ROOTS`, or
`/projects` (the Docker mount) when unset, or your home folder if neither
exists. Keep them narrow: that check is the only thing standing between the
endpoint and a directory listing of the server.

---

## The structural index

Filenames alone cannot support a question about what the code *says*. A good
model will refuse those outright, correctly. The index removes that limit
without sending source.

### What it stores

Per file, from `promptx_index.py`:

| Kind | Extracted |
|---|---|
| Python | imports, class and function signatures (via `ast`; positional-only and keyword-only arguments are left out), first docstring line, module-level `UPPER_CASE` constants |
| JS / TS | imports and requires, `function` signatures (as written, **default values included**), class names, arrow const names |
| Markdown / rst / txt | heading outline, first line of body, word count |
| Go, Rust, Java, C, Ruby, … | top-level `func` / `fn` / `class` / `struct` / `type` declarations |
| JSON / YAML / TOML / ini | **top-level key names only, never values**, because those hold secrets |
| anything else | name only; the map shows the first 120 such files |

Roughly 50 tokens per file against ~4,000 for full source. A 14-file project
renders to about 1,700 tokens. The render is capped at 240,000 characters
(~60K tokens) and 2,000 files by default, both configurable via
`PROMPTX_MAX_RENDER_CHARS` and `PROMPTX_MAX_FILES` for huge repos paired with
a 1M-context expander. Documentation is emitted before code so doc outlines
survive truncation.

### Caching and refresh

One JSON file per indexed folder, named by a hash of its absolute path:

- CLI and local UI: `~/.promptx/index/`
- Hosted server: `/app/.index/` in Docker (or wherever `/app` exists), otherwise
  `.index/` next to `server.py` (override with `PROMPTX_INDEX_DIR`)

Hidden files and folders are not scanned.

A symlinked file is listed by name and never read, wherever it points. A target
inside the project is mapped under its own name. A map stored by an older version
shows file names only until it is scanned again. A map pushed by an older version
is not cleaned and still holds what it read through links: run `--push` again.

**[PARTIAL]** A named pipe in the folder makes a scan hang.

Refresh is incremental. A file whose size **and** mtime match the cached entry
is reused untouched, so re-scanning after editing two files parses two files.
`force=True` on the API (not exposed as a CLI flag) re-parses everything;
it is needed only if the extractor itself changed.

`promptx` and `promptx-web` run that incremental refresh each time they use the
map, so files added since `--scan` are in the prompt. A map pushed from another
machine is used as it is. The hosted page refreshes only when you press Rescan.

### Two prompts, not one

When an index is present, promptx swaps `SYSTEM` for `SYSTEM_DEEP`. In the local
and hosted pages it **replaces** the "you can see file NAMES but not file
CONTENTS" clause, because both at once is a contradiction, and a model given
contradictory instructions hedges instead of committing. The command line's
`SYSTEM` has no such clause, so there the map rules are appended.

`SYSTEM_DEEP` keeps a narrower honesty rule: it may say which files are
relevant, what is missing, and what is inconsistent between docs and code, but
it may not assert what a function *body* does beyond what the signature and
docstring show, and must instruct the agent to read that specific file first.

### Server endpoints

| Endpoint | Purpose |
|---|---|
| `POST /api/scan` `{dir, force}` | Index a folder **on the server**. Goes through `safe_root`. |
| `POST /api/index` `{root, files, …}` | Store an index built elsewhere. See below. |
| `GET /api/folders` | Pickable folders, each flagged indexed or not. |
| `GET /api/version` | The running promptx version. Check it after updating the NAS without opening the UI. |

`deep_context()` deliberately does **not** go through `safe_root`. An index is
inert data that was already built; rendering it touches no filesystem. That is
precisely what lets a laptop push a map for `/Users/you/project` and then expand
against it from a phone; the server never needs to see those files.

`POST /api/index` has the same trust model as the rest of the hosted server:
none. Anyone on the LAN can store an index. Payloads over 8 MB are rejected.
Keep it on the LAN.

## Verifying what the agent actually did

The verification gate makes a false report harder and more conspicuous. It
cannot make one impossible: promptx emits text and never observes execution,
so an agent can fabricate pasted output wholesale.

`--snap` / `--check` sidesteps that entirely. Instead of trying to make the
agent honest, it makes the agent's honesty irrelevant: promptx records the
state before, looks again after, and runs the tests itself.

```bash
promptx -c . --snap "add retry logic to the api client"   # spec + baseline
# ... hand the work order to your agent ...
promptx -c . --check                                      # what really happened
```

```
SPEC NAMED 2 PATH(S)  (the FILES list, plus files named that are not on LEAVE UNCHANGED)
  [changed]   src/calc.py
  [UNTOUCHED] README.md   <- named in the spec, never changed

ACTUAL CHANGES (2)
  [modified]  src/calc.py
  [modified]  tests/test_calc.py

UNSPECIFIED (1) - changed but not asked for
  ! tests/test_calc.py

TESTS  (run here, not reported by the agent)
  command: python3 -m pytest -q
  before:  1 failed, 1 passed in 0.02s
  after:   3 passed in 0.00s
  -> was failing, now passing

FAIL: 1 specified path(s) never changed; 1 unspecified change(s)
```

Exit code is 1 on any mismatch and 2 when it cannot check, so it composes:
`promptx -c . --check && git commit -am "done"`.

**Which tests run.** The command is chosen from the files on disk (hidden and
skipped folders aside), so the folder does not need `--scan`: `python3 -m pytest -q` when there are Python tests (under
`tests/` or `test/`, or named `test_*.py`), otherwise `npm test`, `cargo test`,
`go test ./...`, `bundle exec rspec`, `mvn -q test` or `./gradlew test` by the
project file at the top level. A project that matches none of these has no tests
run, and the verdict is at best `OK (unproven)`. `--snap` and `--check` execute
your project's code; `--no-tests` stops that.

**How change is detected.** SHA-256 of file contents, falling back to
size+mtime for files over 2 MB. Content hashing matters: `touch` fakes an mtime
change, and an agent that rewrites a file byte-identically has not changed
anything.

**Which files are required.** A work order ends its steps with two lists of
paths. `FILES:` names every file to create, change or delete. `LEAVE UNCHANGED:`
names files the order mentions that must be exactly as they were when the task is
done. The prompt tells the model to leave a file off when unsure, because a file
on neither list is still required. A file is excused only when it is on the second
list and not on the first. Changing an excused file is unspecified and fails.
Excused files are printed as NOT REQUIRED and are watched.

A file the model left off both lists is still required if the order mentions it,
and the report says so. The wording of the "Do NOT" section is never read to
excuse anything.

**A file missing from `FILES:` can be excused.** Do not count on the model leaving
it off both lists: in a test with a local model, 12 of 16 work orders put files
on `LEAVE UNCHANGED:` that they named nowhere else, against the prompt's
instruction. A model that lists everything it is not changing will also list a
file it forgot to put on `FILES:`, and `--check` then passes an agent that skipped
it. Read the NOT REQUIRED list.

`FILES: none` with nothing required and no change is reported as `OK (unproven)`.
It also switches off the rule that a recorded order followed by no change fails,
so an agent that did nothing gets `OK (unproven)` when every file the order
mentions is excused or it mentions none.

A list is ignored unless it can be read in full: one heading in capitals
(`FILES:` or `LEAVE UNCHANGED:`), then one path per line, ending at the other
list, the `VERIFICATION`, `Do NOT` or `STOP RULES` section, or the end of the
order. A `FILES:` path may carry a one-word note such as `(new)` or `(delete)`.
A `LEAVE UNCHANGED:` entry may carry no note, `::test_name` or line number, and
must be a file, not a folder, because a ban on part of a file must not excuse
all of it. Both lists are ignored for an order marked CUT OFF or written as
chained stages. Chained stages, single reply and the 4-gate build ask for no
lists.

Nothing is excused unless **both** lists can be read. If `FILES:` is missing, or
either list is unreadable, every mentioned file counts as work to be done:
editing a file the order says to leave alone then passes, and leaving it alone
fails. The SPEC NAMED line says which lists were read.

**Which files are mentioned:** backticked file paths, plus any indexed file whose
whole name appears in the text. A name that appears only inside a longer path or
word (`api.py` in `tests/test_api.py` or `myapi.py`) is not counted.

Not counted as files: folders, `::test_name` suffixes, quoted HTTP headers
(`Content-Type: application/json`), and commands that only run something, for
the programs promptx knows (`pytest`, `rspec`, `jest`, `vitest`, `phpunit`,
`rails test`, `mix test`, `dotnet test`, `npm ci && npm run build`,
`source .venv/bin/activate`, `python3 scripts/seed.py`, `GET /health`,
`git push`). A command that can write (`> out.json`, `rm build/old.js`, `--fix`,
a formatter without `--check`) still counts, and so does one for a program
promptx does not know, which then reads as a file that never changed. A missing
file that a test command names is still required.

A mention that is not a file at `--snap` is required only when it looks like one:
it has a common source, text or config extension, or it is a path inside a folder
that exists. So `origin/main`, `application/json`, `os.path.join`, `/health`,
`res.json` and a script only a run command names are printed as NOT COUNTED: they
may appear, but nothing fails if they do not. A data or page file written with a
leading slash (`/openapi.json`, `/sitemap.xml`) reads as a route unless its
folder exists, as in `/config/app.json`. `.example`, `.sample` and `.template`
count only after a first extension (`config.json.example`) or on `.env`. Two limits follow. A new file with
an unusual extension, or a new extensionless file in a new folder, is not required
unless `FILES:` lists it. And some code names, such as `Node.js` in backticks,
still read as files. An indexed file (one `--scan` found) that a command runs is
required like any other mention, unless `LEAVE UNCHANGED:` lists it.
A recorded work order with no readable `FILES:` list, followed by no change in a
watched file, fails when it names none, even if the work was done in an unwatched
one. Read the SPEC NAMED list before trusting a verdict.

**Which files are watched.** An edit nobody asked for shows as UNSPECIFIED.
Watched: every file in an ordinary folder (`vendor/` included), hidden files such
as `.env` and `.gitignore`, and hidden folders that hold hand-written config or
source, among them `.github/`, `.vscode/`, `.claude/`, `.cursor/`, `.husky/`,
`.githooks/`, `.devcontainer/`, `.yarn/` and `.server/` (the full list is
`_HIDDEN_WATCHED` in `promptx_index.py`).

Not judged, because builds, installs and tools write there: `build/`, `dist/`,
`target/`, `.next/`, `coverage/`, `node_modules/`, `site-packages/`, `Pods/`,
`DerivedData/`, virtual environments, a Composer `vendor/`, `vendor/bundle/`,
tool subfolders such as `.husky/_/`, `.yarn/cache/` and `.claude/worktrees/`,
every other hidden folder, version control data and Python caches. The report
names each skipped folder on a NOT WATCHED line (version control data and Python
caches aside). So an edit to a committed `dist/` or inside `node_modules/` is
**not** caught unless the order names the file. A few files that tools rewrite
are ignored too, such as `.DS_Store`, `.coverage`, editor swap files and aider's
history.

Both lists are by name, so expect misses. A tool that writes some other hidden
file into the project, a watched config that changes by itself (for example
`.claude/settings.local.json` after you approve a permission), or a test run that
rewrites a file, shows as an unspecified change.

A bare hidden file such as `.env` or `.gitignore` is allowed to change only when
the `FILES:` list names it, or the order writes it as a path (`./.env`).
Mentioning it in the text is not enough, so "Do NOT edit `.env`" is enforced even
with no lists, and a hand-written "Edit `.env`" with no `FILES:` list fails. This
holds for names with no second extension: `.env.local` counts when merely
mentioned.

**[PARTIAL] Known wrong readings.** A test runner not listed above, such as
`tox`, turns the whole command into a required "file", and `cd my\ dir` with a
backslash is not understood. Both fail finished work. A quoted path with a space
is required only if it starts in a folder that exists, so one in a new folder is
not.

**What it still cannot tell you.** If a suite was already green it stays green
whether the agent worked or slept. Tests prove the code works; the *diff*
proves the agent did something. Read both.

## Configuration

Every setting is an environment variable (or a line in `.env`; see
[`.env.example`](../.env.example)). Nothing about a particular network is
built into the code. `promptx` and `promptx-web` read the environment only.
`server.py` gets `.env` through Docker Compose or systemd; run by hand it reads
just the two API keys from the file.

| Variable | Used by | Default |
|---|---|---|
| `OPENROUTER_API_KEY` | all | `main.py` and `web.py` fall back to OpenCode's auth store, `server.py` to its `.env` file |
| `DEEPSEEK_API_KEY` | `server.py` | unset: only needed for the `deepseek-v4-flash` picker option |
| `PROMPTX_MODEL` | `main.py` | `google/gemini-2.5-flash-lite` |
| `PROMPTX_LOCAL_URL` | `main.py`, `web.py` | `http://localhost:11434/v1/chat/completions` |
| `PROMPTX_LOCAL_MODEL` | `main.py`, `web.py` | unset: required for `--local`, names the model your server has loaded |
| `PROMPTX_LOCAL_THINKING` | `main.py`, `web.py`, `server.py` | `off`: local models are asked not to think. `on`: they think, with a 900 s limit instead of 180 and 8000 output tokens (the normal budget if the server refuses 8000) |
| `PROMPTX_SPARK_URL` | `server.py` | `http://localhost:11434/v1/chat/completions`: the Ollama slot |
| `PROMPTX_SPARK_MODEL` | `server.py` | unset: the Ollama slot reports it is not configured |
| `PROMPTX_SPARK_VLLM_URL` | `server.py` | `http://localhost:8000/v1/chat/completions`: the vLLM slot |
| `PROMPTX_SPARK_VLLM_MODEL` | `server.py` | unset: must match what vLLM serves |
| `PROMPTX_LOCAL_LABEL` | `server.py` | unset: the slots read "Local model · vLLM" and "Local model · Ollama"; set it to name your machine |
| `PROMPTX_ROOTS` | `server.py` | `/projects` if it exists, else your home folder; absolute paths separated by commas (or `:` on Linux and macOS) |
| `PROMPTX_HOME_URL` | `server.py` | unset: no back link and no OpenRouter referrer |
| `PROMPTX_MODELS_FILE` | `server.py` | unset: the built-in picker list |
| `PROMPTX_ENV` | `server.py` | `.env` next to `server.py` |
| `PROMPTX_PROJECTS_DIR`, `PROMPTX_UID`, `PROMPTX_GID` | `docker-compose.yml` | `./projects`, `1000`, `1000` |
| `PROMPTX_INDEX_DIR` | all | `~/.promptx/index` for `main.py` and `web.py`; `/app/.index` for `server.py` in Docker, else `.index` next to it |
| `PROMPTX_MAX_FILES` | indexer | `2000`: files recorded in a `--scan` index |
| `PROMPTX_MAX_RENDER_CHARS` | indexer | `240000`: rendered map size (~60K tokens) |
| `PROMPTX_HOSTED_URL` | `main.py` (`--push`) | `http://localhost:7331` |
| `PROMPTX_BIN` | `install.sh` | `~/bin`: where `promptx` and `promptx-web` are installed |

Note the naming split: `server.py` uses `SPARK_*` (kept from the original
setup so existing configs keep working) while the other two use `LOCAL_*`.
Set both if you are configuring a box that runs all three.

### How the key is found

1. `OPENROUTER_API_KEY` in the environment
2. `~/.local/share/opencode/auth.json`, key `openrouter.key` (`main.py`, `web.py`)
3. The `.env` file at `PROMPTX_ENV`, parsed as `KEY=value` lines (`server.py`)

`main.py` and `web.py` use 1 then 2; `server.py` uses 1 then 3.
The key is never logged, never echoed, and never included in an error message.

`server.py` knows one more key: `DEEPSEEK_API_KEY` (environment or the same
`.env` file), used only by the `deepseek-v4-flash` option, which calls
`api.deepseek.com` directly instead of routing through OpenRouter. Separate
key, separate billing, deliberately.

---

## Request parameters

Not configurable without editing the source, but worth knowing:

| Parameter | Value | Why |
|---|---|---|
| `temperature` | `0.3` | Low. You want a consistent format, not creative variety. Autopilot uses `0`. |
| `max_tokens` | `2400` | The system prompt asks for under 250 words; 2400 leaves headroom for deep-map work orders without inviting an essay. The hosted page asks for 4,000 when any output option is changed from the default; Autopilot asks for 600. A `length` finish reason appends an explicit cut-off warning. Reasoning models (`deepseek-v4-flash`) get 6,000, because a thinking model can spend the whole 2,400 budget before it emits anything. A local model with `PROMPTX_LOCAL_THINKING=on` gets 8,000, or the normal budget if the server refuses that. |
| `timeout` | 180s | Generous: a cold model on a loaded local box can be slow. 900s for a local model with `PROMPTX_LOCAL_THINKING=on`. |

`HTTP-Referer` and `X-Title` headers are sent for attribution and appear on your
OpenRouter activity page. The command line sends the author's GitHub profile
address as the referrer, the local page `http://localhost`, and the hosted page only
`PROMPTX_HOME_URL`, when set.

### Reasoning-trace stripping

Some models emit `<think>...</think>` regardless of instructions. All three
split on `</think>` and `</thinking>` and keep only what follows the **last**
marker. Local models are asked not to think unless `PROMPTX_LOCAL_THINKING=on`,
but not every server honors that (LM Studio may ignore it for some models), and
a trace would otherwise be pasted into your coding agent as part of the spec.

---

## Failure modes

| What you see | What happened |
|---|---|
| `no OpenRouter key found` | No key where that program looks. Use `--local` or set the env var. |
| `HTTP 401` | Key is wrong or revoked. |
| `HTTP 402` | OpenRouter credits exhausted. |
| `HTTP 429` | Rate limited, usually the `:free` model. Switch models or wait. |
| `HTTP 404` with a model id | That model id does not exist on OpenRouter. Check [openrouter.ai/models](https://openrouter.ai/models); the aliases your coding agent uses are often not real OpenRouter ids. |
| `cannot reach ...` | Network, or `--local` pointed at a box that is down. |
| Output contains `<think>` | A model whose trace format the stripper does not recognize. Switch models. |
| Output is an essay, not steps | A reasoning model. See [models.md](models.md). |
| Paths in the output do not exist | You forgot `-c`, or the tree got truncated at 600 files; `--scan` goes much deeper. |

### On model ids specifically

`google/gemini-flash-latest` looks reasonable and is not a real OpenRouter id;
it is an alias some coding agents define internally. This cost a debugging cycle
during development. When in doubt:

```bash
curl -s https://openrouter.ai/api/v1/models | python3 -c '
import json,sys
for m in json.load(sys.stdin)["data"]:
    print(m["id"])' | grep gemini
```

---

## Limits worth knowing before you rely on it

- **600 files of context** without `--scan` (2,000 with it by default; raise
  `PROMPTX_MAX_FILES` and `PROMPTX_MAX_RENDER_CHARS` for bigger). Large repos
  get truncated alphabetically; point `-c` at a subdirectory.
- **Names, not contents, unless you `--scan`.** Without an index it cannot
  review code it has never read. The local and hosted pages tell the model not to
  invent findings; the command line's prompt does not. With an index it sees signatures and docstrings,
  but still not function bodies, so it will name the file to read instead of
  guessing what the body does.
- **One interpretation, confidently.** Ambiguity in, a decisive guess out. Read
  before you run.
- **No auth on the hosted server.** LAN only.
- **`--copy` is macOS-only.** It shells out to `pbcopy`. On Linux, swap in
  `xclip -selection clipboard` or `wl-copy` in `main.py`.
