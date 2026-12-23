"""Build a compact structural map of a project so the expander knows what the
code actually contains, not just what the files are called.

The problem this solves: given only filenames, a good model correctly refuses
tasks like "update all documentation": it cannot know what the docs currently
say. Given full file contents it could, but a real project is hundreds of
thousands of tokens and will not fit.

So we send structure instead of source. Per file: imports, class and function
signatures, the first line of each docstring; for Markdown, the heading
outline. That is roughly 50 tokens per file rather than 4,000, so a whole
project lands around 6K tokens, enough for the model to reason about what
exists and how it fits together.

The index is cached as JSON and refreshed incrementally: a file whose size and
mtime are unchanged is never re-parsed. Re-scanning a large project after
editing two files costs two parses.

Standard library only, like the rest of promptx.
"""

import ast
import hashlib
import json
import os
import pathlib
import re
import subprocess
import time

# Directories that are never worth indexing. Kept in sync with the SKIP_DIRS
# set in server.py's browser-side scanner; the two scanners should not
# disagree about what exists.
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "env", "dist", "build", ".next", "target", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".eggs", "site-packages", ".idea", ".vscode",
    "coverage", ".nyc_output", "vendor", ".terraform", ".gradle",
    "Pods", "DerivedData",
}

# Files we can say something structural about.
CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go",
            ".rs", ".rb", ".java", ".kt", ".swift", ".c", ".h", ".cpp",
            ".hpp", ".cs", ".php", ".sh", ".bash", ".zsh"}
DOC_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc"}
CONF_EXT = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env"}

# Guardrails. A single enormous file should not eat the whole budget, and the
# finished index still has to fit the expander's prompt. The defaults suit
# mid-sized projects; big repos can raise both; the 1M-context expanders
# (qwen3.8-max, qwen3.7-flash) carry maps several times this size without
# noticing.
MAX_PARSE_BYTES = 400_000      # skip parsing anything larger
MAX_ENTRIES_PER_FILE = 30      # signatures/headings kept per file


def _int_env(name, default):
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


MAX_FILES = _int_env("PROMPTX_MAX_FILES", 2000)                # files recorded in the index
MAX_RENDER_CHARS = _int_env("PROMPTX_MAX_RENDER_CHARS", 240_000)  # ~60K tokens once rendered


# --------------------------------------------------------------------------
# per-language extraction
# --------------------------------------------------------------------------

def _first_line(text):
    """First non-empty line of a docstring, trimmed."""
    if not text:
        return ""
    for line in text.strip().splitlines():
        line = line.strip()
        if line:
            return line[:160]
    return ""


def _python_outline(src):
    """Parse with ast so the signatures are real, not regex guesses."""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError):
        return None

    imports, defs = [], []
    doc = _first_line(ast.get_docstring(tree))

    for node in tree.body:
        if isinstance(node, ast.Import):
            imports.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(node.module or ".")

    def sig(fn):
        args = [a.arg for a in fn.args.args]
        if fn.args.vararg:
            args.append("*" + fn.args.vararg.arg)
        if fn.args.kwarg:
            args.append("**" + fn.args.kwarg.arg)
        return f"{fn.name}({', '.join(args)})"

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            d = _first_line(ast.get_docstring(node))
            defs.append(f"def {sig(node)}" + (f"  # {d}" if d else ""))
        elif isinstance(node, ast.ClassDef):
            d = _first_line(ast.get_docstring(node))
            defs.append(f"class {node.name}" + (f"  # {d}" if d else ""))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defs.append(f"    .{sig(sub)}")
        elif isinstance(node, ast.Assign):
            # module-level constants are often the real configuration surface
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    defs.append(f"{t.id} = ...")
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            # sys.path manipulation changes what every import in the file
            # RESOLVES TO. Without it, a test importing `swarm.foo` while the
            # file lives at src/swarm/foo.py looks like a missing module, and
            # the expander will confidently tell the agent to create a file
            # that already exists. Seen in the wild; worth the four lines.
            fn = node.value.func
            if (isinstance(fn, ast.Attribute)
                    and fn.attr in ("insert", "append")
                    and isinstance(fn.value, ast.Attribute)
                    and fn.value.attr == "path"):
                arg = node.value.args[-1] if node.value.args else None
                try:
                    shown = ast.unparse(arg)[:90] if arg is not None else "?"
                except (RecursionError, ValueError):   # absurd nesting or a huge literal
                    shown = "?"
                defs.append(f"sys.path.{fn.attr}({shown})  "
                            f"# imports below resolve relative to this")

    return {"imports": sorted(set(imports))[:20],
            "defs": defs[:MAX_ENTRIES_PER_FILE],
            "doc": doc}


_JS_PATTERNS = [
    re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+\s*\([^)]{0,120}\))", re.M),
    re.compile(r"^\s*(?:export\s+)?class\s+(\w+)", re.M),
    re.compile(r"^\s*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?\([^)]{0,120}\)\s*=>", re.M),
]
_JS_IMPORT = re.compile(r"""^\s*(?:import[^'"]*|.*require\()['"]([^'"]+)['"]""", re.M)


def _js_outline(src):
    defs = []
    for pat in _JS_PATTERNS:
        for m in pat.finditer(src):
            defs.append(m.group(1).strip())
    return {"imports": sorted(set(_JS_IMPORT.findall(src)))[:20],
            "defs": defs[:MAX_ENTRIES_PER_FILE],
            "doc": ""}


_GENERIC_DEF = re.compile(
    r"^\s*(?:pub\s+|public\s+|private\s+|static\s+|export\s+)*"
    r"(?:func|fn|def|class|struct|interface|type|impl)\s+(\w[\w<>, ]{0,80})", re.M)


def _generic_outline(src):
    return {"imports": [],
            "defs": [m.group(1).strip() for m in _GENERIC_DEF.finditer(src)][:MAX_ENTRIES_PER_FILE],
            "doc": ""}


