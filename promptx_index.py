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
import posixpath
import re
import stat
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

# 2: nothing is read through a symlink
INDEX_FORMAT = 2


def cache_path(root, cache_dir):
    """One cache file per indexed folder, named by a hash of its path."""
    h = hashlib.sha1(str(pathlib.Path(root).resolve()).encode()).hexdigest()[:16]
    return pathlib.Path(cache_dir) / f"{h}.json"


def load_index(root, cache_dir):
    p = cache_path(root, cache_dir)
    if not p.exists():
        return None
    try:
        idx = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    _forget_old_text(idx)
    return idx


def _forget_old_text(index):
    """An older version read through symlinks and stored what it found, and the
    hosted server uses a stored map without rescanning. The link may be gone by
    now, so keep only the names from any map that version wrote. A pushed map
    was built elsewhere and cannot be rebuilt here: it is left as it is."""
    files = index.get("files")
    if (index.get("remote") or index.get("format") == INDEX_FORMAT
            or not isinstance(files, dict)):
        return
    for rel, entry in files.items():
        if isinstance(entry, dict):
            files[rel] = {k: entry[k] for k in ("size", "mtime") if k in entry}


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

    stored = {} if force else (load_index(root, cache_dir) or {})
    # entries from an older format have lost their text, so they are parsed again
    old = (stored.get("files") or {}) if stored.get("format") == INDEX_FORMAT else {}
    files, reused, parsed = {}, 0, 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in sorted(dirnames)
                       if d not in SKIP_DIRS and not d.startswith(".")]
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            full = pathlib.Path(dirpath) / name
            try:
                st = full.lstat()
            except OSError:
                continue
            rel = str(full.relative_to(root))

            prev = old.get(rel)
            if stat.S_ISLNK(st.st_mode):
                # never read: the target can be any file on this machine
                files[rel] = {"size": st.st_size, "mtime": int(st.st_mtime)}
            elif prev and prev.get("size") == st.st_size and prev.get("mtime") == int(st.st_mtime):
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
        "format": INDEX_FORMAT,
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
SNAP_WATCH = 2                    # which files a snapshot covers; bump when it changes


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


# What --snap and --check watch is not what --scan reads: watch where code and
# config are written by hand, leave out what changes by itself. Both lists are by
# name and cannot be complete, so the report says what it skipped. Git is not
# asked: what it tracks or ignores can be changed by the very agent being checked.
#
# Hidden folders that hold hand-written config. Any other hidden folder is taken
# to be a tool's state.
_HIDDEN_WATCHED = {".github", ".gitlab", ".circleci", ".buildkite", ".husky",
                   ".devcontainer", ".vscode", ".claude", ".cursor", ".cargo",
                   ".config", ".mvn", ".storybook", ".changeset", ".githooks",
                   ".gitea", ".forgejo", ".woodpecker", ".yarn", ".ebextensions",
                   ".platform", ".well-known", ".server", ".vitepress", ".vuepress",
                   ".claude-plugin", ".agents"}
# Written by tools inside folders that are otherwise watched.
_TOOL_SUBDIRS = {("vendor", "bundle"), (".husky", "_"), (".claude", "worktrees"),
                 (".claude", "agent-memory"), (".cargo", "registry"), (".cargo", "git"),
                 (".yarn", "cache"), (".yarn", "unplugged"), (".yarn", "__virtual__"),
                 (".vitepress", "cache")}
# Builds and installs write here.
_OUTPUT_DIRS = {"build", "dist", ".next", "target", "coverage", "node_modules",
                "site-packages", "Pods", "DerivedData"}
# Version control and Python caches: not worth naming in the report.
_QUIET_DIRS = {".git", ".hg", ".svn", ".jj", "__pycache__", ".pytest_cache",
               ".mypy_cache", ".ruff_cache"}
_VENV_NAME = re.compile(r"\.?(venv|env)([-._].*)?")
_TOOL_FILE = re.compile(
    r"\.git|\.DS_Store|\._.+|\..+\.sw[a-px]|\.#.+|\.coverage(\..+)?|\.eslintcache|"
    r"\.dmypy\.json|\.testmondata.*|\.rspec_status|\.phpunit\.result\.cache|"
    r"\.aider\.(chat|input|llm|tags).*|\.stylelintcache|\.prettiercache|"
    r"install-state\.gz|scheduled_tasks\.lock|ralph-loop\.local\.md")


