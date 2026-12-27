# Changelog

Notable changes. Bug detail (symptom, diagnosis, fix) lives in
[docs/FIELD-NOTES.md](docs/FIELD-NOTES.md); this is the summary.

## Unreleased

### Fixed
- `--check` passed work that skipped a new file named like `response.py` or
  `process.py`, or ending in `.env.example`, `.env.production`, `.svelte`,
  `.graphql`, `.prisma`, `.gradle` or `config.json.example`. Those are required
  again.
- `--check` failed finished work when the order quoted a header such as
  `Content-Type: application/json`, a route such as `/openapi.json`, a test run
  such as `bundle exec rspec spec/x_spec.rb`, or `cd ./folder && pytest ...`.
- A quoted argument in a test run was lost. `--check` passed work that skipped
  `pytest "tests/test_x.py"`, and failed finished work for
  `cd "my dir" && pytest tests/x.py`.
- An order recorded before this change keeps its old list of files. Run
  `--snap` again.

## 0.10.0 - 2026-12-26

### Security
- A scan followed a symlinked file to its target, anywhere on the machine, and
  put what it found (first lines, docstrings, signatures, config key names) in
  the map sent to the model. A link to the project's own `.env` did the same.
  Linked files are now listed by name and never read. A map stored by an older
  version shows file names only until it is scanned again: `--scan`, or Rescan
  in the hosted page. A map pushed to a hosted instance is not cleaned: run
  `--push` again.
- The local page (`promptx-web`) accepts only `localhost` and `127.0.0.1`, and
  only its own origin, so another web page cannot use your API key through it.

### Documentation
- Brought the docs into line with the code. They now say which programs read
  `.env`, what a scan uploads as written, what the hosted server leaves
  unprotected, when `--check` excuses nothing, and that OpenRouter returned
  "Not Found" for `inclusionai/ling-3.0-flash:free` on 2026-12-26.

### Changed
- Both web pages have a new layout. On the hosted page the controls are on the
  left and the result on the right (stacked in a window narrower than 1024 px),
  the project folder and model list are in a top bar, the map opens in a dialog,
  and each chained stage is a card with its own Done box and Copy stage button.
  The local page is one centred card.
- Both pages now start light and no longer follow the system's dark setting. A
  toggle switches to dark and the browser remembers it; the local page has one
  for the first time.
- Renamed on the hosted page: **Pick folder on this computer** is **Local
  folder…**, **View project map** is **View map**, and **Show the instructions
  sent to the model** is **Show instructions**. A single result is copied with
  **Copy prompt** above it.
- Pressing Expand again while a request is running does nothing.
- Work orders now carry two lists: `FILES:` (files to create, change or delete,
  or `none`) and `LEAVE UNCHANGED:` (named files that must stay as they are). `--check`
  excuses a file that is on the second and not the first, so obeying "Do NOT
  edit `x`" passes and editing `x` fails. Such files are printed as NOT REQUIRED.
  Every other named file is required, as before, and so is every listed one. A
  missing, cut off or unreadable list excuses nothing. The stages, single reply
  and 4-gate styles ask for no lists. A model may list every other file as
  unchanged; a file it then forgets on `FILES:` is excused.
- Local models no longer think unless `PROMPTX_LOCAL_THINKING=on`. Unset used to
  mean "the model decides". The setting now applies to `--local` and the local
  page too, not only the hosted page. `on` waits 900 s and asks for 8000
  output tokens, falling back to the normal budget if the server refuses. Run `install.sh` again to get the new `promptx_local.py`.

### Fixed
- `--check` ran no tests in a folder that had not been scanned, and exited 0
  with a failing suite. It also missed tests added after a scan. The test command
  now comes from the files on disk, so `--snap` and `--check` run tests where
  they did not before. A project with Python tests needs `pytest` installed.
- A thinking model served by Ollama could spend the whole 180 s reasoning and
  return nothing. `off` was also ignored by Ollama, which reads
  `reasoning_effort`, not `chat_template_kwargs`.
- `--check` printed `OK` and exited 0 when the test run timed out or could not
  start. It now fails. When no tests ran it says `OK (unproven)`.
