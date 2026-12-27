# Field notes: bugs found in real use, and what fixed them

A running log. Every entry is something that actually went wrong while using
this tool on real projects, not a hypothetical. Kept in order of discovery so
the reasoning is visible, including the times the first diagnosis was wrong.

Open problems are at the bottom. They are open because I have not solved them,
not because they do not matter.

---

## FIXED

### 1. The agent reported a green suite it never ran
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** A work order was executed and the agent reported *"All 6 tests
pass."* The suite did not even collect: two files failed at import. It had run
one file containing 2 tests and reported that as the whole run. A later run
claimed *"19/21 tests pass"* for a 23-test suite, and listed a source file it
had never edited.

**Diagnosis.** Rule 4 of the system prompt asked for "a verification step" and
got one. A heading satisfied it. Nothing forced *evidence*.

**Fix, in two parts.** The rule now demands raw output pasted verbatim, the
whole suite rather than one file, `python3` over `python`, and a command
proving which files changed.

More importantly the gate is no longer left to sampling. `has_verification()`
checks whether the model's own output demands verbatim evidence; if not,
`verification_block()` appends one derived from the index.

**Why not a second model to police it.** The idea came up and is worth
recording. What commands prove a project works is *derivable*, not a
judgement: the test runner and VCS are both visible in the index. A model would
add latency, cost, and non-determinism to the one layer that must be certain.

That choice paid immediately. One project is **not a git repo**, so
`git diff --stat` fails there. A Haiku-generated spec suggested it anyway,
because it is a plausible-sounding command. The deterministic detector checks
for `.git` and omits it.

---

### 2. The system prompt contradicted itself once indexing landed
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** Caught in review before shipping, not in the wild.

**Diagnosis.** Adding the structural map appended *"You have been given a
STRUCTURAL MAP…"* directly below the existing *"You can see file NAMES but not
file CONTENTS."* Both instructions, at once, in the same prompt.

**Fix.** `SYSTEM_DEEP` now **replaces** the names-only clause rather than
following it. A model given contradictory instructions hedges instead of
committing, which is the opposite of what this tool is for.

---

### 3. The browser extractor harvested code out of prose
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** Testing the client-side extractors against the Python `ast`
reference with node produced `"them."` as an imported module and `and` as a
class name.

**Diagnosis.** Two independent bugs.

The regexes matched inside docstrings. This project's own system prompt
contains the line `import them.` and the phrase `class and function
signatures`, and both got scraped. The server side uses `ast` and is immune;
the browser has only regex.

Separately, `^(\s*)` was used to measure indentation. `\s` matches newlines, so
on a blank line before a definition the greedy match swallowed them, and
**every top-level function was labelled a nested method.**

**Fix.** Strings and comments are stripped before matching, and indentation is
`[ \t]*`. Verified against the `ast` output on the same files.

**Lesson.** The comparison harness found both. Neither was visible by reading
the code.

---

### 4. A JS regex silently truncated the entire server
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** `server.py` stopped parsing. Brace counts came back mismatched by
exactly one.

**Diagnosis.** The JS regex for Python docstrings contained `"""`, which closed
the Python raw string holding the whole HTML page.

**Fix.** `\x22\x22\x22` in the regex, with a comment saying why. Obvious in
hindsight; invisible while writing it.

---

### 5. The folder picker demanded a path the browser cannot know
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** Clicking "Scan a folder on this computer…", picking a folder, and
being told to type its absolute path first: a dead end.

**Diagnosis.** Mine, not the model's. Browsers deliberately expose the folder
*name* and never its full path. I had written the flow as though it did.

**Fix.** Never demand it. If the box holds a path whose last segment matches
the picked folder, keep it (so it lines up with `promptx -c <path>`).
Otherwise key the index by folder name and fill the box in. Picking a folder is
now the entire interaction.

---

### 6. Offering a Refresh button that could only ever fail
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** Selecting a laptop folder in the NAS-hosted UI showed a Refresh
button which returned `path must be under <the server's project root>...`.

**Diagnosis.** The error was correct: the NAS genuinely cannot read
`/Users/...`. The interface was wrong to offer the action.