def _written_by_tools(folder):
    """Is this a folder whose changes --check does not judge?"""
    name, parent = folder.name, folder.parent.name
    if name in _QUIET_DIRS or name in _OUTPUT_DIRS:
        return True
    if name.startswith(".") and name not in _HIDDEN_WATCHED:
        return True
    # the name and the marker both, so a stray marker cannot hide another folder
    if _VENV_NAME.fullmatch(name) and ((folder / "pyvenv.cfg").exists()
                                       or (folder / "conda-meta").is_dir()):
        return True
    if name == "vendor":            # Composer installs here; other vendoring is source
        return (folder / "composer" / "installed.json").exists()
    return (parent, name) in _TOOL_SUBDIRS


def _walk_state(root, also=(), skipped=None, held=()):
    """{relpath: {size, mtime, sha}} for everything worth watching.

    also: files to watch even where the walk does not go (named by the work
    order, or seen by the snapshot). skipped, if given, collects the folders
    left unwatched. held: folders to walk whatever they look like now."""
    root = pathlib.Path(root).resolve()
    state = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = pathlib.Path(dirpath)
        keep = []
        for d in dirnames:
            rel = (here / d).relative_to(root).as_posix()
            if rel in held or not _written_by_tools(here / d):
                keep.append(d)
            elif skipped is not None and d not in _QUIET_DIRS:
                skipped.add(rel + "/")
        dirnames[:] = keep
        for name in filenames:
            if _TOOL_FILE.fullmatch(name):
                continue
            full = here / name
            try:
                st = full.stat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):            # opening a pipe would block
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
    r"|(?:cargo|go|make|mix|dotnet) +test|git +(?:diff|status|log|show)|ruff +check"
    r"|(?:bundle +exec +)?(?:(?:\S*/)?(?:rspec|jest|vitest|phpunit)|rails +test)"
    r"|grep|rg|ls|cat)"
    r"(?: +.*)?")
# redirects, pipes, chains, and flags that write a file
_CAN_WRITE = re.compile(r"[<>|;&`$]|(?:^| )(?:-o\b|--(?:out|output|fix|write|junit|"
                        r"cov-report|snapshot-update|update|add-noqa)|-update\b)")
_FILE_ARG = re.compile(r"[\w./\[\]-]+/[\w.\[\]-]+\.[A-Za-z]\w{0,4}")
# Running something is not changing a file: a script, a server route, a shell or
# git step that leaves file contents alone.
_RUN_COMMAND = re.compile(
    r"(?:\w+=\S* +)*(?:timeout +\S+ +)?(?:(?:poetry|pipenv|uv) run +)?"
    r"(?:(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) +(?:/|https?:)\S*(?: +.*)?"
    r"|(?:cd|source|\.|mkdir|chmod|git +(?:checkout -b|switch -c|push|pull|fetch|add"
    r"|commit|branch)|\./\S+"
    r"|(?:\S*/)?(?:python[\d.]*|pip3?|node|deno|bun|npm|npx|pnpm|yarn|cargo|go|make"
    r"|docker|curl|ruby|php|java|bash|sh|zsh|uvicorn|flask|flake8|black|isort|prettier"
    r"|eslint|tsc|jq|head|tail|wc|test|echo|sort|uniq|sleep|true))"
    r"(?: +\S.*)?)")
_QUOTED = re.compile(r""""[^"]*"|'[^']*'""")      # a `;` or `|` in here joins nothing
_JOINED = re.compile(r" *(?:&&|\|\||;|\|) *")
_HARMLESS = re.compile(r" *(?:2>&1|[12&]?> ?/dev/null)")
# these rewrite what they are given, unless only asked to look
_FORMATTER = re.compile(r"(?<![\w.-])(?:black|isort|autopep8|prettier|codemod)(?![\w-])"
                        r"|/codemod\.\w+")