- `--check` printed `OK` for a recorded work order that named no file and was
  followed by no change on disk. It now fails. Finished work done only where
  `--check` does not look, such as `build/`, fails too when the order
  names no file.
- `--check` passed unrequested edits to `.env`, `.gitignore`, CI workflows and
  other hidden files, and to `vendor/`. Hidden files, hand-written config folders
  such as `.github/`, and `vendor/` are now watched. Build and install output
  (`build/`, `dist/`, `node_modules/` and the like) is still not judged, and the
  report now names those folders. A snapshot taken by an older version is
  refused: take a new one.
- `--check` failed finished work over routes, MIME types, code names such as
  `os.path.join`, commands such as `python3 scripts/seed.py`, and an indexed file
  name found inside a longer word. These are no longer required files; the report
  lists the ones it did not count. A route or
  code name that ends in a file extension still counts. A new extensionless file in a new folder is
  no longer required unless `FILES:` lists it.
- `--snap` hung on a named pipe in the folder.
- `--snap` refuses a folder that does not exist.
- A model reply that is empty, null or not JSON is now an error. It could
  crash the request or return an empty work order.
- A project stored under a folder named `build`, `dist`, `venv` or `target`
  was described to the model as empty.
- `-c` with a missing folder is an error on the command line.
- `--check` failed finished work when the order mentioned a test or inspection
  command such as `python3 -m pytest tests/`, a folder, a path with a line
  number or test name, or a dot-folder path. It also required `api.py` when the
  order named `tests/test_api.py`.
- After one `--scan`, the command line and local page kept sending that map.
  It is now refreshed before use.
- The folder list showed snapshots and saved presets as folders, and after
  `--snap` the hosted picker showed the project with 0 files.
- `-x` ran `opencode` in the current folder, not the `-c` folder, and exited 0
  when it failed.

## 0.9.2 - 2026-12-05

### Changed
- The model is told not to use em dashes. Rule 6 of the work-order prompt
  (hosted page, command line and local web UI) now ends with "Never use the
  em dash character (U+2014); use a colon, comma, semicolon, period or
  parentheses instead." Fix my writing and Image prompt, which do not use
  that prompt, get the same sentence.
- Measured on Qwen4-35B-A3B (local vLLM, thinking off), 3 requests x 3 runs
  against a demo project: 9 of 9 work orders had em dashes before (137 in
  total), 1 of 9 after (5 in total). Output length did not change (median
  448 vs 447 words). It is an instruction, not a filter: a model can still
  write one.
- A test checks that every shape's system prompt carries the rule.

## 0.9.1 - 2026-12-05

### Changed
- Em dashes are gone from the code, docs, page and prompts, replaced with
  plain punctuation. The page title is now "promptx: Prompt Expander".
- The model-facing system prompt changed in five punctuation marks only; no
  wording changed. The v0.3.0 prompt guard test allows exactly those swaps.
- The Python map now writes a docstring summary or `sys.path` note after
  `  # ` instead of an em dash (`def f(a)  # Doc.`), in both the browser and
  command-line scanners. Saved index entries for unchanged files keep the old
  separator until the file changes or the folder is force-rescanned.

## 0.9.0 - 2026-12-04

### Added
- **Autopilot** button on the hosted page (step 2, next to Preset). Your
  local vLLM model reads the request and suggests a shape, add-ons, language
  and format, with a short reason for each. It is a suggestion: the settings
  are filled in, you can change anything, and Undo restores what you had.
  `POST /api/autopilot`.
- Local model only. The button is shown only when `PROMPTX_SPARK_VLLM_MODEL`
  is set; Autopilot never calls OpenRouter or DeepSeek. It always sends
  thinking off and temperature 0.
- The model's answer is treated as untrusted: it is parsed as JSON and passed
  through the same whitelist as any options. An unknown shape, invalid JSON,
  a timeout or an unreachable server leaves your settings unchanged and says
  why. Add-ons, language or format that do not fit are dropped and listed.
- Measured on Qwen4-35B-A3B (vLLM, thinking off) with
  `scripts/autopilot-report.py --repeat 2` (12 varied requests, 24 answers):
  0 errors, 2.8 to 5.8 s, median 4.1 s; one earlier run took 11.6 s while the
  model server was busy. A rename got Work order, a shared-list feature
  4-gate build, an email Fix my writing, a logo Image prompt, a one-cent bug
  Test first, "make it better" Work order with Ask before guessing.