_HEADING = re.compile(r"^(#{1,4})\s+(.+)$", re.M)


def _markdown_outline(src):
    """Heading outline: the table of contents the model needs to know what a
    doc already covers."""
    heads = [f"{'  ' * (len(m.group(1)) - 1)}{m.group(1)} {m.group(2).strip()}"
             for m in _HEADING.finditer(src)]
    body = _HEADING.sub("", src).strip()
    return {"imports": [], "defs": heads[:MAX_ENTRIES_PER_FILE],
            "doc": _first_line(body), "words": len(body.split())}


def _conf_outline(path, src):
    """Top-level keys only. Never values; they hold secrets."""
    ext = path.suffix.lower()
    keys = []
    try:
        if ext == ".json":
            data = json.loads(src)
            if isinstance(data, dict):
                keys = list(data.keys())
        else:
            keys = re.findall(r"^([A-Za-z_][\w.-]*)\s*[:=]", src, re.M)
    except (json.JSONDecodeError, ValueError):
        pass
    return {"imports": [], "defs": sorted(set(keys))[:MAX_ENTRIES_PER_FILE], "doc": ""}


def outline_file(path):
    """Structural summary of one file, or None if there is nothing to say."""
    ext = path.suffix.lower()
    try:
        if path.stat().st_size > MAX_PARSE_BYTES:
            return {"imports": [], "defs": [], "doc": "(file too large to parse)"}
        src = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, UnicodeError):
        return None

    if ext == ".py":
        return _python_outline(src) or _generic_outline(src)
    if ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
        return _js_outline(src)
    if ext in DOC_EXT:
        return _markdown_outline(src)
    if ext in CONF_EXT:
        return _conf_outline(path, src)
    if ext in CODE_EXT:
        return _generic_outline(src)
    return None


# --------------------------------------------------------------------------
# scanning and caching
# --------------------------------------------------------------------------

def cache_path(root, cache_dir):
    """One cache file per indexed folder, named by a hash of its path."""
    h = hashlib.sha1(str(pathlib.Path(root).resolve()).encode()).hexdigest()[:16]
    return pathlib.Path(cache_dir) / f"{h}.json"


def load_index(root, cache_dir):
    p = cache_path(root, cache_dir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def current_index(root, cache_dir):
    """The stored index, brought up to date if this machine can see the folder.

    None if there is none, or the folder is gone. A map pushed from another
    machine is returned as it is: its files are not here to be read.
    """
    idx = load_index(root, cache_dir)
    if not idx or idx.get("remote"):
        return idx
    # a map scanned with a higher PROMPTX_MAX_FILES must not shrink on refresh
    limit = max(MAX_FILES, idx.get("max_files") or len(idx.get("files") or {}))
    try:
        return scan(root, cache_dir, max_files=limit)   # unchanged files are not re-read
    except ValueError:                   # not a directory any more
        return None


def scan(root, cache_dir, force=False, max_files=None):
    """Walk the folder and build (or refresh) its index.

    Incremental by default: a file whose size and mtime match the cached entry
    is reused as-is. Only changed files are re-parsed, so refreshing a large
    project after a couple of edits is nearly free. force=True re-parses
    everything.
    """
    root = pathlib.Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    max_files = max_files or MAX_FILES

    old = {} if force else ((load_index(root, cache_dir) or {}).get("files") or {})
    files, reused, parsed = {}, 0, 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in sorted(dirnames)
                       if d not in SKIP_DIRS and not d.startswith(".")]
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            full = pathlib.Path(dirpath) / name
            try:
                st = full.stat()
            except OSError:
                continue
            rel = str(full.relative_to(root))

            prev = old.get(rel)
            if prev and prev.get("size") == st.st_size and prev.get("mtime") == int(st.st_mtime):
                files[rel] = prev
                reused += 1
            else:
                entry = {"size": st.st_size, "mtime": int(st.st_mtime)}
                o = outline_file(full)
                if o:
                    entry.update(o)
                    parsed += 1
                files[rel] = entry

            if len(files) >= max_files:
                break
        if len(files) >= max_files:
            break

    index = {
        "root": str(root),
        "scanned_at": int(time.time()),
        "file_count": len(files),
        "parsed": parsed,
        "reused": reused,
        "truncated": len(files) >= max_files,
        "max_files": max_files,
        # .git is in SKIP_DIRS so it never appears in files; record it here,
        # because the verification block needs to know whether `git diff` works.
        "vcs": "git" if (root / ".git").exists() else None,
        "files": files,
    }

    try:
        p = cache_path(root, cache_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(index), encoding="utf-8")
    except OSError:
        pass  # an unwritable cache is not worth failing the request over
    return index


def list_indexed(cache_dir):
    """Every folder that has been scanned; powers the picker."""
    out = []
    d = pathlib.Path(cache_dir)
    if not d.is_dir():
        return out
    for f in d.glob("*.json"):
        # only indexes, as named by cache_path: snapshots and presets live here too
        if not re.fullmatch(r"[0-9a-f]{16}", f.stem):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            out.append({"root": data.get("root", "?"),
                        "file_count": data.get("file_count", 0),
                        "scanned_at": data.get("scanned_at", 0),
                        # pushed from another machine; this host cannot rescan it
                        "remote": bool(data.get("remote"))})
        except (json.JSONDecodeError, OSError):
            continue
    return sorted(out, key=lambda r: -r["scanned_at"])


# --------------------------------------------------------------------------
# snapshot and check: observing reality instead of trusting a report
# --------------------------------------------------------------------------
#
# Every earlier attempt at this tried to make the agent honest: demand raw
# output, forbid summarizing, insist on the whole suite. That is unwinnable:
# a claim cannot be verified by asking the claimant more firmly.
#
# So don't. promptx runs on the same machine as the files. Record the state
# before, look again after, and run the tests here. The agent's report stops
# being evidence and becomes a claim to check against what actually happened.

