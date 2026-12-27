<p align="center">
  <img src="docs/img/promptx-logo.jpg" alt="promptx: turns a vague request into an explicit prompt, so coding agents execute instead of guessing" width="100%">
</p>

# promptx

**Turns a vague request into an explicit prompt, so coding agents execute
instead of guessing.**

```
you:      "build out the gtm adapters package"

promptx:  1. Create src/gtm_adapters/gtm_adapter.py: abstract base class
             GTMAdapter with method process_event(event: dict) -> dict
          2. Create src/gtm_adapters/strategy_council.py: class
             StrategyCouncil, method evaluate(genome) -> float
          3. Create src/gtm_adapters/strategy_genome.py: dataclass
             StrategyGenome with fields: id, traits, fitness
          4. ONLY THEN edit src/gtm_adapters/__init__.py to import them
          5. Verify: python -c "import src.gtm_adapters"

          Do NOT rewrite __init__.py to fix an ImportError. The error names
          __init__.py but the cause is the missing sibling modules above.
```

You paste the second thing into your coding agent instead of the first.

![promptx in action: pick an indexed project, view its map, type a rough request, let Autopilot suggest the settings, expand, and copy the result](docs/img/promptx-demo.gif)

*The hosted page with a demo project: Autopilot suggests the settings with a
reason for each, the guide explains them, and the result copies with one
click.*

promptx does two jobs:

1. **Index a project.** It reads a folder's structure (file names, imports,
   function signatures, docstrings, doc headings) and keeps a compact map, so
   prompts can name files that actually exist.