- Undo restores only the five settings Autopilot changed, so text typed in
  More afterwards survives; running Autopilot again keeps the settings from
  before the first suggestion.
- `scripts/autopilot-report.py`: rerun the measurement above against any
  promptx server.

### Fixed
- README: the style examples are labeled Qwen3.8 Flash-Next without
  "(thinking off)", which could not be confirmed for those runs.

## 0.8.1 - 2026-12-04

### Added
- `PROMPTX_LOCAL_THINKING` (`on`, `off`, or unset) for the two local model
  slots on the hosted page. `on`/`off` sends
  `chat_template_kwargs.enable_thinking`; unset sends nothing, as before.
  Measured on Qwen4-35B-A3B (vLLM, one GB10 box), which thinks by default:
  thinking off cut a work order from 17.0 s to 6.2 s and chained stages from
  52.9 s to 15.8 s, where thinking had used 2,129 of the 4,000-token budget.
  An invalid value stops the server at startup with a plain message.

## 0.8.0 - 2026-12-04

A new output shape: **4-gate build**, after Dex Horthy's (HumanLayer)
software factory workflow.

### Added
- **4-gate build** produces one prompt for a coding agent that works through
  four approval gates: Product (problem, success metric, announcement,
  mockups), Architecture, Program Design (files, signatures, tests, least
  confident decisions) and Vertical Slices (a thin end-to-end slice first,
  then one capability per slice). The agent keeps
  `docs/plans/<feature>/00-status.md`, stops for approval at each gate and
  after each slice, and resumes from that file in a new session.
- The model writes only what depends on the request: the feature and folder,
  the goal, the existing files it will touch (from the project map) and the
  open questions for you. promptx appends the fixed process in code
  (`ensure_gates`). Measured on Qwen, a model asked to write the whole
  process paraphrased it, dropped the resume and approval rules, and
  answered the product questions itself.
- A trivial request (a rename, a typo) gets a short work order instead,
  marked `TRIVIAL: no gates needed.`
- With Loop guard, the STOP RULES budget applies to each gate and each slice
  separately, not to the whole feature.
- Plan, then wait is not offered with this shape: the gates already stop.
- Typical length on Qwen: about 590 to 720 words, about 450 of them the fixed
  process.
- README: a **Prompt styles** section near the top, with one real Qwen
  example of each style on the demo project and a screenshot of the style
  picker.

## 0.7.0 - 2026-12-04