SNAP_MAX_HASH_BYTES = 2_000_000   # above this, fall back to size+mtime


def snap_path(root, cache_dir):
    h = hashlib.sha1(str(pathlib.Path(root).resolve()).encode()).hexdigest()[:16]
    return pathlib.Path(cache_dir) / f"{h}-snap.json"


def _file_sha(path):
    """Content hash. mtime alone is too weak: `touch` fakes a change, and an
    agent that rewrites a file byte-identically has not changed anything."""
    try:
        if path.stat().st_size > SNAP_MAX_HASH_BYTES:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()[:32]
    except OSError:
        return None


def _walk_state(root, also=()):
    """{relpath: {size, mtime, sha}} for everything worth watching.

    also: files the work order named. They are watched even where the walk does
    not go (a dot-folder, build/), or they could only ever read as UNTOUCHED."""
    root = pathlib.Path(root).resolve()
    state = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            full = pathlib.Path(dirpath) / name
            try:
                st = full.stat()
            except OSError:
                continue
            state[str(full.relative_to(root))] = _file_state(full, st)
    for rel in also:
        full = root / rel
        if rel in state or ".." in rel.split("/") or not full.is_file():
            continue
        if full.parent.resolve().is_relative_to(root):      # not through a symlinked folder
            state[rel] = _file_state(full, full.stat())
    return state


def _file_state(full, st):
    return {"size": st.st_size, "mtime": int(st.st_mtime), "sha": _file_sha(full)}


def run_tests(root, cmd, timeout=900):
    """Run the project's own test command HERE, and keep what it printed.

    This is the whole point: the result comes from execution, not from a
    paragraph an agent wrote about execution.
    """
    if not cmd:
        return None
    try:
        p = subprocess.run(cmd, shell=True, cwd=str(root), timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, errors="replace")
        out = p.stdout or ""
        rc = p.returncode
    except subprocess.TimeoutExpired:
        return {"cmd": cmd, "summary": f"TIMED OUT after {timeout}s",
                "returncode": None, "output": ""}
    except OSError as exc:
        return {"cmd": cmd, "summary": f"could not run: {exc}",
                "returncode": None, "output": ""}

    lines = [l for l in out.splitlines() if l.strip()]
    return {"cmd": cmd, "returncode": rc,
            "summary": lines[-1][:200] if lines else "(no output)",
            "output": out[-4000:]}


# Test and inspection commands: they change nothing, so the command is not a
# file the order requires. Anything else in backticks is judged as it always was.
_CHECK_COMMAND = re.compile(
    r"(?:\w+=\S* +)*"                                        # PYTHONPATH=.
    r"(?:(?:poetry|pipenv|uv) run +)?"
    r"(?:(?:\S*/)?(?:python[\d.]* +-m +)?(?:pytest|unittest|mypy)"
    r"|(?:npm|pnpm|yarn|bun) +(?:run +)?test(?::[\w-]+)?"
    r"|(?:cargo|go|make) +test|git +(?:diff|status|log|show)|ruff +check"
    r"|grep|rg|ls|cat)"
    r"(?: +.*)?")
# redirects, pipes, chains, and flags that write a file
_CAN_WRITE = re.compile(r"[<>|;&`$]|(?:^| )(?:-o\b|--(?:out|output|fix|write|junit|"
                        r"cov-report|snapshot-update|update|add-noqa)|-update\b)")
_FILE_ARG = re.compile(r"[\w./\[\]-]+/[\w.\[\]-]+\.[A-Za-z]\w{0,4}")
_LINT_TITLE = "## PLAN LINT: provable inconsistencies, check before executing"


def _repo_path(tok, exists):
    """A backticked token as a repo path: no `./`, `::test_name` or `:12`.

    `:12` is a line number only when the file is there (`127.0.0.1:8000` is not
    one). Only whole `./`, `../` and `/` prefixes go, so `.github/x` keeps its dot.
    """
    tok = tok.strip().strip(",;:").rstrip(".")
    tok = re.sub(r"::[\w\[\].:-]+$", "", tok)
    unnumbered = re.sub(r":\d+(?:[-:]\d+)?$", "", tok)
    if unnumbered != tok and exists(re.sub(r"^(?:\.*/)+", "", unnumbered)):
        tok = unnumbered
    return re.sub(r"^(?:\.*/)+", "", tok)


def spec_paths(text, known=(), root=None):
    """Repo-relative paths a work order actually names.

    Backticked tokens are the reliable signal; the system prompt requires full
    relative paths, and models comply. Anything already in the index counts too,
    which catches paths mentioned in prose.

    A name that no change could ever match would fail finished work for ever, so
    checks and folders are not counted.
    """
    if not text:
        return []
    # our own appended block repeats names from the text above it
    text = text.split(_LINT_TITLE)[0]
    if root is not None:
        root = pathlib.Path(root)
        text = text.replace(f"{root}/", "")       # absolute, but inside the project
    known = set(known)

    def exists(path):
        return path in known or bool(root and (root / path).is_file())

    found = set()
    for m in re.finditer(r"`([^`\n]{2,120})`", text):
        raw = m.group(1).strip().removeprefix("$ ")
        if (" " in raw and raw not in known and _CHECK_COMMAND.fullmatch(raw)
                and not _CAN_WRITE.search(raw)):
            # a file the check runs is required only if it is not there yet
            if not re.match(r"(?:git|grep|rg) ", raw):
                for arg in raw.split()[1:]:
                    path = _repo_path(arg, exists)
                    if (not arg.startswith(("-", "/", "~")) and _FILE_ARG.fullmatch(path)
                            and not exists(path)):
                        found.add(path)
            continue
        tok = _repo_path(raw, exists)
        slash = "/" in raw       # asked before `./` is stripped: `./Makefile` is a path
        if not tok or tok.endswith("/") or (" " in tok and not slash):
            continue
        if root is not None and (root / tok).is_dir():
            continue
        # a leading dot is not an extension: a bare `.env` stays uncounted
        if slash or re.search(r"\.\w{1,5}$", tok.lstrip(".")):
            found.add(tok)
    # a known file named only inside a longer listed path (`api.py` in
    # `tests/test_api.py`) is not a second requirement; the longer path is one
    longer = known | {p for p in found if len(p.split()) == 1}
    for k in known:
        if k not in text:
            continue
        rest = text
        for other in longer:
            if len(other) > len(k) and k in other:
                rest = rest.replace(other, "\0")
        if k in rest:
            found.add(k)
    return sorted(found)