2. **Write the prompt.** A fast, cheap model rewrites your request into a
   precise work order, or into another style you pick: a 4-gate build for
   real features, small chained stages for a 2B local model, a requirements
   spec, a single-reply prompt, an image prompt, or just your text with the
   grammar fixed. Not sure which? **Autopilot** has your local model suggest
   the settings. See [Prompt styles](#prompt-styles).

It runs as a command-line tool, a local browser page, and a hosted page for
your whole network. Python standard library only.

## Prompt styles

Pick one style per prompt under **Output shape** on the hosted page, then add
any add-ons.
Not sure which? Type your request and press **Autopilot**: your local model
suggests a style, add-ons, language and format, with one reason each. It is
only a suggestion: change anything, or press Undo. Autopilot appears only when
a local vLLM model is configured, and it never calls a paid API.

![Autopilot's suggestion for a small feature: a work order with Verify first, one reason per choice, and an Undo button](docs/img/promptx-autopilot.png)

Each example below is one real run of Qwen3.8 Flash-Next on a
demo to-do app, December 2026, trimmed for length, with dashes replaced by
colons. They predate the `FILES:` and `LEAVE UNCHANGED:` lists that a work
order now carries.

![The hosted page with the 4-gate build shape and Loop guard selected, and the panel explaining what the combination does](docs/img/promptx-styles.png)

| Style | Use it when | You get |
|---|---|---|
| **Work order** | Your coding agent is capable (Claude, GPT, a large local model) and the task is one clear change. | The order of steps, lists of files to change and to leave, a VERIFICATION section that demands raw output, and a Do NOT list. |
| **Chained stages** | Your coding model is small, or the change is long. Tick **small model** for ~2B models. | 3 to 6 separate prompts you paste one at a time, each making one file or edit and ending with a Check line. |
| **Single reply** | You are asking a chat model with no tools for one answer: a function, a regex, an explanation. | One self-contained prompt with the deliverable, the constraints, the answer format and a check. |
| **Requirements spec** | You need a spec to review or hand off, with every requirement testable. | Numbered "shall" requirements, each with a Verify line; numbers the model cannot infer appear as `[TBD: question]`. |
| **4-gate build** | It is a real feature: new screens, endpoints or data, or a diff too big to review at once. | One prompt that makes your agent settle product, architecture and program design with you, gate by gate, then build in thin slices. Resumable across sessions. |
| **Fix my writing** | You only want your own text cleaned up. | Your text with spelling and grammar fixed. Nothing added. |
| **Image prompt** | You want art direction for an image generator. | Labeled lines (subject, composition, lighting, medium, style, palette, text, aspect ratio, negative prompt) and one merged prompt. |

<details><summary><b>Work order</b>: "add due dates to todos" on the demo project</summary>

~~~~text
READ AS: Add a `due` date field to the `Task` model, persist it, and expose it in the UI.

1. **Modify `app/models.py`**:
   - Read file first.
   - Add `due: str = ""` to `Task` dataclass.
   - Ensure `load_tasks`/`save_tasks` handle this field (JSON serialization).

2. **Modify `app/main.py`**:
   - Read file first.
   - Update `add_task` signature to accept `due` (default `""`).
   - Pass `due` when creating `Task` instances.
   - Ensure `index()` passes tasks with `due` to template.

3. **Modify `templates/index.html`**:
   - Read file first.
   - Add `<span class="due-date">{{ task.due }}</span>` inside task list items.

4. **Modify `static/style.css`**:
   - Read file first.
   - Add `.due-date { color: gray; font-size: 0.9em; margin-left: 10px; }`.

5. **Modify `tests/test_models.py`**:
[... 22 more lines]
~~~~

</details>

<details><summary><b>Chained stages</b>: "add due dates to todos" on the demo project</summary>

~~~~text
READ AS: Add a `due` field to the `Task` model, update storage logic, and expose it in the UI.

Use: paste the stages in order, in one chat. If you start a new chat, paste the current file into the slot.

### Stage 1: Update Task Model
Modify `app/models.py`.
1. Add `due: str = ""` to the `Task` dataclass.
2. Ensure `load_tasks` and `save_tasks` handle the new `due` field correctly (JSON serialization).
3. Read the file first to confirm current structure.

Stop after this stage. Show the full file.
Check: `cat app/models.py` shows `due` in `Task`.

### Stage 2: Update Routes
Modify `app/main.py`.
1. Update `add_task` to accept a `due` argument and pass it to `Task`.
2. Ensure `index` passes tasks with `due` dates to the template.
3. Read `app/main.py` first.

Stop after this stage. Show the full file.
Check: `grep "due" app/main.py` returns matches.

[... 16 more lines]
~~~~

</details>

<details><summary><b>Single reply</b>: "write a Python function that turns 'tomorrow', 'next friday' or '2026-03-01' into a date"</summary>

~~~~text
READ AS: Implement a function that parses natural-language date strings ('tomorrow', 'next friday') and ISO date strings ('2026-03-01') into `datetime.date` objects.

**Deliverable:**
Provide the complete Python code for a single file `date_parser.py`.

**Requirements:**
1. Define `parse_date(text: str) -> datetime.date`.
2. It must handle:
   - `'tomorrow'`: Returns today + 1 day.
   - `'next friday'`: Returns the date of the next Friday (strictly after today).
   - `'YYYY-MM-DD'`: Parses ISO format.
3. Raise `ValueError` for unrecognized formats.
4. Use only standard library (`datetime`, `re`).

**Format:**
Output only the code block.

**Verification:**
Run:
```python
from date_parser import parse_date
import datetime
[... 5 more lines]
~~~~

</details>

<details><summary><b>Requirements spec</b>: "users should be able to set reminders on todos" on the demo project</summary>

~~~~text
READ AS: "Reminders" means a per-task reminder time (datetime) that is stored, displayed, and editable: not a notification system.

R1. The `Task` dataclass in `app/models.py` shall include a `reminder` field of type `str` (ISO 8601 datetime string) with a default of `""`.
Verify R1: `python3 -c "from app.models import Task; assert Task('x').reminder == ''"`

R2. `load_tasks` and `save_tasks` in `app/models.py` shall serialize/deserialize the `reminder` field via JSON.
Verify R2: `python3 -c "from app.models import Task, save_tasks, load_tasks; import tempfile, os; p=tempfile.mktemp(); t=Task('a', reminder='2026-01-01T09:00'); save_tasks(p,[t]); assert load_tasks(p)[0].reminder=='2026-01-01T09:00'; os.remove(p)"`

R3. `add_task` in `app/main.py` shall accept a `reminder` parameter and pass it to `Task`.
Verify R3: `python3 -c "import inspect; from app.main import add_task; assert 'reminder' in inspect.signature(add_task).parameters"`

R4. `templates/index.html` shall display the `reminder` value for each task.
Verify R4: `grep -q 'reminder' templates/index.html`

R5. `templates/settings.html` shall contain a form field named `reminder` for setting a default reminder time.
Verify R5: `grep -q 'name="reminder"' templates/settings.html`
[... 23 more lines]
~~~~

</details>

<details><summary><b>4-gate build</b>: "let users share a todo list with a teammate" on the demo project</summary>

~~~~text
Use: paste this whole prompt into your coding agent. It stops at each gate: reply approve, or say what to change. In a new session, paste it again and it resumes from the status file.

READ AS: Implementing a shared list feature where multiple users can view and modify the same task list, likely via a shared identifier or link.

FEATURE: Shared Todo Lists. Folder: docs/plans/shared-todo-lists/

GOAL: Enable users to share their todo list with a teammate. The system must allow a user to generate a shareable link or identifier for their current list. When a teammate accesses this link, they must see the same tasks and be able to add, complete, or modify tasks, with changes reflected for all participants. The implementation must handle concurrent access safely. The existing single-user JSON storage model must be adapted to support multiple distinct lists.

KNOWN CONTEXT:
- `app/models.py`: Currently stores tasks in a single JSON file. Must be refactored to support multiple lists identified by unique IDs.
- `app/main.py`: Contains routes for index, add, complete, and settings. Must add routes for sharing and accessing shared lists.
- `app/settings.py`: Manages user-specific settings. May need extension to store list IDs or sharing preferences.
- `templates/index.html`: Renders the current single list. Must be updated to handle shared list views.
- `tests/test_models.py`: Tests current single-list storage. Must be extended to test multi-list operations.

OPEN QUESTIONS:
1. How is the "current user" identified? Is there a login system, or is the list identified solely by a URL token?
2. Should the shared link allow editing by default, or should there be a read-only mode option?
3. How should the JSON storage structure change? (e.g., one file per list, or one file with multiple list objects?)
4. What is the expected behavior when a shared list is deleted by the owner?

[... then the fixed 4-gate process added by promptx: STATE, APPROVAL RULE, GATE 1 to 4, AFTER EACH SLICE; 17 more lines]
~~~~

</details>

<details><summary><b>Fix my writing</b>: "the app dont save todos when i close the browser, can u fix it so they stays"</summary>

~~~~text
The app doesn't save todos when I close the browser. Can you fix it so they stay?
~~~~

</details>

<details><summary><b>Image prompt</b>: "a friendly mascot for a todo app"</summary>

~~~~text
Subject: A cute, round, friendly mascot character for a productivity app, resembling a soft, white cloud-like blob with large expressive eyes and a gentle smile, holding a glowing green checkmark icon in one hand and a small clipboard in the other
Composition: Centered subject, medium shot, character facing forward with a slight tilt to the right, clean negative space around the character for UI integration
Lighting: Soft, even studio lighting with a subtle rim light from the top left to define edges, no harsh shadows, bright and airy atmosphere
Medium: 3D render, Pixar-style animation aesthetic, smooth subsurface scattering on skin, high-quality shading
Style and mood: Approachable, helpful, energetic, trustworthy, minimalist, modern UI design, cheerful
Color palette: Soft white, pastel blue, mint green, warm yellow accents, clean background
Text in image: none
Aspect ratio: 1:1
Negative prompt: scary, dark, complex background, text, watermark, low resolution, blurry, distorted limbs, extra fingers, aggressive expression
Prompt: A cute, round, friendly mascot character for a productivity app, resembling a soft, white cloud-like blob with large expressive eyes and a gentle smile, holding a glowing green checkmark icon in one hand and a small clipboard in the other, centered subject, medium shot, character facing forward with a slight tilt to the right, clean negative space, soft, even studio lighting with a subtle rim light from the top left, 3D render, Pixar-style animation aesthetic, smooth subsurface scattering, high-quality shading, approachable, helpful, energetic, trustworthy, minimalist, modern UI design, cheerful, soft white, pastel blue, mint green, warm yellow accents, clean background
~~~~

</details>

Add-ons, language levels, formats and the extra fields are described in
[Output styles](#output-styles-hosted-page) below. The 4-gate build follows
the software factory workflow of [Dex Horthy](https://x.com/dexhorthy) ([HumanLayer](https://humanlayer.dev)). See [Credits](#credits).

---

## Why this exists

A local 80B model was asked to "build out the gtm adapters package." It wrote
`src/gtm_adapters/__init__.py`, whose imports referenced three sibling modules
that did not exist. The import failed. The model saw an error naming
`__init__.py`, so it rewrote `__init__.py`. Same failure. It did this **ten
times** before it got killed.

The model wasn't broken. It was **fixing the file the error named instead of
creating the files that were missing**, a diagnostic step smaller models
frequently get wrong.

The lesson generalizes: local models follow explicit instructions well and
infer badly. Ambiguity is what makes them loop.

So split the job. A cheap fast model (about $0.10 per million tokens, or free
on your own GPU) converts your intent into a precise spec. Your coding model,
good at execution and weak at inference, runs it.

---

## What's new

### 0.10.0: new layout and safer scans

Details are in [CHANGELOG.md](CHANGELOG.md).

- `--check` runs your tests in folders that were never scanned, watches hidden
  files and hand-written config folders, and fails finished work less often over
  routes, code names and run commands.
- Work orders list the files to change and the files to leave alone.
- Scans never read through a symlinked file.
- Local models are asked not to think unless `PROMPTX_LOCAL_THINKING=on`.
- The local page refuses requests from other web pages.
- Both web pages have a new layout. They start light, with a dark toggle.

### 0.9.0: Autopilot

Type a request and press **Autopilot**: the local model you already run
(vLLM) reads it and fills in the style settings, with a reason for each
choice. It never calls a paid API, runs with thinking off (median 4.1
seconds on Qwen4-35B-A3B, measured with `scripts/autopilot-report.py`), and
changes nothing unless its answer is valid.
Undo puts your previous settings back.

### 0.8.0: the 4-gate build

A new output shape for real features: **4-gate build**. It produces one
prompt that makes your coding agent decide the product, the architecture and
the program design in short documents you approve, before any code, and then
build in thin end-to-end slices. The process text is fixed and added by
promptx, so a model cannot drop the approval or resume rules. Based on the
software factory workflow of [Dex Horthy](https://x.com/dexhorthy) ([HumanLayer](https://humanlayer.dev)).

### 0.7.0: browser scans match the command line

**Pick folder on this computer** used to approximate Python files with
patterns, and matched the command line's map on about 9% of standard-library
files. It now sends names and signatures (never function bodies or values)
for the server to parse with the same code. 99.8% of 1,785 standard-library
files and of 40,315 third-party files give an identical map; the rest differ
only in a shorter docstring summary. See
[CHANGELOG.md](CHANGELOG.md).

### 0.6.0: configure everything in `.env`

Keys, local model servers, which folders may be scanned, the picker's model
list and its labels are all settings now. Nothing about one particular network
is built into the code. See [Configure it](#configure-it).

### 0.5.0: two jobs, two buttons

The hosted page is now three numbered steps:

- **1 Project**: pick a folder and press **Scan folder** (or **Rescan
  folder**). **View project map** shows a **Summary** (folders, file types,
  entry points, busiest files) or the **Full map** the expander reads, each
  with a copy button.
- **2 Request**: your text, the output style, and **Expand prompt**. A
  "Using project" chip shows which folder the prompt will use.
- **3 Result**: chained-stage output is split into **one box per stage**,
  in paste order, each with a copy button that appears on hover, a "done"
  tick, and **Copy all stages**. For small models, the stop rules are
  attached to every stage.

### 0.4.0: output styles

The hosted page gained output styles, a live guide that explains each
combination, a vague-word lint, and presets saved on the server. Details in
[Output styles](#output-styles-hosted-page) below.

Full history in [CHANGELOG.md](CHANGELOG.md).

---

## Install

```bash
git clone https://github.com/NathanMaine/promptx.git
cd promptx
./install.sh
```

That puts `promptx` and `promptx-web` in `~/bin` and makes sure `~/bin` is on
your `PATH`.

**API key.** `promptx` and `promptx-web` read `OPENROUTER_API_KEY` from the
environment (`export OPENROUTER_API_KEY=...`), and fall back to OpenCode's auth
store at `~/.local/share/opencode/auth.json` if you already use OpenRouter
there. They do not read `.env`; that file is for the hosted page. Get a key at
[openrouter.ai](https://openrouter.ai). The local options need no key.

No dependencies: Python 3.9+ standard library only, on purpose. It should run
on a NAS with no pip.

---

## Configure it

The hosted page takes its settings from one `.env` file, which Docker Compose
loads (with systemd, copy it to `/etc/promptx.env`). `python3 server.py` run by
hand reads only the two API keys from it. `promptx` and `promptx-web` never read
`.env`: export what they need in your shell. Start from the template:

```bash
cp .env.example .env
chmod 600 .env
```

| You want | Set |
|---|---|
| Cloud models (all OpenRouter models in the picker) | `OPENROUTER_API_KEY` |
| DeepSeek direct | `DEEPSEEK_API_KEY` |
| Your own GPU (Ollama, vLLM, LM Studio, llama.cpp) | `PROMPTX_SPARK_URL` / `PROMPTX_SPARK_MODEL` and `PROMPTX_SPARK_VLLM_URL` / `PROMPTX_SPARK_VLLM_MODEL` for the hosted page; `PROMPTX_LOCAL_URL` / `PROMPTX_LOCAL_MODEL` for the command line. The model name must match what the server has loaded. |
| What the picker calls your machine | `PROMPTX_LOCAL_LABEL` (blank: "Local model") |
| Which folders the hosted page may scan | Docker: `PROMPTX_PROJECTS_DIR` (mounted read-only at `/projects`). Without Docker: `PROMPTX_ROOTS`. |
| Your own list of models in the picker | `PROMPTX_MODELS_FILE`, a JSON list (format in [docs/deployment.md](docs/deployment.md#your-own-model-list)) |
| A link back to your dashboard | `PROMPTX_HOME_URL` |
| The **Autopilot** button | `PROMPTX_SPARK_VLLM_URL` and `PROMPTX_SPARK_VLLM_MODEL` (it uses only that local model) |
| Local models think or not | `PROMPTX_LOCAL_THINKING` = `off` (default) or `on` (slower: 900 s limit instead of 180) |

Every setting is described in [`.env.example`](.env.example) and
[docs/documentation.md](docs/documentation.md#configuration).

---

## Three ways to run it

| | Command line | Local page | Hosted page |
|---|---|---|---|
| Start | `promptx ...` | `promptx-web` (http://localhost:7331) | `server.py` on a NAS or server, usually via Docker |
| Who uses it | you, in a terminal | you, on this machine | anyone on your network |
| Project index | `--scan`, `--push` | file names, or an index built by `--scan` | scan, push, map viewer |
| Output styles, guide, lint, presets | no | no | **yes** |
| Snapshot and check | `--snap`, `--check` | no | no |

### Command line

```bash
promptx -c . --copy "add retry logic to the api client"   # expand, copy to clipboard
promptx -c . -x "add retry logic to the api client"       # expand, then run via opencode
promptx -c . "add retry logic to the api client"          # just print it
promptx --models                                          # list suggested models
promptx --version                                         # which promptx is this?
promptx -m anthropic/claude-haiku-4.5 "..."               # pick a different model
promptx --local "..."                                     # use your own GPU, free
promptx -c . --snap "add retry logic"                     # spec + record baseline
promptx -c . --check                                      # verify what the agent did
```

**The `-c .` matters more than anything else here.** It sends the real file
tree along with your request, so the expander names paths that actually exist
instead of inventing plausible ones. Without it you get confident fiction.

### Local page

```bash
promptx-web          # opens http://localhost:7331
```

A request box, a remembered project folder, a model picker with notes on what
each model is good at, your recent expansions, and a light/dark toggle.

### Hosted page

![A request with vague words flagged, the MiniCPM coder preset, and the panel explaining the combination](docs/img/promptx-request.png)

Run `server.py` on a NAS or any always-on box and it's a bookmark from your
phone, your laptop, anywhere on the LAN. Besides the cloud models, the picker
offers two free local engines on your own hardware: a vLLM slot (quicker, one
model loaded at a time) and an Ollama slot (always loaded). Either slot takes
any OpenAI-compatible endpoint through environment variables.

The controls are on the left and the result on the right; in a window narrower
than 1024 px they stack. Both web pages start light, whatever your system is set
to. The button at the top right switches to dark, and the browser remembers it.

[docs/deployment.md](docs/deployment.md) covers the Docker deployment (the
image tag is the version, so update and rollback are a tag change) and a
systemd unit, because `nohup` does not survive a reboot.

**The hosted page has no login.** Anyone who can reach it can spend your API
keys and read or overwrite its project maps, and a hostile web page open in a
browser on your network may be able to as well. Read
[Security](docs/documentation.md#security) before running it.

---

## Output styles (hosted page)

Pick a **shape** (one), any **add-ons**, a **language** level and a
**format**. A panel called **What this combination does**, above the
**Expand prompt** button, explains as you click what the combination will produce and warns about combinations that
fight each other or overload a small model. **Show instructions** displays the exact system prompt and message.

**Autopilot** (beside the Request box) fills all of this in for you. Your local vLLM
model reads the request and picks a shape, add-ons, language and format, with
a short reason for each, shown under the request. Change anything you like;
**Undo** restores what you had, including any text you typed in More
afterwards. It runs only on your own model (never a paid API), with thinking
off, and if the model is unreachable or gives an unusable answer your
settings stay as they were. The button appears only when
`PROMPTX_SPARK_VLLM_MODEL` is set.

**Shapes**

| Shape | You get |
|---|---|
| Work order | The order of steps, lists of files to change and to leave, a verification section that demands raw output, and a Do NOT list. The default. |
| Chained stages | 3 to 6 separate prompts, each making one file or one edit and ending with a "Check:" line. The **small model** switch keeps each stage under 120 words for ~2B models. |
| Single reply | One self-contained prompt that a chat model answers in one reply, with no tools. |
| Requirements spec | Numbered "shall" requirements, each with an acceptance check. Numbers the model cannot infer appear as `[TBD: question]`. |
| 4-gate build | One prompt that runs a feature through four approval gates in your coding agent: Product, Architecture, Program Design, then Vertical Slices. The agent keeps a status file in `docs/plans/<feature>/`, stops for your approval at each gate and after each slice, and resumes from the file in a new session. The model writes the feature, goal, open questions and the real files it will touch; promptx adds the fixed gate process. Trivial requests get a short work order instead. The workflow comes from [Dex Horthy](https://x.com/dexhorthy) ([HumanLayer](https://humanlayer.dev)). |
| Fix my writing | Your text with spelling and grammar fixed. Nothing added. |
| Image prompt | Labeled lines for an image generator: subject, composition, lighting, camera or medium, style, palette, text, aspect ratio, negative prompt. |

**Add-ons**: Verify first (answer, then error-finding questions, then a
revision), Reason step by step, Plan then wait, Test first, Loop guard (stop
rules: no stray deletes, stop after 3 failures, a step budget, stop on
repetition), Ask before guessing, Self-review, Alternative approaches,
Fact-check list. Add-ons that cannot apply to the chosen shape are disabled.

**Language**: Off, Pragmatic or Strict plain technical English, following
[ASD-STE100](https://www.asd-ste100.org/)-style rules (short sentences, active voice, condition first, one
word per meaning). It is "STE-style": promptx applies the writing rules, not
the official STE dictionary.

**Format**: Markdown, XML tags (works well with Claude), or plain text.

**More**: Role, Audience / background, Exclude, Examples, and What went wrong
last time. These go into your message, never into the system prompt.

![Chained-stage output split into one card per stage, each with a Done box, a Copy stage button and the stop rules](docs/img/promptx-stages.png)

**Guarantees in code, not by sampling.** If Loop guard is on and the model
leaves the stop rules out, promptx adds the standard ones and says so. For an
indexed folder, promptx appends a verification section to a Work order that
lacks one. It judges that by words ("verif" plus "verbatim", "exactly as
printed" or "do not summarize") anywhere in the text, so an order that merely
uses them gets none.

**Vague-word lint.** Deterministic, no model call. Chips under your request
flag words that hide the real ask ("fast", "simple", "easy"), and chips under
the result flag weak wording in the output. Word lists come from NASA Goddard's
requirements-writing study (weak phrases such as "as appropriate" and "be able
to"; vague amounts such as "large" and "many"), STE-style checks (long
sentences, possible passive voice, condition after the command, synonym drift),
and promptx's own list of vague prompt words, which you can switch off. Each
chip names its source.

**Presets.** Five built in (MiniCPM coder, Claude build, Fix my writing,
Requirements, Image prompt), plus your own, saved on the server. Every save or
delete keeps a copy of the previous preset file (the last 20).

---

## Project index: `--scan`

By default promptx sees **file names only**. That is enough to build things,
but a good model will correctly *refuse* anything that depends on what the code
actually says:

> *"I cannot write this work order. 'Update all documentation' requires me to
> read the actual content of existing docs and code to know what is outdated. I
> cannot see file contents, only names."*

That refusal is right, and `--scan` fixes it. (Do not count on it from the
command line: only the local and hosted pages tell the model not to invent
findings.)

```bash
promptx -c . --scan          # build the map (incremental: only changed files)
promptx -c . "update all documentation for this project"
```

Now the same request produces a file-by-file work order that names real
functions and real gaps.

**It sends structure, not source.** Per file: imports, class and function
signatures, and docstrings. Per document: the heading outline. That is about
50 tokens per file instead of about 4,000, so a whole project fits in a few
thousand tokens.

The map holds **2,000 files by default** and renders up to about 60K tokens.
For bigger projects, `export PROMPTX_MAX_FILES=5000
PROMPTX_MAX_RENDER_CHARS=500000` before `--scan` and keep them set: the render
limit applies each time the map is used, and the hosted server needs its own.
Pair the result with a 1M-context expander such as `qwen3.8-max`.

The map is cached as JSON under `~/.promptx/index/`. Re-running `--scan` after
editing two files re-reads two files; everything else is matched by size and
modification time and reused.

```bash
promptx --folders            # what's indexed, how many files, when scanned
promptx -c . --scan --push   # also upload the map to the hosted instance
```

![The map summary of a demo project, opened with View map](docs/img/promptx-project-map.png)

**On the hosted page**, the folder box in the top bar does the same: **Scan
folder** for folders the server can see, or **Local folder…** to scan a folder in
your browser and upload only the map. **View map** shows what was indexed.
Since 0.7.0 both paths build the same map for Python files: the browser sends
names and signatures only (no function bodies or values) and the server parses
them with the command line's code.

### `--push`, for projects that live on your laptop

The hosted copy on a NAS cannot see `/Users/you/myproject`. `--push` scans
locally, where the files are, and uploads **only the map**. The hosted page
then lists that folder and can expand against it from any device, including
ones that have no access to those files at all.

What travels: file paths, imports, signatures, docstring summaries, headings,
and config *key names*. Not code bodies, and not config values. **Two things go
as written**, so keep secrets out of them: the first non-heading line of each
text or Markdown file (up to 160 characters), and JavaScript or TypeScript
`function` signatures, default values included.

---

## Don't trust the agent's report: check it

An agent once said *"All 6 tests pass"* after running one file with 2 tests in
it. Another claimed 19/21 for a 23-test suite and listed a file it never
edited. A sterner prompt does not fix that: a claim cannot be verified by
asking the claimant more firmly.

`--snap` records the state of your project (content hashes, plus the current
test result) together with the work order. `--check` looks again afterwards:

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

promptx runs the tests itself, on your machine; the agent's pasted output is
never consulted. Exit code 1 on any mismatch and 2 when it cannot check (no
snapshot), so it composes: `promptx -c . --check && git commit -am "done"`.
With no test command to run, the best verdict is `OK (unproven)`.

Build output and installed packages (`build/`, `dist/`, `node_modules/` and the
like) are not judged unless the work order names the file. The report names
those folders on a `NOT WATCHED` line.

A file on the work order's `LEAVE UNCHANGED:` list, and not on its `FILES:`
list, is not demanded, and editing it fails the check. That holds only when
**both** lists are readable. If `FILES:` is missing or either list is
unreadable, nothing is excused, and editing a file the order says to leave alone
can pass. A file the model
forgot to put on `FILES:` can end up on `LEAVE UNCHANGED:`, so read the NOT
REQUIRED list. See the
[documentation](docs/documentation.md) for the exact rule.

**[PARTIAL]** `--check` reads the order's text, and two shapes still fail
finished work: a test runner it does not know, such as `tox`, and `cd my\ dir`
written with a backslash (quotes work).

---

## When to use it, and when not to

**Use it for build tasks.** Creating files, adding features, refactoring:
anywhere the agent needs a precise target. This is where the loops happen and
where the payoff is.

**For investigate tasks (audits, code review, "what does this module actually
do"), index the folder first.** Without an index promptx sees only file names
and cannot answer. With one it becomes a good *planner*: asked to audit
this project for security problems, it named `safe_root()` (path traversal),
`store_index()` (what it accepts and writes) and `scan()` (symlink handling),
with what to check in each. It still will not tell you whether `safe_root()`
has a bug; that needs the function body, so it tells the agent to read that
file rather than inventing a finding.

**For small local models, use Chained stages with the small model switch.**
One file per stage and a check you can do by hand. Add Loop guard to put the
stop rules in every stage.

**Skip it when you're already specific.** "Fix the typo on line 42 of
`utils.py`" does not need expanding, and promptx will pad it if you insist.

---

## Which model to use

The model you pick in promptx is the **expander**: it rewrites your request.
It is not the model you paste the result into.

The default is `google/gemini-2.5-flash-lite`: about $0.10 per million input
tokens, fast, and it never leaks reasoning traces into the output.

| Model | Cost | What it's good for |
|---|---|---|
| `google/gemini-2.5-flash-lite` | $0.10/M | The default. Balanced and clean. |
| `qwen/qwen3.7-flash` | $0.03/M | Cheap, with 1M context: good for very large project trees. |
| `qwen/qwen3.8-max` | $2/M in, $6/M out | Flagship Qwen, 1M context: for huge scanned maps where the cheap tier drops structure. |
| `deepseek-v4-flash` | $0.14/M in, $0.28/M out | DeepSeek direct (hosted page): 1M-context reasoning model with its own key and a bigger token budget. |
| `meta-llama/llama-3.1-8b-instruct` | $0.02/M | Rigid and literal. Use when you already know exactly what you want. |
| `inclusionai/ling-3.0-flash:free` | was free | OpenRouter returned "Not Found" for this id on 2026-12-26. It is still in the picker. |
| `anthropic/claude-haiku-4.5` | ~$1/M | Catches the things you did *not* say. Worth the money on a gnarly refactor. |
| `--local` / local engines | free | Your own GPU, private and free. The hosted page splits this into a vLLM slot and an Ollama slot. `<think>` traces are stripped. |

**Prefer non-reasoning models.** This is one-shot rewriting, not a problem to
solve. Reasoning models burn tokens thinking about it and leak traces into the
output. The one exception, `deepseek-v4-flash`, gets a bigger budget instead.

Longer comparison in [docs/models.md](docs/models.md).

---

## Read the output before you run it

promptx commits **confidently to one interpretation** of an ambiguous request.
Asked to "review the platform end to end and make sure there is 100% coverage,"
it picked *test* coverage and produced a spec for writing a test file. That's a
defensible reading. It may not have been the intended one.

When a request has more than one reasonable reading, the model is told to start
with a `READ AS:` line naming the one it chose, so a wrong guess costs you a second.
Reword and press **Try again** before pasting. A bad spec you catch in ten
seconds beats a wrong implementation you catch in an hour.

---

## What's in here

| Path | What it is |
|---|---|
| [main.py](main.py) | The command-line tool. Installed as `promptx`. |
| [web.py](web.py) | Local browser page. Installed as `promptx-web`. |
| [server.py](server.py) | The hosted page: its interface, model descriptions, history, and the JSON API. |
| [promptx_styles.py](promptx_styles.py) | Output styles, the combination guide, the vague-word lint, stage splitting, the map summary, and presets. |
| [promptx_index.py](promptx_index.py) | The structural indexer behind `--scan` and the map. |
| [promptx_local.py](promptx_local.py) | Calls to your own model server: the thinking setting, its time limits, and the retry when a server rejects it. |
| [promptx_version.py](promptx_version.py) + [VERSION](VERSION) | Which release this is: shown by `--version`, in the page footers, and at `GET /api/version`. |
| [docs/img/](docs/img/) | The banner, screenshots and demo GIF in this README (screenshots made with a demo project). |
| [tests/](tests/) | Standard-library unit tests: `python3 -m unittest discover -s tests`. |
| [Dockerfile](Dockerfile) + [docker-compose.yml](docker-compose.yml) | The hosted deployment; the image tag carries the version. |
| [install.sh](install.sh) | Installer. |
| [.env.example](.env.example) | Template for every setting the hosted page and Docker Compose read. |
| [scripts/pre-commit](scripts/pre-commit) + [scripts/install-hooks.sh](scripts/install-hooks.sh) | Optional commit hook that blocks anything shaped like a live key. Each clone installs it once. |
| [AUDIT_AND_PLAN.md](AUDIT_AND_PLAN.md) | Historical audit record, with a status note at the top. |
| [systemd/promptx.service](systemd/promptx.service) | Keeps `server.py` alive across reboots without Docker. |
| [scripts/add-promptx-tile.sh](scripts/add-promptx-tile.sh) | Adds a promptx tile to a containerized nginx dashboard. |
| [scripts/autopilot-report.py](scripts/autopilot-report.py) | Runs 12 sample requests through a server's Autopilot and prints each suggestion and its timing. |
| [scripts/emdash-report.py](scripts/emdash-report.py) | Measures how often a model writes em dashes in work orders, with and without the no-em-dash rule in the system prompt. |
| [scripts/parity-report.py](scripts/parity-report.py) | Measures how often a browser scan's Python map matches the command line's. |
| [docs/](docs/) | Full reference, model notes, deployment, prompt design. |

## Docs

- [docs/documentation.md](docs/documentation.md): complete reference, with every flag, every environment variable, and the HTTP API
- [docs/models.md](docs/models.md): picking an expander model, and why reasoning models are a poor fit here
- [docs/deployment.md](docs/deployment.md): hosting it on a NAS or server with Docker (recommended) or systemd, and pointing the local options at your own hardware
- [docs/prompt-design.md](docs/prompt-design.md): why the system prompt says what it says, and what happened when it didn't
- [docs/FIELD-NOTES.md](docs/FIELD-NOTES.md): running log of bugs found in real use, what fixed them, and what is still open
- [CHANGELOG.md](CHANGELOG.md): every release, with rollback notes

## Credits

These people and documents shaped promptx's prompting directly. Thank you.

| Who / what | What promptx took from it |
|---|---|
| [Dex Horthy](https://x.com/dexhorthy), [HumanLayer](https://humanlayer.dev) ([GitHub](https://github.com/humanlayer)) | The **4-gate build** style: Product, Architecture, Program Design and Vertical Slices, with approval at each gate, decisions made in documents before code, and tracer-bullet slices. |
| [Maciej Dziuba](https://github.com/Maciejdziuba), [The Software Factory Playbook](https://gist.github.com/Maciejdziuba/88890d7e0eeefa5a8738bbe9fd5e20b8) | The write-up of Dex Horthy's workflow that the 4-gate build was built from, from his episode on [David Ondrej's podcast](https://www.youtube.com/@DavidOndrej). promptx uses its own wording. |
| William M. Wilson (NASA Goddard, Software Assurance Technology Center), [*Writing Effective Requirements Specifications*](https://www.csc.kth.se/utbildning/kth/kurser/DD1363/NASARequirements.html) | The **Requirements spec** style, and the weak-phrase, vague-amount and option-word lists the vague-word lint checks for. |
| NASA Kennedy Space Center, [*Technical Documentation Style Guide*, KSC-DF-107 Rev F](https://standards.nasa.gov/sites/default/files/standards/KSC/F/0/ksc-df-107_rev_f_07082017.pdf) | The fixed strength words (must/shall, should, will) used in every style, the plain-language rules, and the warning, caution, note order of the Loop guard stop rules. |
| [ASD-STE100 Simplified Technical English](https://www.asd-ste100.org/) | The Pragmatic and Strict **Language** levels. promptx applies its writing rules, not the official STE dictionary. |

## License

MIT. See [LICENSE](LICENSE).

## Found a bug?

Open an issue. The [bug template](.github/ISSUE_TEMPLATE/bug_report.md) asks
for the two things that matter most: the output verbatim, and whether the
folder was indexed.

[docs/FIELD-NOTES.md](docs/FIELD-NOTES.md) lists the bugs found in real use
with their diagnosis, plus the main problems still open. Worth a look before filing, and
the open ones are the best place to contribute.