Browser scans of Python files now produce the same map as the command line
(closes #5).

### Changed
- **Pick folder on this computer** sends a skeleton of each `.py` file
  alongside its outline, and the server parses it with the command line's
  `_python_outline`. The skeleton holds only what that parser reads: imports,
  def and class names with argument names, a safe start of the first line of
  the module and of each top-level def and class docstring (plain text up to
  the first backslash, tab or control character, at most the 160 characters
  the map keeps), method names, top-level UPPERCASE names and the last argument of
  `sys.path` calls. Bodies, assigned values, default values, annotations and
  base classes are not sent. The skeleton is not stored. The status line says
  how many Python files were parsed exactly.
- Measured with `scripts/parity-report.py` (Python 3.12.8): the browser map
  is identical to the command line's for 1,781 of 1,785 standard-library
  files (the 0.6.0 regex outline: 155, 8.7%) and 40,224 of 40,315
  site-packages files (0.6.0: 4,718, 11.7%). The rest (4 and 91) have the
  same entries with a docstring summary cut shorter, because their first
  line has an escape or backslash, or the docstring is written in
  parentheses or as joined strings. None differ in any other way.
- Anything the skeleton cannot cut safely (an unusual docstring, an import
  or `sys.path` line that is not a plain statement) is left out rather than
  sent whole. If a skeleton does not parse on the server, or the page's 16 MB
  skeleton budget runs out, that file keeps the fallback outline uploaded
  beside it.
- The fallback outline for a `.py` file is now the regex outline of its
  skeleton, not of the source, so it cannot carry anything the skeleton
  does not. (A regex over real source picked up default values such as
  `push=False`, strings and, in odd cases, body code.) If no skeleton can be
  built, the fallback is empty.

### Fixed
- `promptx_index`: a `sys.path.insert(...)` argument nested thousands of
  levels deep, or a huge integer literal there, raised an error and aborted
  the scan; it now shows `?`.

### Added
- `tests/test_browser_parity.py`: runs the page's skeleton code under node.
  It requires identical outlines (or, for docstrings, a shorter summary)
  for 42 tricky fixtures, every Python file in this repo and 400
  standard-library files; checks that 23 inputs that once
  leaked body text, values or defaults leak nothing anywhere in the upload;
  checks speed on a 390 KB default value; and checks the server side
  (skeletons parsed and never stored, fallback, the POST size limit). Node
  tests are skipped without node.
- `scripts/parity-report.py`: the measurement above, rerunnable on any
  folder (`python3 scripts/parity-report.py ~/code`).
- POST bodies over 32 MB, or with a negative length, are refused before
  being read.

### Upgrading
- Nothing to configure. Indexes built by an earlier browser scan keep their
  regex outlines until the folder is picked again.

## 0.6.0 - 2026-12-03

Portable configuration: nothing about one particular network, user or machine
is built into the code any more. Everything is a setting in `.env`.

### Added
- `PROMPTX_ROOTS`: the folders the hosted page may list and scan
  (comma-separated). Unset: `/projects` if it exists (the Docker mount),
  otherwise the home folder.
- `PROMPTX_LOCAL_LABEL`: what the picker calls your machine, as in
  "GPU box (local · vLLM)". Blank: "Local model · vLLM".
- `PROMPTX_HOME_URL`: optional "← Home" link at the top of the page, also sent
  to OpenRouter as the app referrer. Unset: no link and no referrer.
- `PROMPTX_MODELS_FILE`: replace the picker's model list with your own JSON
  list. A malformed file stops the server at startup with a plain message.
- Docker settings `PROMPTX_PROJECTS_DIR` (mounted read-only at `/projects`),
  `PROMPTX_UID` and `PROMPTX_GID`.
- README section "Configure it"; `docs/deployment.md` rewritten around
  `.env`; `.env.example` rewritten as a commented template.

### Changed
- Local model servers default to `localhost`, with **no default model name**:
  a local option whose model is not set says so on the page (or, for
  `promptx --local`, on the command line) instead of guessing.
- `server.py` reads `.env` from next to itself by default (`PROMPTX_ENV`).
- `PROMPTX_HOSTED_URL` (where `--push` uploads) defaults to
  `http://localhost:7331`.
- `systemd/` files use placeholders (`promptx` user, `/opt/promptx`).
- `scripts/add-promptx-tile.sh` is configurable (`PROMPTX_URL`, `DASH_PORT`,
  `DASH_SECTION`, `DASH_HOST_COPY`) instead of naming one dashboard.

### Removed
- `scripts/nas-setup.sh`: a one-time migration for one particular NAS. The
  systemd unit in `systemd/` and the Docker setup cover the same ground.

### Upgrading an existing install
Earlier versions had one particular setup's folders, addresses and model
names as defaults. Before upgrading, add the values you relied on to `.env`:
`PROMPTX_SPARK_URL`, `PROMPTX_SPARK_MODEL`, `PROMPTX_SPARK_VLLM_URL`,
`PROMPTX_SPARK_VLLM_MODEL`, and optionally `PROMPTX_LOCAL_LABEL` and
`PROMPTX_HOME_URL`.

**Project folders and saved indexes.** Indexes are stored under the folder's
path. The new compose file mounts your projects at `/projects`, so a folder
scanned as `/data/projects/app` becomes `/projects/app` and reads as "not
indexed" until you rescan it (indexes pushed from another machine are not
affected). To keep your existing paths and indexes instead, keep your old
volume lines in `docker-compose.yml` and set `PROMPTX_ROOTS` to those paths.

**File access.** The container now runs as `PROMPTX_UID`:`PROMPTX_GID`,
default `1000:1000`. If it previously ran with another group (for example
`1000:10`) to read your project files, set `PROMPTX_GID` to that group.