# A mention that is not a file yet is required only if it looks like one.
_NEW_FILE_EXT = CODE_EXT | DOC_EXT | CONF_EXT | {
    ".html", ".htm", ".css", ".scss", ".sass", ".less", ".sql", ".xml", ".svg",
    ".vue", ".svelte", ".astro", ".proto", ".graphql", ".gql", ".tf", ".csv",
    ".ipynb", ".scala", ".ex", ".exs", ".hs", ".lua", ".dart", ".zig", ".prisma",
    ".gradle", ".ps1", ".bat", ".conf", ".service", ".lock", ".properties",
    ".example", ".template", ".sample", ".mdx", ".pyi", ".pyw", ".kts", ".jsonl",
    ".ndjson", ".mts", ".cts", ".cls", ".trigger"}
# `self.lock` and `res.json` are code, not files.
_CODE_NAME = re.compile(r"(?:self|this|cls|process|import\.meta|req|res|resp|request"
                        r"|response)\.[\w.]+")
# ...but `response.py` is a file: nobody calls an attribute that
_MODULE_EXT = (CODE_EXT - {".c", ".h"}) | {".pyi", ".md"}
# names whose ending is over five letters; `.example` only after a first ending,
# because `users.sample` is a method
_LONG_NAME = re.compile(r"\.env\.[\w.]+|.+\.(?:svelte|astro|graphql|prisma|gradle"
                        r"|markdown|ndjson)|.+\.\w{1,5}\.(?:example|sample|template)")
# quoted for what it says: an HTTP header, or a media type with parameters
_HEADER = re.compile(r"(?:(?:[A-Z][A-Za-z]*(?:-[A-Za-z0-9]+)*|[a-z]+(?:-[a-z0-9]+)+): "
                     r"|(?:application|text|image|audio|video|multipart)/[\w.+-]+ *;).*")
# served over HTTP at least as often as written, so `/openapi.json` is a route
_SERVED_EXT = {".json", ".jsonl", ".ndjson", ".yaml", ".yml", ".xml", ".txt", ".csv",
               ".html", ".htm", ".svg"}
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


def _runs(raw):
    """(command, words) for each command in `raw`, if all it does is run things;
    else None. The command is judged with its quoted strings masked; the words
    have them back, without the quotes."""
    quoted = []

    def mask(m):
        quoted.append(m[0][1:-1])
        return f"\0{len(quoted) - 1}\0"

    def unmask(word):
        return re.sub("\0(\\d+)\0", lambda m: quoted[int(m[1])], word)

    parts = _JOINED.split(_HARMLESS.sub("", _QUOTED.sub(mask, raw)))
    if all((_CHECK_COMMAND.fullmatch(p) or _RUN_COMMAND.fullmatch(p))
           and not _CAN_WRITE.search(p)
           and (not _FORMATTER.search(p) or re.search(r" --(?:check|diff)\b", p))
           for p in parts):
        return [(p, [unmask(w) for w in p.split()]) for p in parts]
    return None


def _looks_new(raw, tok, root):
    """Could `tok`, which is not there, be a file the order wants made?"""
    suffix = pathlib.PurePosixPath(tok).suffix.lower()
    if ("://" in raw or re.match(r"[\w.-]+:\d+/", raw)
            or (_CODE_NAME.fullmatch(raw) and suffix not in _MODULE_EXT)):
        return False                                    # a URL, an address, code
    # `/config/app.json` is meant from the top only if there is a config folder
    served = raw.startswith("/") and suffix in _SERVED_EXT
    if not served and (suffix in _NEW_FILE_EXT
                       or re.fullmatch(r"(?:.*/)?\.env(?:\.[\w.]+)?", tok)):
        return True                     # `/src/a.py` too: often meant from the top
    if (raw.startswith(("/", "~")) and not served) or "/" not in (tok if served else raw):
        return False                                    # a route, or outside
    try:
        return (root / tok).parent.is_dir()
    except OSError:
        return False