# The FILES: list a work order ends its steps with. A half-read list would excuse
# work the order asked for, so anything unexpected discards the whole list and
# every mentioned path counts again.
_FILES_HEAD = re.compile(
    r"(?:#{1,6} *)?(?:\*\*)? *FILES *(?:\*\*)? *(?::(?: *\*\*)?(?P<rest>.*))?")
# What may follow the last entry: the next section, by name. Any other heading or
# label could be a second half of the list.
_FILES_END = re.compile(
    r"(?:#{1,6} *)?(?:\*\*)?(?:VERIFICATION|Verification|Do NOT|DO NOT|STOP RULES)"
    r"(?:\*\*)?(?: *[:(].*)?"
    # a whole prohibition; "Do NOT forget ..." asks for more work
    r"|(?:\*\*)?Do NOT(?:\*\*)? "
    r"(?:touch|edit|modify|change|delete|create|add|rename|remove|rewrite)\b.*\."
    r"|<(?:verification|constraints)>|</(?:steps|files|constraints)>")
_RULER = re.compile(r"-{3,}|\*{3,}")
_BULLET = re.compile(r"( *)([-*+]|\d{1,2}[.)]) +(.+?) *")
# the only notes read: any free text could name a second file
_VERB = (r"(?:new(?: file)?|created?|modify|modified|edit(?:ed)?|updated?|changed?"
         r"|deleted?|removed?)")
_ENTRY = re.compile(
    r"(?:\*\*)?(?:`(?P<tick>[^`]+)`|(?P<bare>[\w.@/\[\]-]+)"
    r"(?:::[\w\[\].:-]+|:\d+(?:[-:]\d+)?)?)(?:\*\*)?"
    rf"(?i: *\({_VERB}\)| *: *{_VERB}\.?| +- +{_VERB}\.?)?")
_NONE = re.compile(r"(?i)none\.?(?: *\((?:read-only(?: audit)?|report only|audit only"
                   r"|no (?:file )?changes?)\))?\.?")
_MAX_LIST_LINE = 1000       # longer is not a path list, and is slow to match
# a list written with numbers is not a list of steps
_FILES_BLOCK = re.compile(
    r"(?m)^[#* ]*FILES[*: ]*\n(?:[ \t]*\n)*"
    r"(?:[ \t]*(?:[-*+]|\d{1,2}[.)]) +[`*]*[\w.@/\[\]-]+[`*]*[ \t]*(?:\n|$))+")


_VERIFY_HEAD = re.compile(
    r"(?:#{1,6} *)?(?:\*\*)?(?:VERIFICATION|Verification)(?:\*\*)?:?(?:\*\*)?")


def _paths_follow(lines, known, root):
    """Is the next line a bare path bullet? Then the list did not end there."""
    for line in lines:
        s = line.strip()
        if s and not _RULER.fullmatch(s):
            b = len(line) <= _MAX_LIST_LINE and _BULLET.fullmatch(line)
            path = _listed_path(b.group(3), known, root) if b else None
            return bool(path) and " " not in path
    return False


def _listed_path(item, known, root):
    """The one path a list entry states, or None if it is not plainly one."""
    m = _ENTRY.fullmatch(item)
    if not m:
        return None
    tok = (m.group("tick") or m.group("bare")).strip()
    tok = re.sub(r"::[\w\[\].:-]+$|:\d+(?:[-:]\d+)?$", "", tok).rstrip(".")
    if root is not None:
        tok = tok.removeprefix(f"{root}/")
    tok = re.sub(r"^(?:\./)+", "", tok)
    if (not tok or len(tok.encode()) > 200                   # longer names raise OSError
            or tok.startswith(("/", "~", "[")) or tok.endswith("/") or ".." in tok.split("/")
            or (tok.startswith("_") and tok.endswith("_"))   # _emphasis_
            or tok.lower() == "n/a" or any(c in tok for c in ";,\"'!|+*?<>{}\\")):
        return None
    try:
        if root is not None and (root / tok).is_dir():
            return None
        there = tok in known or bool(root and (root / tok).is_file())
    except OSError:                                          # unreadable folder
        return None
    if " " in tok and "/" not in tok and not there:
        return None
    if (m.group("bare") and "/" not in tok and "." not in tok and not there
            and not re.fullmatch(r"[A-Z]\w*file|LICENSE|NOTICE", tok)):
        return None
    return tok