**Local servers in Docker.** The new default `localhost` means the container
itself. Set the local URLs to your model server's LAN address.

### Rollback
`image: promptx:0.5.0` in `docker-compose.yml`, then
`docker compose up -d --no-build`.

## 0.5.0 - 2026-12-03

### Changed
- **The page is three numbered steps**, so the two features each have their
  own go button: **1 Project** (pick a folder, then Scan folder / Rescan
  folder, or Pick folder on this computer), **2 Request** (styles, guide,
  expander model, **Expand prompt**), **3 Result**. A "Using project: X"
  chip next to Expand prompt shows which folder the prompt will use; its
  close button drops the folder for this prompt.

### Added
- **One box per stage.** Chained-stages output is split into separate,
  labeled code boxes, each with a "done" tick. With "small model" on, the
  STOP RULES are appended to every stage, so each pasted stage carries them.
  Anything promptx appends (cut-off warning, plan lint) is shown in its own
  box. Other shapes stay one box. `parts` in the `/api/expand` response.
- **Hover-to-copy** on every result and map box: a Copy button appears in
  the top-right corner on hover (always visible on touch screens), with a
  fallback for the plain-HTTP NAS page where the clipboard API is blocked.
- **View project map** for an indexed folder: **Summary** (folders, file
  types, entry points, README line, busiest files) or **Full map** (the exact
  structural map the expander reads). `POST /api/map`, no model call.

- **Loop guard is guaranteed in code.** If Loop guard is on and the expander
  leaves the STOP RULES out (seen in testing with Qwen), promptx appends the
  standard rules and says so on the page; with "small model" they are then
  attached to every stage like any other rules.
- **Copy all stages** button, and a warning above the stages when the output
  was cut off at the token limit.

### Fixed (independent review)
- Stage headings inside code fences no longer split a stage.
- STOP RULES are found wherever the model puts them (before, between or after
  the stages) and end at the next heading, so a trailing notes section is not
  copied into every stage; ordinary sentences like "Stop rules apply" are not
  mistaken for the section.
- Preset history prunes only its own numbered copies, so files named another
  way can never crowd them out.
- The "Using project" chip is hidden for Fix my writing and Image prompt,
  which do not use a folder.
- A malformed index pushed from another machine gives a clear error in the
  map viewer instead of a dead request.
- The copy button reports failure instead of always saying "Copied".
- The map viewer clears after a rescan instead of showing the old map.

### Fixed (CodeRabbit review)
- An empty index shows "0 files" in the map viewer instead of "not indexed".
- Promptx-added STOP RULES close an unfinished code fence first, so they are
  still attached to every stage when the output was cut off mid-code.
- Tilde (`~~~`) code fences are masked like backtick fences.
- A slow map response can no longer appear after you switched folders.
- Single reply no longer accepts Plan then wait, Test first, Ask before
  guessing or Loop guard, which need tools or follow-up it forbids.
- Preset history copies are numbered in sequence instead of by clock, so a
  backward clock change cannot make pruning delete the newest copy.

### Rollback
`image: promptx:0.4.0` (or `0.3.0`) in `docker-compose.yml`, then
`docker compose up -d --no-build`.

## 0.4.0 - 2026-12-03

### Added
- **Output styles** on the hosted page, sent as an optional `opts` object on
  `POST /api/expand`. With no `opts` (or all defaults) the model payload is
  byte-identical to 0.3.0, so old clients and history are unaffected.
  - Shapes (pick one): Work order (the 0.3.0 output), Chained stages (with a
    "small model" switch for ~2B models such as MiniCPM5), Single reply,
    Requirements spec (numbered "shall" statements with acceptance checks),
    Fix my writing (grammar only, no expanding), Image prompt (art direction
    for image generators).
  - Add-ons (any): Verify first, Reason step by step, Plan then wait, Test
    first, Loop guard, Ask before guessing, Self-review, Alternative
    approaches, Fact-check list.
  - Plain technical English: Off, Pragmatic, Strict (ASD-STE100 style).
  - Format: Markdown, XML tags, Plain text.
  - Five free-text fields under "More": Role, Audience / background, Exclude,
    Examples, What went wrong last time. These go into the user message,
    never the system prompt.