def spec_paths(text, known=(), root=None, asides=None):
    """Repo-relative paths a work order actually names.

    Backticked tokens are the reliable signal; the system prompt requires full
    relative paths, and models comply. Anything already in the index counts too,
    which catches paths mentioned in prose.

    A name that no change could ever match would fail finished work for ever, so
    commands, folders, routes and the like are not counted. Those that could still
    be a file go in `asides`: they may appear, but are not required.
    """
    if not text:
        return []
    # our own appended block repeats names from the text above it
    text = text.split(_LINT_TITLE)[0]
    if root is not None:
        root = pathlib.Path(root)
        text = text.replace(f"{root}/", "")       # absolute, but inside the project
    known = set(known)
    asides = set() if asides is None else asides

    def exists(path):
        try:
            return path in known or bool(root and (root / path).is_file())
        except OSError:                             # under a folder nobody may read
            return False

    def file_arg(path, under):
        """Is this word of a command a file path?"""
        if not _FILE_ARG.fullmatch(path.replace(" ", "_")):
            return False
        if " " not in path:
            return True
        # it was quoted: a path only if it starts in a folder that is there, so
        # that `-m "not slow or see a/b.py"` stays a message
        try:
            return bool(root and (root / under / path.split("/")[0]).is_dir())
        except OSError:
            return False

    found = set()
    for m in re.finditer(r"`([^`\n]{2,120})`", text):
        raw = m.group(1).strip().removeprefix("$ ")
        runs = _runs(raw) if " " in raw and not exists(raw) else None
        if runs:
            under = ""                      # where `cd` has taken the commands
            for part, words in runs:
                if words[0] == "cd" and len(words) > 1:
                    under = posixpath.normpath(words[1])
                    under = "" if under == "." else under + "/"
                    continue
                if re.match(r"(?:git|grep|rg) ", part):
                    continue
                # a file a check needs is required if it is not there yet; one a
                # script or server command names may appear, but is not required
                into = found if _CHECK_COMMAND.fullmatch(part) else asides
                for arg in words[1:]:
                    path = _repo_path(arg, exists)
                    if (not arg.startswith(("-", "/", "~")) and file_arg(path, under)
                            and not exists(path) and not exists(under + path)):
                        into.add(under + path)
            continue
        if _HEADER.fullmatch(raw) and not any(map(_FILE_ARG.fullmatch, raw.split())):
            continue
        tok = _repo_path(raw, exists)
        slash = "/" in raw       # asked before `./` is stripped: `./Makefile` is a path
        if not tok or tok.endswith("/") or (" " in tok and not slash):
            continue
        if root is not None and (root / tok).is_dir():
            continue
        # a leading dot is not an extension: a bare `.env` stays uncounted
        if slash or re.search(r"\.\w{1,5}$", tok.lstrip(".")) or _LONG_NAME.fullmatch(tok):
            if (root is None or " " in tok or exists(tok) or _looks_new(raw, tok, root)):
                found.add(tok)
            else:
                asides.add(tok)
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
        # a whole name: `api.py` is not in `myapi.py`, nor `test` in `latest`
        # nor `config.json` in `config.json.example`, nor `api.py` in `test_api.py`
        if re.search(rf"(?<![A-Za-z0-9])(?<![A-Za-z0-9]_){re.escape(k)}"
                     rf"(?![A-Za-z0-9]|[._][A-Za-z0-9])", rest):
            found.add(k)
    return sorted(found)


# The two lists a work order ends its steps with: FILES: (what must change) and
# LEAVE UNCHANGED: (what is named but must not). A half-read list could excuse
# work the order asked for, so anything unexpected discards the whole list.
def _list_head(name):
    return re.compile(rf"(?:#{{1,6}} *)?(?:\*\*)? *{name} *(?:\*\*)? *(?::(?: *\*\*)?(?P<rest>.*))?")


_FILES_HEAD = _list_head("FILES")
_KEEP_HEAD = _list_head("LEAVE UNCHANGED")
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
# no note, ::test or :12: a ban on part of a file must not excuse the whole of it
_PLAIN_ENTRY = re.compile(r"(?:\*\*)?(?:`(?P<tick>[^`:]+)`|(?P<bare>[\w.@/\[\]-]+))(?:\*\*)?")
_NONE = re.compile(r"(?i)none\.?(?: *\((?:read-only(?: audit)?|report only|audit only"
                   r"|no (?:file )?changes?)\))?\.?")
_MAX_LIST_LINE = 1000       # longer is not a path list, and is slow to match