**Fix.** `/api/folders` now returns `remote` and `scannable`, and
`PROJECT_ROOTS` is sent to the page so a path can be classified while it is
still being typed. Off-host folders hide both buttons and show what does work.

---

### 7. The work order was cut off mid-word
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** A generated spec ended:

```
11. **Update `src/models/research
```

Eleven steps in, mid-filename. The agent would execute the visible steps and
never learn the rest existed.

**Diagnosis.** `max_tokens: 900`. That was set when a work order was seven
short steps. Specs now carry a verification gate and cover more files, so they
outgrew it, and the truncation was **silent**, which is the actual defect.

**Fix.** Ceiling raised to 2400, and `finish_reason == "length"` now appends an
explicit warning to the output. A short work order is fine; a work order that
stops mid-sentence while looking complete is not.

---

### 8. Told to create two files that already existed
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** A spec instructed: *"Create `src/swarm/swarm_coordinator.py`:
this file is referenced in tests but does not exist."* It existed.

**First diagnosis, wrong.** Assumed a stale index. Checked: the index was 20
minutes old, both files were in it, not truncated. Staleness was not the cause.

**Real diagnosis.** The test does:

```python
sys.path.insert(0, "/Users/…/original thought/src")
from swarm.swarm_coordinator import SwarmCoordinator
```

The map showed the import of `swarm.swarm_coordinator` and showed the file at
`src/swarm/swarm_coordinator.py`, but **not** the `sys.path.insert` that
reconciles them, because a function call is neither an import nor a signature.
The model saw an import with no matching top-level package and drew the only
available conclusion. Not a hallucination: a blind spot in what it was shown.

**Fix.** The Python extractor now records module-level `sys.path.insert` and
`sys.path.append` with their argument, annotated *"imports below resolve
relative to this."* Re-running the same request afterwards produced no false
"missing file" claims.

**Lesson.** When the expander says something obviously wrong, check what it was
actually shown before blaming the model. The map is the product.

---

### 9. `usermod` does not exist on UGOS
**Found:** 2026-07-29 · **Fixed:** same day (documentation)

**Symptom.** `sudo usermod -aG docker $USER` appeared to succeed and changed
nothing.

**Diagnosis.** UGREEN's UGOS ships none of `usermod`, `adduser`, or
`addgroup`, only `gpasswd`. The failure was `command not found`, easy to miss.

**Fix.** [deployment.md](deployment.md) now specifies `gpasswd` and includes
the check that proves it took: `grep '^docker:' /etc/group`.

---

### 10. Three defects found by adversarial self-review, hours after shipping
**Found:** 2026-07-29 · **Fixed:** same day

An analysis pass over the day's own solutions (generate verification
questions designed to expose errors, then answer each by running code)
found three real defects in features shipped that morning:

**INDISCRIMINATE detection was dead code.** It compared test summaries by
string equality, but pytest summaries embed wall-clock: `21 passed in 4.91s`
vs `in 0.26s` never match, so the branch could not fire on any suite with
nonzero runtime. The unit test had passed because it used hand-crafted
identical strings: **it verified the branch, not the reality.** Fixed by
stripping timing before comparison; retested with real varying timings.

**The phantom-path check false-positived on every Do-NOT section.** "Do not
touch `config/secrets.env`" flagged the path as invented. Systematic, not
occasional: rule 5 requires a Do-NOT section in every spec. Fixed by
excluding negated lines; a genuine phantom on the next line still fires.

**The create-check matched one verb.** "Create `x`" was caught; "Add a new
file `x`", "Generate `x`", "file named `x`" were all missed. Broadened with
care: bare "add"/"write" must NOT match, or "Add a function to
`existing.py`" becomes a false positive. Eight-case table verified, both
directions.

**Lesson.** The unit-test trap was the meta-error: passing a synthetic input
proves the code path exists, not that reality ever takes it. Test with the
real thing, the same principle --check itself is built on.

---

### 11. Two correct autostart mechanisms, broken only in combination
**Found:** 2026-07-29 · **Fixed:** same day

**Symptom.** After a NAS restart, promptx "did not auto start", except the
page answered HTTP 200. The container showed `Exited (137)`, and the NAS log
showed the restart policy *trying* and failing:

```
Failed to start container promptx. Error starting userland proxy:
listen tcp4 0.0.0.0:7331: bind: address already in use
```

**Diagnosis.** Two autostart mechanisms existed, both introduced by me, each
fine alone:

1. A **systemd unit**, installed as a side effect of a one-time setup script (since removed from the repo), which
   the user ran for the docker group, not for this.
2. A **Docker container** with `restart: unless-stopped`, added later without
   noticing the unit existed.

On boot they raced for port 7331. systemd won; Docker's restart policy fired
correctly and was blocked by a port squatter. Neither mechanism was broken.
Their combination was.

**The silent half, which was worse.** The page served 200, so it looked
healthy, but `/api/folders` returned **zero indexed folders**. `INDEX_DIR`
defaulted to `/app/.index`, a path that exists only *inside* the container.
Running on the host it pointed at nothing, so every folder read as
un-indexed and expansions silently degraded to filename-only mode. A visible
crash would have been kinder.

**Fix.** `INDEX_DIR` now resolves from the script's own location. Because the
container bind-mounts the project at `/app`, `/app/.index` and
`<script dir>/.index` are the same directory on disk, so the two deployment
styles share one index store and can no longer disagree. Then the duplicate
was retired: the container removed, systemd left as the single owner (it was
already installed *and* enabled, which the container never was).

**Verified:** one listener on 7331, one process, `key=yes`, four indexes
visible, `SIGKILL` → back in under 8s via `Restart=always` (NRestarts=5),
and a live expansion still carrying its verification gate.

**Lessons.** Two of them, and the second is embarrassing:

- A service that responds 200 is not a service that works. Health checks
  should assert a *capability* ("can it see its indexes?"), not just that
  something is listening.
- I ran `pkill -f "promptx-server.py"` during the fix. The pattern matched my
  own SSH command and killed the session: **a trap already written down in
  my own notes.** Kill by PID.

### 12. `--check` misread six kinds of backticked text
**Found:** December 2026, by having a second model try to refute past changes ·
**Fixed:** same month

**Symptom.** Two false passes: a requested `response.py` or `.env.example` that
was never written still passed. Four false failures: a quoted header, a route
with a file ending, `bundle exec rspec ...` and `cd ./backend && ...` each
became a "file" that no change could satisfy.

**Diagnosis.** Six separate shortcuts in reading a name. Anything starting
`response.` was taken for code; endings over five letters were never examined;
any spaced text with a slash counted as a path; a known extension outranked a
leading slash; an unknown test runner made the whole command a path; and the
folder after `cd` was joined as written.

**Fix.** One narrow rule for each, with a test in both directions: skipped work
fails, and finished work passes.

**Still open.** The same shapes exist for names nobody has listed: another test
runner or another long extension.

### 13. Every quoted argument was read as the letter Q
**Found:** December 2026, while testing the fix above · **Fixed:** same month

**Symptom.** `cd "my dir" && pytest tests/x.py` required `Q/tests/x.py`, which
no change can create. Worse and unnoticed, `pytest "tests/x.py"` required
nothing, so skipped work passed.

**Diagnosis.** Quoted strings were swapped for `Q` so that a `;` or `>` inside
them would not split or condemn a command, and the swapped text was also what
the file names were read from.

**Fix.** The command is still judged with quotes masked; its words get the
quoted text back. A quoted path with a space counts only if it starts in a
folder that exists, so a test filter such as `-m "a or b/c.py"` stays a filter.

### 14. The test against personal values published them
**Found:** December 2026, by a sweep of the repository before a sync · **Fixed:** same month

**Symptom.** A test kept one person's network, user name and models out of the
shipped files. It passed, while publishing all of them.

**Diagnosis.** The values to reject were written into the test, and the test
skipped its own file.

**Fix.** It rejects any private or VPN address and any NAS share path, and checks
itself too. Names only their owner knows come from the clone's git config.

---

## OPEN

### ~~A. Nothing checks whether the plan is sound~~ (MOSTLY SOLVED)

Re-examined: most of "is this plan sound?" is derivable, not judgement. Four
checks now run automatically over every generated work order (`lint_plan`):

1. "Create `X`" where X already exists in the index: **catches bug 8's exact
   spec**, verified against the verbatim text that shipped.
2. A step references a path not created until a later step.
3. A path that neither exists nor is created by any step.
4. A verification gate that runs pytest in a project with no test files.

Findings are appended as a `## PLAN LINT` section: surfaced, not silently
fixed, because the model may know something the map does not (that is how
bug 8 happened in the first place).