def files_list(text, known=(), root=None):
    """The files a work order says must change: [] for "none", or None when it
    has no list that can be read in full."""
    if not text or "was CUT OFF at the token limit" in text:
        return None
    lines = text.split(_LINT_TITLE)[0].splitlines()
    # a stage is pasted on its own; one stage's list would excuse the others
    if any(re.match(r"(?i)\W{0,8}stage +\d", line) for line in lines):
        return None
    heads = [(i, m) for i, line in enumerate(lines)
             if len(line) <= _MAX_LIST_LINE and (m := _FILES_HEAD.fullmatch(line.strip()))]
    if len(heads) != 1:
        return None
    start, head = heads[0]
    root = pathlib.Path(root) if root is not None else None
    known = set(known)

    rest = (head.group("rest") or "").strip()
    items, shape = [], None
    if rest:
        if not (_NONE.fullmatch(rest) or re.fullmatch(r"`[^`]+`(?: *, *`[^`]+`)*\.?", rest)):
            return None
        items = ["none"] if _NONE.fullmatch(rest) else re.findall(r"`[^`]+`", rest)
    for at, line in enumerate(lines[start + 1:], start + 1):
        if len(line) > _MAX_LIST_LINE:
            return None
        if not line.strip() or _RULER.fullmatch(line.strip()):
            continue
        if _FILES_END.fullmatch(line.strip()):
            if (not _VERIFY_HEAD.fullmatch(line.strip())
                    and _paths_follow(lines[at + 1:], known, root)):
                return None
            break
        b = _BULLET.fullmatch(line)
        if not b or rest:
            return None
        this = (b.group(1), "1" if b.group(2)[0].isdigit() else b.group(2))
        if shape not in (None, this):       # nested, or a different list
            return None
        shape = this
        items.append(b.group(3))
    if len(items) == 1 and _NONE.fullmatch(items[0]):
        return []
    paths = [_listed_path(i, known, root) for i in items]
    if not paths or None in paths or any(_NONE.fullmatch(p) for p in paths):
        return None
    return sorted(set(paths))


# "Under Do NOT", for excusing a file the FILES list left off. An allowlist: only
# one plain ban is excused, and anything else stays required.
_DONT_HEAD = re.compile(
    r"(?:#{1,6} *)?(?:\d{1,2}\. *)?(?:\*\*)? *(?:Do NOT|DO NOT|Do not|Don't)"
    r"(?: +(?:touch|edit|modify|change|delete|section))?[ *:]*")
_DONT = re.compile(r"(?i)(?:\*\*)?(?:do not|don't)\b[*:]* +")
_BAN = re.compile(
    r"(?i)\x01$|(?:touch|edit|modify|change|delete|create|add|rename|remove|rewrite"
    r"|refactor|move|run|update|overwrite|replace|patch|introduce)\b")
_EXCEPTION = re.compile(
    r"(?i)\b(?:except|unless|without|until|before|besides|other than|instead)\b"
    r"|(?<![-\w])only\b")
# a second clause could be the request
_SECOND_CLAUSE = re.compile(
    "(?i)[,;:(\u2013\u2014]| - "
    r"|\b(?:and|then|but|anything|anywhere|else|apart|aside|outside|beyond|rather|if"
    r"|when|while)\b")
_SPAN = re.compile(r"\x00(\d+)\x00")            # a backticked span, set aside
_SENTENCE = re.compile(r"(?<=[.;!?])\s+")


def _plain_ban(clause):
    """Is this the body of one prohibition with nothing else in it?"""
    plain = _SPAN.sub("\x01", clause).strip(" .;!?*")
    if _EXCEPTION.search(plain):
        return False
    plain = re.sub(r" *\([^()\x01]*\)$", "", plain)                     # "(generated)"
    plain = re.sub(r"\x01(?:(?: *,)?(?: +(?:or|and|nor))? *\x01)+", "\x01", plain)  # a, or b
    return bool(_BAN.match(plain)) and not _SECOND_CLAUSE.search(plain)


def outside_do_not(text):
    """The work order without its prohibitions."""
    out = []
    section = None      # "" just under a Do NOT heading, then its bullet shape
    for line in text.splitlines():
        if len(line) > _MAX_LIST_LINE:          # kept, so whatever it names counts
            section = None
            out.append(line)
            continue
        s = line.strip()
        if _DONT_HEAD.fullmatch(s):
            section = ""
            continue
        b = _BULLET.fullmatch(line)
        item = False    # is this line an entry of a Do NOT section?
        if section is not None and s:
            shape = b and (b[1], "1" if b[2][0].isdigit() else b[2])
            if shape and section in ("", shape):
                section, item = shape, True
            else:       # the section is over, unless it is one line of prose
                item = section == "" and not s.startswith("#")
                section = None
        spans = []

        def aside(m):
            spans.append(m[0])
            return f"\x00{len(spans) - 1}\x00"

        kept = []       # split only outside backticks, or a span would be cut in two
        for i, sentence in enumerate(_SENTENCE.split(re.sub(r"`[^`]*`", aside, b[3] if b else s))):
            m = _DONT.match(sentence)
            banned = sentence[m.end():] if m else sentence if item and i == 0 else None
            if banned is None or not _plain_ban(banned):
                kept.append(sentence)
        out.append(_SPAN.sub(lambda m: spans[int(m[1])], " ".join(kept)))
    return "\n".join(out)


def snapshot(root, cache_dir, spec=None, with_tests=True, index=None):
    """Record the baseline: file state, the spec, and the current test result."""
    root = pathlib.Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    idx = index or load_index(root, cache_dir) or {}
    cmd = test_command(idx) if idx else None

    known = (idx.get("files") or {}).keys()
    mentioned = spec_paths(spec, known, root=root)
    listed = files_list(spec, known, root=root)
    # what must change. The list alone never excuses a file: it must also be
    # named nowhere but under "Do NOT", so a short list cannot drop asked work
    off_list = []
    if listed is None:
        named = mentioned
    else:
        asked = spec_paths(outside_do_not(spec), known, root=root)
        off_list = sorted(set(asked) - set(listed))
        named = sorted(set(listed) | set(asked))
    others = sorted(set(mentioned) - set(named))
    watched = sorted(set(named) | set(others))            # a forbidden edit must show
    files = _walk_state(root, also=watched)
    tests = run_tests(root, cmd) if (with_tests and cmd) else None
    if tests:
        # a named file the test run itself wrote (a build) is not the agent's
        # work. Only named files: any other edit made meanwhile must still show.
        after = _walk_state(root, also=watched)
        files.update({p: after[p] for p in watched if p in after})
    snap = {
        "root": str(root),
        "taken_at": int(time.time()),
        "vcs": idx.get("vcs"),
        "files": files,
        "spec": spec,
        "spec_files": named,
        "listed": listed is not None,
        "mentioned": others,
        "off_list": off_list,
        "tests": tests,
    }
    try:
        p = snap_path(root, cache_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(snap), encoding="utf-8")
    except OSError:
        pass
    return snap