def _list_block(names):
    return re.compile(
        rf"(?m)^[#* ]*(?:{names})[*: ]*\n(?:[ \t]*\n)*"
        r"(?:[ \t]*(?:[-*+]|\d{1,2}[.)]) +[`*]*[\w.@/\[\]-]+[`*]*[ \t]*(?:\n|$))+")


# a list written with numbers is not a list of steps
_FILES_BLOCK = _list_block("FILES|LEAVE UNCHANGED")
_KEEP_BLOCK = _list_block("LEAVE UNCHANGED")    # not files the plan has to have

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


def _listed_path(item, known, root, entry=_ENTRY):
    """The one path a list entry states, or None if it is not plainly one."""
    m = entry.fullmatch(item)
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
    return _read_list(text, _FILES_HEAD, _KEEP_HEAD, _ENTRY, known, root)


def unchanged_list(text, known=(), root=None):
    """The files a work order says must be left alone, read the same way."""
    return _read_list(text, _KEEP_HEAD, _FILES_HEAD, _PLAIN_ENTRY, known, root)


def _read_list(text, heading, other, entry, known, root):
    if not text or "was CUT OFF at the token limit" in text:
        return None
    lines = text.split(_LINT_TITLE)[0].splitlines()
    # a stage is pasted on its own; one stage's list would excuse the others
    if any(re.match(r"(?i)\W{0,8}stage +\d", line) for line in lines):
        return None
    heads = [(i, m) for i, line in enumerate(lines)
             if len(line) <= _MAX_LIST_LINE and (m := heading.fullmatch(line.strip()))]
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
        if other.fullmatch(line.strip()):
            break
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
    paths = [_listed_path(i, known, root, entry) for i in items]
    if not paths or None in paths or any(_NONE.fullmatch(p) for p in paths):
        return None
    return sorted(set(paths))


def _runner_files(files):
    """What a test command is chosen from: not in a hidden or skipped folder."""
    return [p for p in files
            if not any(d.startswith(".") or d in SKIP_DIRS for d in p.split("/")[:-1])]