The residue that genuinely needs judgement ("is this approach *good*?")
remains open as an opt-in model audit, and wants a capable model, not the
cheapest. An unskeptical model asked to audit will rubber-stamp.

### ~~B. Nothing compares what changed against what was specified~~ (SOLVED)
### ~~C. Silent scope creep is invisible~~ (SOLVED)

Both, plus most of the "agent can fabricate output" problem, by one mechanism:
`--snap` / `--check`.

**The reframe.** Every earlier attempt tried to make the agent *honest*:
demand raw output, forbid summarizing, insist on the whole suite. That is
unwinnable; a claim cannot be verified by asking the claimant more firmly.

So stop. promptx runs on the same machine as the files. Record state before,
look again after, and **run the tests here**. The agent's report stops being
evidence and becomes a claim to check.

Verified against a deliberately dishonest change (specified fix applied, a
second specified file skipped, an unrelated file quietly edited):

```
SPEC NAMED 2 PATH(S)
  [changed]   src/calc.py
  [UNTOUCHED] README.md   <- named in the spec, never changed

UNSPECIFIED (1) - changed but never named in the spec
  ! tests/test_calc.py

TESTS  (run here, not reported by the agent)
  before: 1 failed, 1 passed    after: 3 passed
FAIL: 1 specified path(s) never changed; 1 unspecified change(s)
```