def load_snapshot(root, cache_dir):
    p = snap_path(root, cache_dir)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _changed(before, after):
    """(modified, added, deleted) by content where hashes exist, else metadata."""
    modified, added = [], []
    for rel, now in after.items():
        was = before.get(rel)
        if was is None:
            added.append(rel)
        elif was.get("sha") and now.get("sha"):
            if was["sha"] != now["sha"]:
                modified.append(rel)
        elif was["size"] != now["size"] or was["mtime"] != now["mtime"]:
            modified.append(rel)
    deleted = [r for r in before if r not in after]
    return sorted(modified), sorted(added), sorted(deleted)


def compare(root, cache_dir, with_tests=True):
    """What actually happened, versus what the work order asked for."""
    root = pathlib.Path(root).resolve()
    before = load_snapshot(root, cache_dir)
    if not before:
        return {"error": "no snapshot for this folder; run --snap first"}
    if not root.is_dir():
        return {"error": f"the folder no longer exists: {root}"}

    idx = load_index(root, cache_dir) or {}
    after_files = _walk_state(root, also=(before.get("spec_files") or [])
                              + (before.get("mentioned") or []))
    modified, added, deleted = _changed(before["files"], after_files)
    touched = set(modified) | set(added) | set(deleted)

    named = set(before.get("spec_files") or [])
    # A named path that does not exist yet is still legitimately "named".
    done = sorted(p for p in named if p in touched)
    untouched = sorted(p for p in named if p not in touched)
    unspecified = sorted(p for p in touched if p not in named)

    cmd = test_command(idx) if idx else None
    tests_after = run_tests(root, cmd) if (with_tests and cmd) else None

    return {
        "root": str(root),
        "taken_at": before["taken_at"],
        "elapsed_s": int(time.time()) - before["taken_at"],
        "had_spec": bool(before.get("spec")),
        "modified": modified, "added": added, "deleted": deleted,
        "listed": bool(before.get("listed")),
        "not_required": [p for p in before.get("mentioned") or [] if p not in touched],
        "off_list": before.get("off_list") or [],
        "spec_named": sorted(named),
        "spec_done": done,
        "spec_untouched": untouched,
        "unspecified": unspecified,
        "tests_before": before.get("tests"),
        "tests_after": tests_after,
    }


def _sans_timing(summary):
    """Test summaries embed wall-clock ("21 passed in 4.91s") which varies
    every run, so raw string equality NEVER matches on a suite with nonzero
    runtime, discovered because the first unit test hand-crafted identical
    strings and thereby tested the branch, not the reality."""
    return re.sub(r"\s+in\s+[\d.]+\s*s\b", "", summary or "")


def problems(rep):
    """Why --check must not pass. The report verdict and the exit code both
    come from this one list, so they cannot disagree."""
    found = []
    if rep["spec_untouched"]:
        found.append(f"{len(rep['spec_untouched'])} specified path(s) never changed")
    if rep["unspecified"]:
        found.append(f"{len(rep['unspecified'])} unspecified change(s)")
    ta = rep.get("tests_after")
    if ta and ta.get("returncode") is None:
        # timed out or could not start: nothing was proven, so it cannot pass
        found.append("the test run did not finish")
    elif ta and ta.get("returncode") != 0:
        found.append("tests are failing")
    changed = rep["modified"] or rep["added"] or rep["deleted"]
    if rep["had_spec"] and not rep.get("listed") and not rep["spec_named"] and not changed:
        # no paths parsed, so "untouched" cannot catch an agent that did nothing
        found.append("nothing changed in any watched file since the work order "
                     "was recorded (dot-files and skipped folders are not watched)")
    return found