def snapshot(root, cache_dir, spec=None, with_tests=True, index=None):
    """Record the baseline: file state, the spec, and the current test result."""
    root = pathlib.Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a directory: {root}")
    idx = index or load_index(root, cache_dir) or {}

    known = (idx.get("files") or {}).keys()
    aside = set()
    mentioned = spec_paths(spec, known, root=root, asides=aside)
    listed = files_list(spec, known, root=root)
    keep = unchanged_list(spec, known, root=root)
    # A mentioned file is excused only when the order itself lists it as one to
    # leave unchanged and not as one to change. A file on neither list counts.
    excused, off_list = [], []
    if listed is None:
        named = mentioned
    else:
        excused = sorted(set(keep or []) - set(listed))
        off_list = sorted(set(mentioned) - set(listed) - set(excused))
        named = sorted(set(listed) | set(off_list))
    aside -= set(named) | set(excused) | set(listed or [])
    watched = sorted(set(named) | set(excused))           # a forbidden edit must show
    skipped = set()
    files = _walk_state(root, also=watched, skipped=skipped)
    # from what is on disk: a folder that was never scanned has tests too
    cmd = test_command({"files": _runner_files(files)})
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
        "watch": SNAP_WATCH,
        "unwatched": sorted(skipped),
        "spec": spec,
        "spec_files": named,
        "aside": sorted(aside),
        "listed": listed is not None,
        "kept": keep is not None,
        "excused": excused,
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

    if before.get("watch") != SNAP_WATCH:
        return {"error": "this snapshot was taken by an older version of promptx, "
                         "which watched fewer files. Review the changes by hand, "
                         "then run --snap again"}

    # named at both ends: a folder deleted since the snapshot is still unwatched
    skipped = set(before.get("unwatched") or [])
    # a folder watched then stays watched: a marker added since cannot hide it
    then = tuple(skipped)
    held = {p.as_posix() for rel in before["files"] if not rel.startswith(then)
            for p in pathlib.PurePosixPath(rel).parents}
    # everything seen then is looked at again, however the folders have changed
    after_files = _walk_state(root, also=[*before["files"],
                                          *(before.get("spec_files") or []),
                                          *(before.get("excused") or [])],
                              skipped=skipped, held=held)
    modified, added, deleted = _changed(before["files"], after_files)
    touched = set(modified) | set(added) | set(deleted)

    named = set(before.get("spec_files") or [])
    # A named path that does not exist yet is still legitimately "named".
    aside = set(before.get("aside") or [])     # may appear, never required
    # a folder the order wants made is done once something is put in it
    met = {p for p in named if p in touched
           or p not in before["files"] and any(t.startswith(p + "/") for t in touched)}
    done = sorted(met)
    untouched = sorted(named - met)
    unspecified = sorted(p for p in touched if p not in named | aside)

    # before and after together: deleting the tests must not switch the run off
    cmd = test_command({"files": _runner_files({**before["files"], **after_files})})
    tests_after = run_tests(root, cmd) if (with_tests and cmd) else None

    return {
        "root": str(root),
        "taken_at": before["taken_at"],
        "elapsed_s": int(time.time()) - before["taken_at"],
        "had_spec": bool(before.get("spec")),
        "modified": modified, "added": added, "deleted": deleted,
        "listed": bool(before.get("listed")),
        "kept": bool(before.get("kept")),
        "excused": before.get("excused") or [],
        "not_required": [p for p in before.get("excused") or [] if p not in touched],
        "off_list": before.get("off_list") or [],
        "spec_named": sorted(named),
        "spec_done": done,
        "aside": sorted(aside - touched),
        "spec_untouched": untouched,
        "unspecified": unspecified,
        "unwatched": sorted(skipped),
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
                     "was recorded (build, install, cache and most hidden folders "
                     "are not watched)")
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
        if not rep.get("listed"):
            source = "no readable FILES list, so every file mentioned counts"
        elif not rep.get("kept"):
            source = ("the FILES list, plus every file named: "
                      "no readable LEAVE UNCHANGED list")
        else:
            source = "the FILES list, plus files named that are not on LEAVE UNCHANGED"
        L.append(f"SPEC NAMED {len(rep['spec_named'])} PATH(S)  ({source})")
        for p in rep["spec_done"]:
            L.append(f"  [changed]   {p}")
        for p in rep["spec_untouched"]:
            why = ("on neither list, but named in the order"
                   if rep.get("kept") and p in (rep.get("off_list") or ())
                   else "named in the spec, never changed")
            L.append(f"  [UNTOUCHED] {p}   <- {why}")
        if not rep["spec_named"]:
            L.append("  (the FILES list says none)" if rep.get("listed")
                     else "  (no paths parsed out of the work order)")
        L.append("")
        if rep.get("aside"):
            L.append(f"NOT COUNTED ({len(rep['aside'])}) "
                     f"- mentioned, but not a file at --snap")
            for p in rep["aside"]:
                L.append(f"  ? {p}")
            L.append("")
        if rep.get("not_required"):
            L.append(f"NOT REQUIRED ({len(rep['not_required'])}) "
                     f"- on the LEAVE UNCHANGED list and not on FILES")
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
    if rep.get("unwatched"):
        L.append(f"  NOT WATCHED (changes there are not judged): "
                 f"{', '.join(rep['unwatched'])}")
    L.append("")

    if rep["had_spec"] and rep["unspecified"]:
        L.append(f"UNSPECIFIED ({len(rep['unspecified'])}) "
                 f"- changed but not asked for")
        for p in rep["unspecified"]:
            why = ("   <- on the LEAVE UNCHANGED list"
                   if p in (rep.get("excused") or ()) else "")
            L.append(f"  ! {p}{why}")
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
    planned = _KEEP_BLOCK.sub("", text)
    for m in re.finditer(r"`([^`\n]{2,120})`", planned):
        # A path mentioned only to say "leave it alone" is not a plan step.
        # Rule 5 makes every spec carry a Do-NOT section, so without this the
        # phantom check false-positives on nearly every work order that
        # forbids touching a gitignored or absent file.
        line_start = planned.rfind("\n", 0, m.start()) + 1
        line_end = planned.find("\n", m.start())
        line = planned[line_start:line_end if line_end != -1 else len(planned)]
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