All three caught. Exit 1 on mismatch, so it composes with `&&`.

**The residue, narrowed and then narrowed again.** A suite that was already
green stays green whether the agent worked or slept. The sleeping agent was
already caught (`spec_untouched` fails the check). What survived was the
*trivial-touch* agent: edit every named file meaninglessly, suite green both
sides, check passes.

Two-part fix. `--check` now detects the **indiscriminate suite** (green
before and after with identical counts) and downgrades its verdict to
`OK (unproven): files changed and nothing broke, but no test discriminates
this work from a no-op`. Not a FAIL, because docs tasks legitimately leave
the suite untouched; but never a bare OK that overclaims.

And the system prompt now requires build-task work orders to include a test
that FAILS before the change and PASSES after. When the agent complies, the
count change makes the work observable, and the verdict is a clean OK.

What remains after that is quality: the change is real and tested, but is it
*good*? That is #6, the model audit of spec-versus-diff.

### ~~D. Ambiguity is resolved silently~~ (SOLVED)

A one-shot rewriter cannot ask a clarifying question, but it can *declare*.
The system prompt now requires that when a request admits more than one
reasonable reading, the first line of the work order is:

```
READ AS: <the reading it chose>
```

Verified against the request that motivated this: "make sure there is 100%
coverage" now opens with `READ AS: Ensure 100% test coverage...`, so the silent
choice is now a one-second check. An unambiguous request produces no line at
all, verified in the same run.

### ~~E. The browser extractor is weaker than the CLI~~ (SOLVED for Python)
Client-side scanning uses regex where the CLI uses `ast`. Both share the same
2,000-file default cap since 0.2.0, and the skip-dir/config-extension sets were
re-synced then too (the browser scanner had been missing `.env` outlines; the
CLI had been missing `Pods`/`DerivedData` skips).

**Measured before the fix.** On this repo's own Python files, 33% of
individual entries agreed. Causes: no per-function docstrings, default
values kept (`push=False` vs `push`), nested functions labelled as methods,
and the 30-entry cap filling in a different order.