def format_report(rep):
    """Human-readable, and honest about what it cannot know."""
    if rep.get("error"):
        return f"promptx: {rep['error']}"

    L = []
    total = len(rep["modified"]) + len(rep["added"]) + len(rep["deleted"])
    L.append(f"Comparing against snapshot from {rep['elapsed_s']}s ago")
    L.append("")

    if rep["had_spec"]:
        source = ('the FILES list, plus files named outside "Do NOT"' if rep.get("listed")
                  else "no readable FILES list, so every file mentioned counts")
        L.append(f"SPEC NAMED {len(rep['spec_named'])} PATH(S)  ({source})")
        for p in rep["spec_done"]:
            L.append(f"  [changed]   {p}")
        for p in rep["spec_untouched"]:
            why = ('not in the FILES list, but named outside "Do NOT"'
                   if p in (rep.get("off_list") or ()) else "named in the spec, never changed")
            L.append(f"  [UNTOUCHED] {p}   <- {why}")
        if not rep["spec_named"]:
            L.append("  (the FILES list says none)" if rep.get("listed")
                     else "  (no paths parsed out of the work order)")
        L.append("")
        if rep.get("not_required"):
            L.append(f"NOT REQUIRED ({len(rep['not_required'])}) "
                     f"- named only under \"Do NOT\" and not in the FILES list")
            for p in rep["not_required"]:
                L.append(f"  ? {p}")
            L.append("")
    else:
        L.append("No spec was recorded with this snapshot "
                 "(use --snap together with a request).")
        L.append("")

    L.append(f"ACTUAL CHANGES ({total})")
    for p in rep["added"]:
        L.append(f"  [added]     {p}")
    for p in rep["modified"]:
        L.append(f"  [modified]  {p}")
    for p in rep["deleted"]:
        L.append(f"  [deleted]   {p}")
    if not total:
        L.append("  nothing changed on disk")
    L.append("")

    if rep["had_spec"] and rep["unspecified"]:
        L.append(f"UNSPECIFIED ({len(rep['unspecified'])}) "
                 f"- changed but never named in the spec")
        for p in rep["unspecified"]:
            L.append(f"  ! {p}")
        L.append("")

    tb, ta = rep.get("tests_before"), rep.get("tests_after")
    indiscriminate = False
    if ta:
        L.append("TESTS  (run here, not reported by the agent)")
        L.append(f"  command: {ta['cmd']}")
        if tb:
            L.append(f"  before:  {tb['summary']}")
        L.append(f"  after:   {ta['summary']}")
        if tb and tb.get("returncode") is not None and ta.get("returncode") is not None:
            if tb["returncode"] != 0 and ta["returncode"] == 0:
                L.append("  -> was failing, now passing")
            elif tb["returncode"] == 0 and ta["returncode"] != 0:
                L.append("  -> WAS PASSING, NOW FAILING")
            elif (tb["returncode"] == 0 and ta["returncode"] == 0
                  and _sans_timing(tb["summary"]) == _sans_timing(ta["summary"])):
                # Green before, green after, same counts: this suite cannot
                # tell work from no-work. The diff says the files changed;
                # nothing observable says the change DOES anything. An agent
                # that appended a comment to every named file passes both
                # checks. Only a discriminating test closes this.
                indiscriminate = True
                L.append("  -> INDISCRIMINATE: green before and after with "
                         "identical counts. The suite cannot tell whether the "
                         "work was done, only that nothing broke. For build "
                         "tasks, demand a test that fails before and passes "
                         "after.")
        L.append("")
    else:
        L.append("TESTS  not run (no test command was detected, or --no-tests)")
        L.append("")

    failed = problems(rep)
    if failed:
        L.append("FAIL: " + "; ".join(failed))
    elif rep.get("listed") and not rep["spec_named"] and not total:
        L.append("OK (unproven): the work order lists no files to change, and none "
                 "changed. Nothing here shows the task was done.")
    elif not ta:
        L.append("OK (unproven): tests were not run, so only the file changes "
                 "were checked.")
    elif indiscriminate:
        # Not a FAIL: docs-only tasks legitimately leave the suite untouched.
        # But OK would overclaim, so say exactly what was and wasn't proven.
        L.append("OK (unproven): files changed and nothing broke, but no test "
                 "discriminates this work from a no-op.")
    else:
        L.append("OK")
    return "\n".join(L)

# Marker for "this build produces a runnable test command", detected from the
# index rather than guessed. Order matters: first match wins per language.
_TEST_RUNNERS = [
    ("package.json",   "npm test"),
    ("Cargo.toml",     "cargo test"),
    ("go.mod",         "go test ./..."),
    ("Gemfile",        "bundle exec rspec"),
    ("pom.xml",        "mvn -q test"),
    ("build.gradle",   "./gradlew test"),
]


def test_command(index):
    """The command that proves this project still works, or None.

    Derived from files that are actually present. Guessing here is worse than
    saying nothing: a verification step that cannot run teaches the agent to
    skip verification.
    """
    files = index.get("files") or {}
    names = set(files)

    # Python: only claim pytest if there is something for it to collect.
    has_py_tests = any(
        n.startswith(("tests/", "test/")) or pathlib.Path(n).name.startswith("test_")
        for n in names if n.endswith(".py"))
    if has_py_tests:
        return "python3 -m pytest -q"

    for marker, cmd in _TEST_RUNNERS:
        if marker in names:
            return cmd
    return None


def verification_block(index):
    """A verification section the agent cannot satisfy by describing it.

    Built in code, not by a model. Whether a verification gate exists at all is
    not a judgement call; it is the one part of the work order that must be
    present every time, so it must not depend on sampling.
    """
    lines = ["## VERIFICATION: paste raw output, do not summarize", ""]
    cmds = []

    cmd = test_command(index)
    if cmd:
        cmds.append(cmd)
    if (index or {}).get("vcs") == "git":
        cmds.append("git diff --stat")
        cmds.append("git status --porcelain")

    if cmds:
        lines.append("```bash")
        lines.extend(cmds)
        lines.append("```")
        lines.append("")
    lines.append(
        "Paste the output of every command above VERBATIM: the exact final "
        "summary line included. Do not count, total, round, or characterize "
        "the results, and do not report a subset as if it were the whole run. "
        "If anything fails, say so plainly and stop rather than continuing.")
    if not cmds:
        lines.append("")
        lines.append(
            "No test runner was detected in this project, so state exactly "
            "which files you changed and how you confirmed each one.")
    return "\n".join(lines)


def has_verification(text):
    """Did the model already produce a gate that demands evidence?

    Requires both a verification heading and an explicit verbatim demand; a
    heading alone is what produced 'all 6 tests pass' from a 2-test run.
    """
    low = (text or "").lower()
    return ("verif" in low
            and ("verbatim" in low or "exactly as printed" in low
                 or "do not summarize" in low))


# --------------------------------------------------------------------------
# plan lint: mechanical coherence checks on the generated work order
# --------------------------------------------------------------------------
#
# Most of "is this plan sound?" turns out to be derivable, not judgement:
# whether a file exists is an index lookup, and whether step 4 uses something
# step 7 creates is arithmetic on step numbers. A model audit can catch the
# rest, but these four never need one, and unlike a model, they cannot be
# talked out of it by a plausible-sounding step.

_CREATE_RE = re.compile(
    r"(?:\b(?:create|generate)\b[^`\n]{0,80}|\b(?:add|write|make)\b[^`\n]{0,40}\bnew\s+(?:file|module|script)\b[^`\n]{0,40}|\b(?:file|module|script)\s+(?:called|named)\s*)"
    r"`([^`\n]{2,120})`", re.I)