- **Vague-word lint**, deterministic, no model call. Flags weak phrases and
  vague amounts (word lists from NASA GSFC's requirements study, Wilson),
  ASD-STE100-style issues (long sentences, possible passive voice, condition
  after the command, synonym drift, hedges, filler), and promptx's own list of
  vague prompt words (can be switched off). Runs on your request as you type
  (`POST /api/lint`) and on every expansion (`lint` in the response).
- **Presets stored on the NAS** (`presets.json` in the index directory) and
  picked from the page. Five built-ins: MiniCPM coder, Claude build, Fix my
  writing, Requirements, Image prompt. Every save or delete first copies the
  previous file to `presets-history/` (last 20 kept), so any preset change
  can be undone. `GET /api/presets`, `POST /api/presets` (`save` / `delete`).
- **"What this combination does" guide**, live under the options: the
  expected output, what each selected option adds, warnings for combinations
  that work against each other or overload a small model, and a typical
  length (word counts measured on Qwen with no add-ons). "Show the exact
  instructions sent to the model" displays the composed system prompt and
  your message. `POST /api/guide`, no model call.
- Version stamp on every expansion: the response carries `version` and the
  applied `opts`, and the history list shows the model, style and version
  that produced each entry.
- `tests/test_styles.py`: 36 stdlib unit tests, including a check that no
  `opts` reproduces the 0.3.0 system prompts (read from the `v0.3.0` git tag)
  and payload exactly, and a guide check across all 27,648 option
  combinations.

### Changed
- Token budget is 4000 when any style option is set (was a fixed 2400);
  defaults keep 2400.
- The code-built VERIFICATION block for indexed folders is only appended to
  the Work order shape.
- `/api/version` also reports `styles_schema`.

### Hardening (from an independent review before release)
- Non-string option values (lists, objects) are ignored instead of crashing
  the request.
- A corrupt or hand-broken `presets.json` is reported on the page and saves
  are refused, instead of the file silently reading as empty and being
  overwritten. Earlier copies stay in `presets-history/`.
- History copies are named by nanosecond timestamp, so pruning always removes
  the oldest.
- Saving over an existing preset name asks first.
- The output lint covers only the model's text, not blocks promptx appends.
- Fix my writing and Image prompt ignore the Language level, so a strict
  level can never turn your "should" into "must". Image prompt ignores Role.
- The guide panel drops stale responses, and its instructions view is labeled
  as showing the request without a project folder.

### Rollback
Images are tagged by version, so rolling back is a tag swap: set
`image: promptx:0.3.0` in `docker-compose.yml`, then
`docker compose up -d --no-build`. The `--no-build` matters: the compose file
also has a `build:` section, so without it a missing `promptx:0.3.0` image
would be rebuilt from the current (0.4.0) checkout and tagged 0.3.0. With it,
a missing image fails loudly instead. 0.3.0 ignores the new `opts` field and never reads `presets.json`, so the
saved presets stay on disk for a later re-upgrade.

## 0.3.0 - 2026-08-05

### Added
- Two local engines in the hosted picker, so you can choose per request:
  **Spark (local · vLLM)**, the quicker path with one model live at a time,
  and **Spark (local · Ollama)**, the always-loaded fallback. Each has its
  own endpoint/model env vars (`PROMPTX_SPARK_VLLM_URL` /
  `PROMPTX_SPARK_VLLM_MODEL` alongside the existing `PROMPTX_SPARK_*`).
  Both stay free and on-LAN.
- Docker deployment: `Dockerfile` + `docker-compose.yml`. The image is tagged
  with the VERSION file, so updates and rollbacks are tag swaps: no
  hand-copied files, no NAS-local drift to merge. Compose runs the container
  read-only with no-new-privileges, read-only project mounts, keys via
  `env_file`, the index on a volume, and a healthcheck on `/api/version`.
- Upstream of the DeepSeek direct integration that shipped NAS-only in 0.2.0:
  `deepseek-v4-flash` in the hosted picker, `DEEPSEEK_API_KEY` (env or
  `.env`), dedicated `api.deepseek.com` endpoint, and a 6,000-token budget so
  the reasoning model has room to think *and* answer. Now documented in
  `models.md`, `documentation.md`, and `.env.example` so a redeploy from the
  repo alone carries it.

## 0.2.0 - 2026-08-05

First numbered release. Everything under the old "Unreleased" heading ships
with it, plus the below.

### Added
- `qwen/qwen3.8-max` as an expander option in all three UIs: flagship Qwen
  with a 1M context window, for huge scanned maps where the cheap tier drops
  structure ($2/M in, $6/M out).
- Versioning. `VERSION` file + `promptx_version.py`: shown by
  `promptx --version`, in both web UI footers, in the hosted server's startup
  log, and at `GET /api/version`, so you can tell which release a NAS
  container is running without opening it. `install.sh` ships both files.
- `docs/deployment.md`: new section "Updating a running install", covering the Docker
  bind-mount-at-/app flow, version check, rollback.

### Changed
- File limits raised for large projects: index default 400 → **2,000 files**,
  rendered map 60K → **240K characters** (~60K tokens). Both are now env
  overrides (`PROMPTX_MAX_FILES`, `PROMPTX_MAX_RENDER_CHARS`), so huge repos
  paired with a 1M-context expander can go further still.
- Name-only trees (`-c` without `--scan`) 120/150 → **600 paths** in all
  three apps.
- Browser-side scanner cap 400 → 2,000, matching the CLI default; pushed-index
  upload limit 4 MB → 8 MB.

### Fixed
- Scanner parity: the browser scanner skipped `.env` config outlines the CLI
  recorded, and the CLI lacked the browser's `Pods`/`DerivedData` skips. Both
  sets now match.
- Stale docs: the request-parameters table still said `max_tokens: 900`; it
  has been 2400 since the truncation fix.

## Unreleased (shipped as 0.2.0)

### Added
- Structural indexing (`promptx_index.py`). Sends signatures, docstrings, and
  heading outlines instead of source (19x compression measured on this repo),
  so the expander can answer questions about existing code rather than refusing.
- `--scan`, `--push`, `--folders`. `--push` uploads a map built on the machine
  that has the files, so a hosted instance can serve projects it cannot see.
- Browser-side folder scanning in the hosted UI, with real per-file progress.
- Deterministic verification gate. Derived from the index, not from a model.
- Pre-commit secret scanner (`scripts/install-hooks.sh`).
- `--snap` / `--check`: verification by observation. Records content hashes and
  the test result before the agent works; afterwards reports specified paths
  never touched, unspecified changes, and the before/after suite result from an
  independent run. Exit 1 on mismatch. Closes #2 and #3.
- Plan lint: four mechanical coherence checks on every generated work order:
  create-existing, use-before-create, phantom paths, unreachable verification.
  Catches the FIELD-NOTES bug-8 spec verbatim. Mostly closes #1.
- `READ AS:` line: ambiguous requests now declare the chosen reading on line
  one instead of resolving it silently. Closes #4.
- Indiscriminate-suite detection in `--check`: green-before/green-after with
  identical counts now yields `OK (unproven)` instead of a bare OK, and build
  specs must include a test that fails before and passes after.
- Three defects caught by adversarial self-review the same day they shipped:
  indiscriminate detection was dead code (summary strings embed wall-clock
  timing, so equality never matched a real suite), the phantom-path lint
  false-positived on every Do-NOT section, and the create-existing check
  matched only the literal verb "create". All fixed and retested in both
  directions; see FIELD-NOTES bug 10.

### Fixed
- Work orders silently truncated at `max_tokens` (900 -> 2400, plus an explicit
  warning when `finish_reason == "length"`).
- `sys.path` manipulation was invisible to the map, so bare imports looked like
  missing modules and the expander told agents to create files that existed.
- `SYSTEM_DEEP` contradicted `SYSTEM` when indexing landed.
- Browser extractors matched inside docstrings; `^(\s*)` mislabelled every
  top-level function as a nested method.
- The folder picker demanded an absolute path browsers do not expose.
- A Refresh button was offered for folders the server cannot reach.

### Documentation
- `docs/FIELD-NOTES.md`: a running log of every bug found in real use.
- `docs/deployment.md`: UGOS ships `gpasswd`, not `usermod`.