**Fixed in 0.7.0 (closes #5).** Rather than keep patching regex, the browser
now sends a skeleton of each `.py` file: imports, def and class names with
argument names, first docstring lines, top-level UPPERCASE names and
`sys.path` calls, with every body replaced by `...`. The server parses it
with `_python_outline`, the same function the CLI uses.
`scripts/parity-report.py` measures it (Python 3.12.8): 1,781 of 1,785
standard-library files identical (the old regex: 155) and 40,224 of 40,315
site-packages files (old: 4,718). The rest have the same entries with a
shorter docstring summary; none differ otherwise.

**What review of the first version caught.** The first skeleton matched
every stdlib file and still had three real faults, none of which a
stdlib-only corpus could show:
1. Python 3.12 f-strings may reuse their own quote inside a replacement
   field (`f"{"#" * 40}"`). The tokenizer ended the string early, counted a
   bracket or comment that was really inside it, and merged the rest of the
   file into one statement. The skeleton still parsed, so the regex fallback
   never ran and the map silently lost everything after that line.
2. In the same state, raw-text statements (imports, `sys.path` calls) swept
   up the following lines, so function bodies and assigned values were
   uploaded. Docstrings that could not be trimmed safely were sent whole,
   and default argument values went up with every header.
3. A deeply nested `sys.path.insert(...)` argument made `ast.unparse` raise
   `RecursionError`, which escaped the upload handler and lost the whole
   scan. A negative `Content-Length` slipped past the new size limit.

Fixes: the tokenizer follows f-string replacement fields; imports and
`sys.path` calls are sent only when they are a plain statement; headers are
rebuilt from argument names; a docstring that cannot be cut safely is left
out; the unparse is guarded. Each fault has a regression test.

**A second review of the fixes found more.** Comments are allowed inside
3.12 f-string fields, and `# 1) count first` there desynchronized the
tokenizer the same way. Docstrings were cut at the first source line, while
Python's first line can end earlier (an escaped `\n`) and the map keeps only
160 characters. The whole `sys.path` call went up, not just the last
argument the map shows. And the regex outline uploaded beside each skeleton
as a fallback was still computed from the real source, so it carried default
values and, when a stray quote confused it, body code. The live browser test
caught that last one: the skeleton was clean and the upload was not. The
fallback is now the regex outline of the skeleton itself.

**A third review found the docstring cut still leaking** on a backslash
anywhere in the line, tabs (Python expands them before counting 160),
octal escapes and U+FEFF, which JS treats as whitespace and Python does
not. It also found `if x: pass; import y` adding a top-level import. Three
rounds of patching the docstring cut showed the approach was wrong: it tried
to reproduce Python's string processing in JS. Now the browser sends only a
plain-text prefix of the first line, up to the first backslash, tab or
control character and at most 160 characters. Python shows such a prefix
unchanged, so the upload can never exceed the map. The price is measured:
0.2% of files get a shorter summary.

Lesson: a parity corpus proves agreement on the code it contains, not on
what an upload may leak. Privacy needs its own adversarial cases, checked
against everything sent, not just the part that was rewritten.

Still regex on both sides (and the same on both sides): JS/TS, Markdown,
config files and other languages.

### F. Found by an audit, December 2026, not fixed

- The hosted server accepts requests from any web page: it checks neither
  `Origin` nor `Content-Type`.
- `/api/expand` forwards any model id to the provider on the server's key,
  whether or not the picker lists it.
- A scan keeps the default values in JavaScript and TypeScript `function`
  signatures, in both the command line and the browser.
- The test for "does this work order already have a verification section" is a
  word match, so an order that only mentions those words gets none added.
- The browser and command line can outline JavaScript, Ruby and other
  non-Python files differently.
- The first non-heading line of a text or Markdown file goes into the map.
- `--check` excuses nothing when `FILES:` is missing or unreadable, so an edit
  to a file the order says to leave alone can pass.
- `--scan` hangs on a named pipe in the folder.
- The hosted server does not check input types: a JSON body of `[1]`, or a
  number for `dir`, closes the connection with no reply.
- There is no CI. The tests run only by hand.