_STEP_RE = re.compile(r"^\s{0,3}(?:step\s+)?(\d{1,2})[.):]\s", re.I | re.M)


def _spec_steps(text):
    """[(step_number, step_text)]: resilient to formatting variation."""
    marks = list(_STEP_RE.finditer(text or ""))
    steps = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        steps.append((int(m.group(1)), text[m.start():end]))
    return steps


def lint_plan(text, index):
    """Findings about the work order that are provably wrong against the index.

    Returns a list of one-line strings; empty means nothing provable is wrong
    (which is NOT the same as the plan being good).
    """
    if not text or not index or not index.get("files"):
        return []
    known = set(index["files"])
    findings = []

    steps = _spec_steps(_FILES_BLOCK.sub("", text))
    created = {}          # path -> step number that creates it
    for num, body in steps:
        for m in _CREATE_RE.finditer(body):
            path = m.group(1).strip().lstrip("./")
            created.setdefault(path, num)
            # check 1: told to create a file that already exists.
            # This exact failure shipped once; see FIELD-NOTES bug 8.
            if path in known:
                findings.append(
                    f"step {num} says to CREATE `{path}`, but it already exists "
                    f"({index['files'][path].get('size', '?')} bytes). "
                    f"If the map missed why (e.g. sys.path), verify before overwriting.")

    # check 2: a step uses a path before the step that creates it
    for num, body in steps:
        for m in re.finditer(r"`([^`\n]{2,120})`", body):
            path = m.group(1).strip().lstrip("./")
            if path in created and created[path] > num and path not in known:
                findings.append(
                    f"step {num} references `{path}` but it is not created "
                    f"until step {created[path]}: order is inverted.")

    # check 3: paths that neither exist nor are created by any step
    mentioned = set()
    for m in re.finditer(r"`([^`\n]{2,120})`", text):
        # A path mentioned only to say "leave it alone" is not a plan step.
        # Rule 5 makes every spec carry a Do-NOT section, so without this the
        # phantom check false-positives on nearly every work order that
        # forbids touching a gitignored or absent file.
        line_start = text.rfind("\n", 0, m.start()) + 1
        line = text[line_start:text.find("\n", m.start()) if text.find("\n", m.start()) != -1 else len(text)]
        if re.search(r"\bdo\s+not\b|\bdon'?t\b|\bnever\b|\bavoid\b|\bleave\b", line, re.I):
            continue
        tok = m.group(1).strip()
        # Backticks wrap commands and scratch paths too, not just project
        # files. Without these guards a verification block like
        # `pytest ... | tee /tmp/out.txt` gets reported as four invented
        # paths, which trains you to ignore the whole section.
        if re.search(r"[|;&$><*(){}\[\]]|\s", tok):
            continue                      # a shell command, not a path
        if tok.startswith(("/", "~")):
            continue                      # absolute/scratch path, not repo-relative
        tok = tok.lstrip("./")
        if "/" in tok and re.search(r"\.\w{1,5}$", tok):
            mentioned.add(tok)
    for path in sorted(mentioned):
        if path not in known and path not in created:
            findings.append(
                f"`{path}` is referenced but does not exist and no step "
                f"creates it: possible typo or invented path.")

    # check 4: verification gate that cannot run
    low = text.lower()
    if "pytest" in low and not any(
            n.startswith(("tests/", "test/")) or pathlib.Path(n).name.startswith("test_")
            for n in known if n.endswith(".py")):
        if not any("test" in p for p in created):
            findings.append(
                "verification runs pytest, but the project has no test files "
                "and no step creates any, so the gate can never pass.")

    return findings


def lint_block(findings):
    """Render findings as a section appended to the work order."""
    if not findings:
        return ""
    L = ["", _LINT_TITLE, ""]
    for f in findings:
        L.append(f"- {f}")
    return "\n".join(L)


# --------------------------------------------------------------------------
# rendering into the prompt
# --------------------------------------------------------------------------

def render(index, max_chars=MAX_RENDER_CHARS):
    """Turn the index into the text block the expander actually reads.

    Docs first, then code: when a request is about documentation, the doc
    outlines are what matter, and they must survive the truncation cap.
    """
    files = index.get("files", {})
    docs, code, other = [], [], []
    for rel, e in sorted(files.items()):
        ext = pathlib.Path(rel).suffix.lower()
        (docs if ext in DOC_EXT else code if ext in CODE_EXT else other).append((rel, e))

    lines, used = [], 0
    truncated = False

    def emit(rel, e):
        nonlocal used, truncated
        if truncated:
            return
        block = [rel]
        if e.get("doc"):
            block.append(f"    “{e['doc']}”")
        if e.get("imports"):
            block.append("    imports: " + ", ".join(e["imports"]))
        for d in e.get("defs", []):
            block.append("    " + d)
        if not e.get("defs") and not e.get("doc"):
            block[0] = f"{rel}  ({e.get('size', 0)} bytes)"
        text = "\n".join(block)
        if used + len(text) > max_chars:
            truncated = True
            return
        lines.append(text)
        used += len(text) + 1

    if docs:
        lines.append("== documentation ==")
        for rel, e in docs:
            emit(rel, e)
    if code:
        lines.append("\n== code ==")
        for rel, e in code:
            emit(rel, e)
    if other:
        lines.append("\n== other files ==")
        names = [rel for rel, _ in other]
        lines.append("    " + ", ".join(names[:120]))

    header = (f"Project: {index.get('root')}  "
              f"({index.get('file_count', 0)} files, "
              f"indexed {time.strftime('%Y-%m-%d %H:%M', time.localtime(index.get('scanned_at', 0)))})")
    if truncated or index.get("truncated"):
        header += "\nNOTE: index truncated; some files are not shown."
    return header + "\n\n" + "\n".join(lines)
