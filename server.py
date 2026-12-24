#!/usr/bin/env python3
"""promptx, hosted: indexes projects and turns vague requests into explicit prompts.

Runs on a NAS or any always-on box so every device on the network can use it.
All configuration comes from environment variables or a .env file (see
.env.example): API keys, local model endpoints, which folders may be scanned.

    python3 server.py --port 7331 --host 0.0.0.0
"""

import argparse
import html
import re
import http.client
import http.server
import json
import os
import pathlib
import socketserver
import time
import urllib.error
import urllib.request

# Optional: without it, promptx still works on filenames alone.
try:
    import promptx_index
except ImportError:
    promptx_index = None

try:
    from promptx_version import VERSION
except ImportError:
    VERSION = "unknown"

# Output styles, presets and the vague-word lint (0.4.0). Required: the page
# draws its controls from it.
import promptx_styles

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# DeepSeek direct, using its own dedicated key rather than routing through
# OpenRouter. Same OpenAI-compatible shape; context caching is automatic.
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
# Two local engines on your own hardware. The variable names keep their
# original SPARK_ prefix so existing configs keep working; LOCAL_LABEL sets
# what the picker calls the machine. No default model: it must match what the
# server has loaded, so an unset model is reported, never guessed.
SPARK_URL = os.getenv("PROMPTX_SPARK_URL", "http://localhost:11434/v1/chat/completions")
SPARK_MODEL = os.getenv("PROMPTX_SPARK_MODEL", "")
# vLLM serves one model at a time, so this must match whatever is loaded.
SPARK_VLLM_URL = os.getenv("PROMPTX_SPARK_VLLM_URL", "http://localhost:8000/v1/chat/completions")
SPARK_VLLM_MODEL = os.getenv("PROMPTX_SPARK_VLLM_MODEL", "")
LOCAL_LABEL = os.getenv("PROMPTX_LOCAL_LABEL", "").strip()


def _thinking(value):
    """PROMPTX_LOCAL_THINKING: unset sends nothing and the model's chat template
    decides; on/off sends chat_template_kwargs.enable_thinking. Qwen4 thinks by
    default, which made expansions about 3x slower and used up to half the
    output budget on reasoning the user never sees."""
    v = (value or "").strip().lower()
    if not v:
        return None
    if v in ("on", "true", "1", "yes"):
        return True
    if v in ("off", "false", "0", "no"):
        return False
    raise SystemExit(f"promptx: PROMPTX_LOCAL_THINKING={value!r} must be on or off (or unset).")


LOCAL_THINKING = _thinking(os.getenv("PROMPTX_LOCAL_THINKING"))


def _local_label(engine):
    """"GPU box (local · vLLM)" with a label set, "Local model · vLLM" without."""
    return f"{LOCAL_LABEL} (local · {engine})" if LOCAL_LABEL else f"Local model · {engine}"
ENV_FILE = pathlib.Path(os.getenv("PROMPTX_ENV", str(pathlib.Path(__file__).resolve().parent / ".env")))
# Optional link back to a dashboard or home page; no link when unset.
HOME_URL = os.getenv("PROMPTX_HOME_URL", "").strip()
if HOME_URL and not re.match(r"https?://", HOME_URL, re.I):
    print(f"promptx: ignoring PROMPTX_HOME_URL {HOME_URL!r}: it must start with http:// or https://")
    HOME_URL = ""


def _project_roots(value):
    """Folders the server may list and scan. PROMPTX_ROOTS is a list separated
    by commas or the OS path separator. Unset: /projects (the Docker mount
    point) if it exists, else the home directory."""
    roots = [r.strip() for r in value.replace(os.pathsep, ",").split(",") if r.strip()]
    if roots:
        return roots
    return ["/projects"] if pathlib.Path("/projects").is_dir() else [str(pathlib.Path.home())]


PROJECT_ROOTS = _project_roots(os.getenv("PROMPTX_ROOTS", ""))
# The container bind-mounts this project at /app, so /app/.index and
# <script dir>/.index are THE SAME directory on disk. Resolving it from the
# script's own location instead of hardcoding /app means the container and a
# bare host process share one index store; they used to disagree, and the
# host process silently saw zero indexed folders because /app does not exist
# outside the container.
_DEFAULT_INDEX = (pathlib.Path("/app/.index") if pathlib.Path("/app").is_dir()
                  else pathlib.Path(__file__).resolve().parent / ".index")
INDEX_DIR = pathlib.Path(os.getenv("PROMPTX_INDEX_DIR", str(_DEFAULT_INDEX)))

# id, label, cost, strength, best-for
MODELS = [
    ("google/gemini-2.5-flash-lite", "Gemini 2.5 Flash Lite", "$0.10/M",
     "Balanced and clean",
     "The default. Fast, never emits reasoning traces, and reliably produces "
     "tidy numbered steps. Best all-round choice for turning a feature request "
     "into a file-by-file plan."),
    ("qwen/qwen3.7-flash", "Qwen3.7 Flash", "$0.03/M",
     "Cheapest paid · 1M context",
     "A third the price of the default with a huge context window. Use it when "
     "you are pasting a very large project tree, or when you are iterating a lot "
     "and want cost near zero. Slightly less polished formatting."),
    ("qwen/qwen3.8-max", "Qwen3.8 Max", "$2/M in · $6/M out",
     "Flagship Qwen · 1M context",
     "The heavyweight option: a 1M-token window with flagship-grade planning. "
     "Use it when the scanned map is huge or the cheap tier keeps losing the "
     "plot: big repos, tangled import graphs, multi-package changes. Costs "
     "about 20x the default per expansion, which is still only cents. Overkill "
     "for small, simple requests."),
    ("meta-llama/llama-3.1-8b-instruct", "Llama 3.1 8B", "$0.05/M",
     "Small and literal",
     "Follows the template rigidly and adds little of its own. Good when you "
     "already know exactly what you want and just need it formatted as explicit "
     "steps. Weakest at inferring unstated requirements."),
    ("inclusionai/ling-3.0-flash:free", "Ling 3.0 Flash", "free",
     "No cost · rate limited",
     "Free tier, perfectly adequate for this one-shot rewriting task. Falls over "
     "under heavy use because of rate limits, fine for occasional expansions."),
    ("anthropic/claude-haiku-4.5", "Claude Haiku 4.5", "~$1/M",
     "Best reasoning of the cheap tier",
     "Noticeably better at catching what you did NOT say: missing dependencies, "
     "ordering problems, edge cases. Worth the extra cost for gnarly multi-file "
     "refactors where a bad plan wastes an hour."),
    ("deepseek-v4-flash", "DeepSeek V4 Flash", "$0.14/M",
     "Best value · 1M context",
     "Beats DeepSeek's own larger V4-Pro on all nine of their published agent and "
     "coding benchmarks (Terminal Bench 82.7 vs 72.1) at a third of its price. "
     "284B mixture-of-experts, 13B active, 1M context. Uses a dedicated DeepSeek "
     "key, not OpenRouter. It is a reasoning model, so it thinks before it writes "
     "and gets a larger token budget here. $0.14 in / $0.28 out per 1M."),
    ("__local_vllm__", _local_label("vLLM"), "free",
     "Fastest local option",
     "Runs on your own vLLM server (PROMPTX_SPARK_VLLM_URL), usually quicker "
     "than Ollama on the same hardware. vLLM serves one model at a time, so "
     "PROMPTX_SPARK_VLLM_MODEL must name the model it has loaded. Nothing "
     "leaves your network and it costs nothing."),
    ("__local__", _local_label("Ollama"), "free",
     "Always-available local option",
     "Runs on your own Ollama server (PROMPTX_SPARK_URL) with the model named "
     "in PROMPTX_SPARK_MODEL. Nothing leaves your network and it costs nothing. "
     "Reasoning traces (<think>) are stripped from the output."),
]


def _load_models(path):
    """The picker list. PROMPTX_MODELS_FILE replaces it with your own JSON list
    of [id, label, cost, strength, description] entries. A bad file stops the
    server at startup with a plain message, rather than failing on first use."""
    if not path:
        return MODELS
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"promptx: cannot read PROMPTX_MODELS_FILE {path}: {e}")
    if (not isinstance(data, list) or not data or not all(
            isinstance(m, list) and len(m) == 5 and all(isinstance(x, str) for x in m)
            for m in data)):
        raise SystemExit(f"promptx: PROMPTX_MODELS_FILE {path} must be a non-empty JSON list "
                         "of [id, label, cost, strength, description] string entries")
    return [tuple(m) for m in data]


MODELS = _load_models(os.getenv("PROMPTX_MODELS_FILE", "").strip())

SYSTEM = """You rewrite vague software requests into explicit work orders for a \
coding agent. You do NOT write the code. You produce instructions.

The agent you are writing for is capable but literal. It follows precise \
instructions well and guesses badly. Ambiguity makes it loop.

Rules for your output:

1. Name EVERY file to create or modify, with its full relative path. Never say \
"the appropriate file" or "relevant modules".
2. If a package needs several modules, list each one separately with what it \
must contain. A missing sibling module is the single most common cause of \
import-error loops.
3. State the order of operations. Create dependencies BEFORE the files that \
import them.
3b. Immediately before the VERIFICATION section, add two sections of bare paths. The first is headed exactly `FILES:` and lists every file the agent must create, change or delete. The second is headed exactly `LEAVE UNCHANGED:` and lists only files your order names that must be exactly as they are now when the task is done. Do not put a file there just because it is not on FILES: a file on neither list is still checked. If unsure, leave it off. One full relative path per line as a `- path` bullet. Nothing else goes in either: no descriptions, no folders, and no path in both. If a section has no files, write `FILES: none` or `LEAVE UNCHANGED: none`.
4. End with a VERIFICATION section the agent cannot fake:
   - Give exact commands. Prefer `python3` over `python`; `python` is often absent.
   - Run the WHOLE suite, never a single test file.
   - Demand the raw output pasted VERBATIM, not summarized, not counted by hand.
   - Include a command that proves which files changed (e.g. `git diff --stat`).
   - State: report numbers exactly as printed, including failures. Do not round,
     total, or characterize them. If something fails, say so and stop.
   - For build tasks: include a NEW or EXTENDED test that FAILS before the
     change and PASSES after it. A suite that is green both before and after
     proves nothing about the work; it only proves nothing broke.
5. Add a short "Do NOT" section naming the likeliest wrong turn for this task.
5b. If the request admits more than one reasonable reading (e.g. "coverage" could mean test coverage or feature coverage), the FIRST line of your output must be:  READ AS: <the reading you chose>  (one line), so a wrong choice is caught in one second instead of after an hour of correct work on the wrong goal. If only one reading is sensible, omit the line entirely; do not use it to restate obvious requests.
6. Under 250 words. Dense and specific, not padded. Never use the em dash character (U+2014); use a colon, comma, semicolon, period or parentheses instead.
7. Output ONLY the work order. No preamble, no reasoning, no commentary about \
what you did. Begin directly with the first step (or the READ AS line when present).

IMPORTANT: You can see file NAMES but not file CONTENTS. If the task requires \
reading code to answer (an audit, a review, "what does X do"), do NOT invent \
findings. Instead instruct the agent to read the relevant files first and \
report what it actually finds.

If the request is already specific, tighten it rather than inflating it."""

# Used when the folder has been indexed. The honesty clause above exists
# because filenames alone cannot support an audit; with a structural map that
# constraint genuinely relaxes, so repeating it would make the model refuse
# work it is now equipped to do.
SYSTEM_DEEP = SYSTEM.replace(
    """IMPORTANT: You can see file NAMES but not file CONTENTS. If the task requires \
reading code to answer (an audit, a review, "what does X do"), do NOT invent \
findings. Instead instruct the agent to read the relevant files first and \
report what it actually finds.""",
    """You have been given a STRUCTURAL MAP of the project: for each file, its \
imports, class and function signatures, and docstrings; for each document, its \
heading outline. You can see what exists and what each piece is for.

You do NOT have the full source. So:
- You MAY state which files are relevant, what is missing, what is inconsistent \
between docs and code, and what a change must touch.
- You MAY NOT assert what a function body does beyond what its name, signature, \
and docstring show. Where the task depends on the implementation, instruct the \
agent to read that specific file first, naming it exactly.
- For documentation tasks, compare the heading outlines against the code \
structure and name the concrete gaps: sections that describe code that no \
longer exists, and code with no documentation covering it.""")


def api_key():
    k = os.getenv("OPENROUTER_API_KEY")
    if k:
        return k
    if ENV_FILE.exists():
        try:
            for line in ENV_FILE.read_text().splitlines():
                line = line.strip()
                if line.startswith("OPENROUTER_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            pass
    return None


def deepseek_key():
    """DeepSeek's own key. Deliberately separate from the OpenRouter key so
    DeepSeek billing and rate limits stay independent."""
    k = os.getenv("DEEPSEEK_API_KEY")
    if k:
        return k
    if ENV_FILE.exists():
        try:
            for line in ENV_FILE.read_text().splitlines():
                line = line.strip()
                if line.startswith("DEEPSEEK_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            pass
    return None


def safe_root(p):
    """Only allow context from known project roots."""
    try:
        rp = pathlib.Path(p).expanduser().resolve()
    except (OSError, RuntimeError):
        return None
    for root in PROJECT_ROOTS:
        try:
            rp.relative_to(pathlib.Path(root).resolve())
            return rp
        except ValueError:
            continue
    return None


def repo_context(root, max_files=600):
    rp = safe_root(root)
    if rp is None:
        return None, f"path must be under {' or '.join(PROJECT_ROOTS)}"
    if not rp.is_dir():
        return None, f"not a directory: {rp}"
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
            "build", ".next", "target", ".mypy_cache", ".pytest_cache"}
    out = []
    # skip names are matched below the root only: a project that lives under a
    # folder called build or env must not read as empty
    for dirpath, dirnames, filenames in os.walk(rp):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            full = pathlib.Path(dirpath, name)
            if name not in skip and full.is_file():
                out.append(full.relative_to(rp))
    names = [str(p) for p in sorted(out)[:max_files]]
    if len(out) >= max_files:
        names.append("... (truncated)")
    return ("\n".join(names) if names else "(empty)"), None


def deep_context(ctx_dir):
    """Rendered structural map for a folder, if one has been indexed.

    Deliberately does NOT go through safe_root. An index is inert data that was
    already built and stored; rendering it touches no filesystem. That is what
    lets a laptop push an index for /Users/you/project and then expand against
    it from a phone; the NAS never needs to see those files, only the map.

    Returns None when there is no index, and the caller falls back to a plain
    filename listing (which does go through safe_root, because it reads disk).
    """
    if promptx_index is None or not ctx_dir:
        return None
    idx = promptx_index.load_index(ctx_dir, INDEX_DIR)
    if not idx or not idx.get("files"):
        return None
    return promptx_index.render(idx)


def reply_text(data):
    """(text, None) from a chat completion, or (None, why).

    A reply with no usable text must never pass as a work order: an agent
    would be handed nothing, or only the verification block added after it.
    """
    try:
        choice = data["choices"][0]
        text = choice["message"]["content"]
        finish = choice.get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        return None, f"Unexpected response: {str(data)[:200]}"
    if text is not None and not isinstance(text, str):
        return None, f"Unexpected response: {str(data)[:200]}"
    text = text or ""
    # some models leak reasoning; keep only what follows the final marker
    for marker in ("</think>", "</thinking>"):
        if marker in text:
            text = text.split(marker)[-1]
    text = text.strip()
    if not text or text.startswith(("<think>", "<thinking>")):
        why = (" It reached the token limit first: narrow the request or pick another model."
               if finish == "length" else "")
        return None, "The model returned no work order text." + why
    return text, None


def expand(request, model, ctx_dir, opts=None, out=None):
    """out: optional dict, filled with "lint" (findings) and "parts" (stage
    boxes, or None) for the MODEL's text only, before promptx appends its own
    warning, verification or lint blocks."""
    o = promptx_styles.normalize(opts)
    ctx, deep = None, None
    # Fixing grammar or writing an image prompt has no use for a project tree.
    if o["shape"] in promptx_styles.STANDALONE:
        ctx_dir = ""
    if ctx_dir and ctx_dir.strip():
        ctx_dir = ctx_dir.strip()
        deep = deep_context(ctx_dir)
        if deep is None:
            ctx, err = repo_context(ctx_dir)
            if err:
                return None, err

    user = request
    if deep:
        user = (f"{deep}\n\nRequest: {request}\n\n"
                f"Use the ACTUAL paths above. Where the request depends on code "
                f"you cannot see the body of, instruct the agent to read that "
                f"specific file first. If something the request depends on is "
                f"missing entirely, say so and instruct the agent to create it.")
    elif ctx:
        user = (f"Project structure:\n```\n{ctx}\n```\n\nRequest: {request}\n\n"
                f"Use the ACTUAL paths above. If something the request depends on "
                f"is missing from the tree, say so explicitly and instruct the "
                f"agent to create it first.")

    local = model in ("__local__", "__local_vllm__")
    vllm = model == "__local_vllm__"
    deepseek = model.startswith("deepseek-")
    # Reasoning models spend part of the completion budget thinking before they
    # emit anything; at 2400 the answer can come back empty.
    system = promptx_styles.system_prompt(SYSTEM_DEEP if deep else SYSTEM, o)
    user = promptx_styles.user_message(user, o)
    payload = {"model": (SPARK_VLLM_MODEL if vllm else SPARK_MODEL) if local else model,
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": user}],
               "temperature": 0.3,
               "max_tokens": max(6000 if deepseek else 2400, promptx_styles.token_budget(o))}
    if local and LOCAL_THINKING is not None:
        payload["chat_template_kwargs"] = {"enable_thinking": LOCAL_THINKING}
    headers = {"Content-Type": "application/json"}
    url = (SPARK_VLLM_URL if vllm else SPARK_URL) if local else (DEEPSEEK_URL if deepseek else OPENROUTER_URL)
    if local and not payload["model"]:
        var = "PROMPTX_SPARK_VLLM_MODEL" if vllm else "PROMPTX_SPARK_MODEL"
        return None, (f"No local model configured. Set {var} to the model your server has "
                      f"loaded (see .env.example), or pick another model.")
    if not local:
        key = deepseek_key() if deepseek else api_key()
        if not key:
            which = "DeepSeek" if deepseek else "OpenRouter"
            var = "DEEPSEEK_API_KEY" if deepseek else "OPENROUTER_API_KEY"
            return None, (f"No {which} key configured on the server. Pick another model, or set "
                          f"{var} in the environment or in {ENV_FILE}")
        headers["Authorization"] = f"Bearer {key}"
        if HOME_URL and not deepseek:
            headers["HTTP-Referer"] = HOME_URL   # OpenRouter's optional app attribution
        headers["X-Title"] = "promptx"

    try:
        req = urllib.request.Request(url, json.dumps(payload).encode(), headers)
        with urllib.request.urlopen(req, timeout=180) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        msg = ""
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", "")
        except Exception:
            pass
        return None, f"HTTP {e.code}: {msg or 'request rejected'}"
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        return None, f"Cannot reach {url}: {e}"
    except ValueError as e:   # not JSON, or an unusable URL
        return None, f"Bad response from {url}: {e}"

    text, err = reply_text(data)
    if err:
        return None, err
    lint = promptx_styles.lint(text, o, "output")
    text, _ = promptx_styles.ensure_gates(text, o)
    text, rules_added = promptx_styles.ensure_stop_rules(text, o)
    model_text = text
    if out is not None:
        out["lint"] = lint
        out["rules_added"] = rules_added
        out["parts"] = (promptx_styles.split_stages(text, attach_rules=o["small_model"])
                        if o["shape"] == "stages" else None)

    # A work order that stops mid-sentence is worse than a short one: the agent
    # executes the visible steps and never learns the rest existed. Surface it.
    if (data.get("choices") or [{}])[0].get("finish_reason") == "length":
        text += ("\n\n**WARNING: this work order was CUT OFF at the token limit "
                 "and is incomplete.** Steps after the last one shown are missing. "
                 "Narrow the request, or point -c at a subdirectory.")

    # Guarantee the evidence gate in code, not by sampling. See
    # promptx_index.verification_block for why this is not a second model.
    if deep and promptx_index is not None:
        idx = promptx_index.load_index(ctx_dir, INDEX_DIR)
        if (idx and promptx_styles.wants_verification_block(o)
                and not promptx_index.has_verification(text)):
            text = text + "\n\n" + promptx_index.verification_block(idx)
        if idx:
            text += promptx_index.lint_block(promptx_index.lint_plan(text, idx))
    if out is not None and out.get("parts"):
        # Whatever promptx appended (cut-off warning, plan lint) is shown
        # under the stage boxes instead of being lost.
        out["parts"]["tail"] = text[len(model_text):].strip()
    return text, None


AUTOPILOT_TIMEOUT = 60
AUTOPILOT_MAX_BYTES = 1_000_000   # the answer is a small JSON object


def autopilot(request, ctx_dir):
    """Suggest style settings for a request, using ONLY the local vLLM model
    (never a paid API). Thinking is always off: this is a quick choice, not
    an answer. Returns {"opts", "why", "dropped", "seconds", "model"} or
    {"error"}; on any failure the page leaves the user's settings alone."""
    if not SPARK_VLLM_MODEL:
        return {"error": "Autopilot needs a local vLLM model: set PROMPTX_SPARK_VLLM_MODEL."}
    request = str(request or "").strip()[:4000]
    if not request:
        return {"error": "Type your request first."}
    payload = {"model": SPARK_VLLM_MODEL,
               "messages": [{"role": "system", "content": promptx_styles.autopilot_system()},
                            {"role": "user", "content": promptx_styles.autopilot_user(
                                request, bool(str(ctx_dir or "").strip()))}],
               "temperature": 0, "max_tokens": 600,
               "chat_template_kwargs": {"enable_thinking": False}}
    t0 = time.time()
    try:
        req = urllib.request.Request(SPARK_VLLM_URL, json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=AUTOPILOT_TIMEOUT) as r:
            body = r.read(AUTOPILOT_MAX_BYTES + 1)
        if len(body) > AUTOPILOT_MAX_BYTES:
            return {"error": "The local model sent an unexpectedly large response."}
        data = json.loads(body)
        text = data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        return {"error": f"The local model refused the request (HTTP {e.code})."}
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        return {"error": f"Cannot reach the local model at {SPARK_VLLM_URL}: {e}"}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        return {"error": "The local model sent an unexpected response."}
    try:
        out = promptx_styles.parse_autopilot(text)
    except ValueError as e:
        return {"error": f"Autopilot could not use the answer: {e}. Your settings are unchanged."}
    out.update(seconds=round(time.time() - t0, 1), model=SPARK_VLLM_MODEL)
    return out


def project_map(ctx_dir, mode):
    """The stored index as text: a short summary, or the full structural map
    (the same text the expander reads). Inert data, like deep_context, so it
    works for indexes pushed from another machine too."""
    if promptx_index is None:
        return {"error": "promptx_index.py is not installed next to server.py"}
    d = (ctx_dir or "").strip() if isinstance(ctx_dir, str) else ""
    if not d:
        return {"error": "pick a project folder first"}
    idx = promptx_index.load_index(d, INDEX_DIR)
    if not idx:
        return {"error": "this folder is not indexed yet: scan it first"}
    if not idx.get("files"):
        # indexed, but nothing in it: say so rather than "not indexed"
        return {"text": f"Project: {idx.get('root', d)}\nThe index has 0 files.",
                "mode": "full" if mode == "full" else "summary", "file_count": 0}
    full = mode == "full"
    try:
        text = promptx_index.render(idx) if full else promptx_styles.map_summary(idx)
    except (AttributeError, TypeError, ValueError) as e:
        # a malformed index pushed from another machine; say so instead of a dead request
        return {"error": f"this index is malformed ({type(e).__name__}): rescan the folder"}
    return {"text": text, "mode": "full" if full else "summary",
            "file_count": idx.get("file_count", 0)}


def do_scan(ctx_dir, force=False):
    """Build or refresh the structural index for one folder."""
    if promptx_index is None:
        return {"error": "promptx_index.py is not installed next to server.py"}
    if not ctx_dir or not ctx_dir.strip():
        return {"error": "no folder given"}
    rp = safe_root(ctx_dir.strip())
    if rp is None:
        return {"error": f"path must be under {' or '.join(PROJECT_ROOTS)}"}
    if not rp.is_dir():
        return {"error": f"not a directory: {rp}"}

    started = time.time()
    try:
        idx = promptx_index.scan(rp, INDEX_DIR, force=force)
    except (OSError, ValueError) as e:
        return {"error": f"scan failed: {e}"}

    return {"ok": True, "root": str(rp),
            "file_count": idx["file_count"], "parsed": idx["parsed"],
            "reused": idx["reused"], "truncated": idx["truncated"],
            "scanned_at": idx["scanned_at"],
            "seconds": round(time.time() - started, 1)}


# Largest POST body read into memory. A browser scan of 2,000 Python files
# with their skeletons is typically a few MB; the page stops attaching
# skeletons once they reach 16 MB as sent, which leaves room for the map.
MAX_POST_BYTES = 32_000_000


def store_index(payload):
    """Accept an index built on another machine and cache it here.

    This is what makes the hosted UI useful for projects that live on a laptop
    rather than on this box: `promptx --push <folder>` scans locally, where the
    files actually are, and uploads only the structural map. Expansion then
    works from any device, including ones that cannot see those files at all.

    Only the map is transmitted: signatures, docstrings, and headings. No file
    bodies, and no config values (the indexer records key names only).
    """
    if promptx_index is None:
        return {"error": "promptx_index.py is not installed next to server.py"}
    root = (payload.get("root") or "").strip()
    files = payload.get("files")
    if not root or not isinstance(files, dict):
        return {"error": "need root and files"}

    # A browser scan sends a skeleton with each .py file (signatures and
    # docstrings, bodies replaced by "..."). Parse it with the same ast code
    # the command line uses, so both build the same map (issue #5). The
    # skeleton itself is never stored. If it does not parse, the browser's
    # own regex outline for that file is kept.
    exact = tried = 0
    for rel, entry in files.items():
        if not isinstance(entry, dict):
            continue
        skel = entry.pop("skel", None)
        if (isinstance(skel, str) and rel.lower().endswith(".py")
                and len(skel) <= promptx_index.MAX_PARSE_BYTES
                and tried < promptx_index.MAX_FILES):
            tried += 1
            try:
                outline = promptx_index._python_outline(skel)
            except MemoryError:
                outline = None
            if outline:
                entry.update(outline)
                exact += 1

    if len(json.dumps(files)) > 8_000_000:
        return {"error": "index too large (>8MB)"}

    index = {"root": root,
             "scanned_at": int(payload.get("scanned_at") or time.time()),
             "file_count": len(files),
             "parsed": int(payload.get("parsed") or 0),
             "reused": int(payload.get("reused") or 0),
             "truncated": bool(payload.get("truncated")),
             "remote": True,
             "files": files}
    try:
        p = promptx_index.cache_path(root, INDEX_DIR)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(index), encoding="utf-8")
    except OSError as e:
        return {"error": f"could not store index: {e}"}
    return {"ok": True, "root": root, "file_count": len(files), "exact": exact}


def list_folders():
    """Folders you can pick, each tagged with whether it has been indexed.

    Combines the immediate subdirectories of every project root with anything
    already in the index cache, so switching between projects is a dropdown
    rather than remembering absolute paths.
    """
    indexed = {}
    if promptx_index is not None:
        for row in promptx_index.list_indexed(INDEX_DIR):
            indexed[row["root"]] = row

    found = []
    for root in PROJECT_ROOTS:
        rp = pathlib.Path(root)
        if not rp.is_dir():
            continue
        try:
            for child in sorted(rp.iterdir()):
                if child.is_dir() and not child.name.startswith((".", "@", "#")):
                    found.append(str(child))
        except OSError:
            continue

    for path in indexed:
        if path not in found:
            found.append(path)

    out = []
    for path in sorted(set(found)):
        row = indexed.get(path)
        out.append({"path": path,
                    "indexed": bool(row),
                    "file_count": row["file_count"] if row else 0,
                    "scanned_at": row["scanned_at"] if row else 0,
                    # A pushed index describes files this host cannot see, so
                    # it can never be rescanned here, only re-pushed from the
                    # machine that owns them.
                    "remote": bool(row and row.get("remote")),
                    "scannable": bool(safe_root(path))})
    # indexed folders first; those are the ones being actively worked on
    return sorted(out, key=lambda r: (not r["indexed"], -r["scanned_at"], r["path"]))


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>promptx: Prompt Expander</title><style>
:root{--bg:#0f1420;--panel:#171d2b;--ink:#e8edf5;--muted:#94a0b4;--line:#26303f;
      --accent:#6ea8fe;--chip:#1e2636;--sh:0 2px 14px rgba(0,0,0,.35)}
@media(prefers-color-scheme:light){:root{--bg:#eef1f6;--panel:#fff;--ink:#1a2230;
  --muted:#5a6474;--line:#e2e7ef;--accent:#2563eb;--chip:#eef2f8;--sh:0 2px 12px rgba(20,30,60,.08)}}
:root[data-theme=light]{--bg:#eef1f6;--panel:#fff;--ink:#1a2230;--muted:#5a6474;
  --line:#e2e7ef;--accent:#2563eb;--chip:#eef2f8;--sh:0 2px 12px rgba(20,30,60,.08)}
:root[data-theme=dark]{--bg:#0f1420;--panel:#171d2b;--ink:#e8edf5;--muted:#94a0b4;
  --line:#26303f;--accent:#6ea8fe;--chip:#1e2636;--sh:0 2px 14px rgba(0,0,0,.35)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
.wrap{max-width:900px;margin:0 auto;padding:34px 20px 70px}
header{display:flex;align-items:center;gap:14px;margin-bottom:6px}
.logo{font-size:34px}h1{margin:0;font-size:26px;letter-spacing:-.02em}
.sub{color:var(--muted);margin:2px 0 0;font-size:14px}
.themebtn{margin-left:auto;background:var(--panel);border:1px solid var(--line);
  border-radius:10px;padding:8px 12px;cursor:pointer;color:var(--muted)}
.back{color:var(--muted);text-decoration:none;font-size:13px}.back:hover{color:var(--accent)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;
  padding:18px;box-shadow:var(--sh);margin-top:22px}
textarea{width:100%;min-height:92px;resize:vertical;border:1px solid var(--line);
  border-radius:10px;padding:12px;font:inherit;background:var(--bg);color:var(--ink)}
textarea:focus,input:focus,select:focus{outline:2px solid var(--accent);outline-offset:-1px}
.row{display:flex;gap:10px;margin-top:12px;flex-wrap:wrap;align-items:center}
input[type=text],select{flex:1;min-width:200px;border:1px solid var(--line);
  border-radius:10px;padding:10px 12px;font:inherit;background:var(--bg);color:var(--ink)}
button{border:0;border-radius:10px;padding:10px 18px;font:inherit;font-weight:650;
  cursor:pointer;background:var(--accent);color:#fff;font-size:14px}
button:disabled{opacity:.5;cursor:default}
button.ghost{background:transparent;color:var(--muted);border:1px solid var(--line);font-weight:500}
.hint{color:var(--muted);font-size:12.5px;margin-top:10px}
.ixrow{display:flex;align-items:center;gap:8px;margin-top:10px;flex-wrap:wrap}
.prog{margin-top:10px}
.ptrack{height:6px;border-radius:99px;background:var(--chip,rgba(127,127,127,.18));overflow:hidden}
.pbar{height:100%;width:0;border-radius:99px;background:var(--accent,#2563eb);
  transition:width .12s linear}
.ptxt{font-size:12px;color:var(--muted);margin-top:6px;font-variant-numeric:tabular-nums}
.ixstat{font-size:12.5px;color:var(--muted);line-height:1.7}
.ixstat code{background:var(--chip,rgba(127,127,127,.14));padding:2px 6px;
  border-radius:5px;font-size:12px;user-select:all}
.ixstat.on{color:#16a34a}
.ixstat.err{color:#dc2626}
.mbox{background:var(--chip);border:1px solid var(--line);border-radius:10px;
  padding:12px 14px;margin-top:12px}
.mhead{display:flex;align-items:baseline;gap:9px;flex-wrap:wrap}
.mname{font-weight:650;font-size:14.5px}
.mcost{color:var(--accent);font-size:12.5px;font-variant-numeric:tabular-nums;font-weight:600}
.mtag{color:var(--muted);font-size:12.5px}
.mdesc{color:var(--muted);font-size:13px;margin-top:6px;line-height:1.5}
.out{margin-top:24px}
.outhead{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:10px}
.meta{color:var(--muted);font-size:12.5px}
pre{background:var(--chip);border:1px solid var(--line);border-radius:12px;padding:16px;
  white-space:pre-wrap;word-wrap:break-word;margin:0;
  font:13.5px/1.62 ui-monospace,SFMono-Regular,Menlo,monospace}
.err{border-color:#e0684f;color:#e0684f}
.spin{display:inline-block;width:13px;height:13px;border:2px solid var(--line);
  border-top-color:#fff;border-radius:50%;animation:s .7s linear infinite;vertical-align:-2px}
@keyframes s{to{transform:rotate(360deg)}}
.hist{margin-top:30px}.hist h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;
  color:var(--muted);margin:0 0 10px;font-weight:700}
.hitem{background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:11px 13px;margin-bottom:8px;cursor:pointer}
.hitem:hover{border-color:var(--accent)}
.hq{font-size:13.5px}.hm{color:var(--muted);font-size:12px;margin-top:2px}
footer{color:var(--muted);font-size:12.5px;margin-top:34px;border-top:1px solid var(--line);padding-top:14px}
[hidden]{display:none!important}
.sty{margin-top:14px;border-top:1px solid var(--line);padding-top:12px}
.sgrp{display:flex;gap:6px 14px;flex-wrap:wrap;align-items:center;margin-top:8px;font-size:13.5px}
.slab{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.06em;
  font-weight:700;min-width:74px}
.sgrp label{display:inline-flex;gap:5px;align-items:center;cursor:pointer}
.sgrp label.off{opacity:.4;cursor:default}
.sgrp select{flex:0 1 auto;min-width:150px;padding:6px 10px}
.sgrp button{padding:6px 12px;font-size:13px}
.sdesc{color:var(--muted);font-size:12.5px;margin-top:6px;min-height:1.2em}
details.more{margin-top:10px}details.more summary{cursor:pointer;color:var(--muted);font-size:13px}
.fld{margin-top:8px}.fld span{display:block;font-size:12.5px;color:var(--muted);margin-bottom:3px}
.fld textarea{min-height:44px;font-size:13.5px;padding:8px 10px}
.guide{margin-top:12px;background:var(--chip);border:1px solid var(--line);border-radius:10px;
  padding:12px 14px;font-size:13.5px}
.ghead{font-size:12px;text-transform:uppercase;letter-spacing:.06em;font-weight:700;color:var(--muted)}
.gout{margin-top:6px;font-weight:600}
.guide ul{margin:6px 0 0;padding-left:18px}.guide li{margin-top:3px}
.apbox{margin:8px 0 4px;background:var(--chip);border:1px solid var(--line);border-radius:10px;
  padding:10px 12px;font-size:13px}.apbox ul{margin:6px 0 0;padding-left:18px}
.apbox li{margin-top:3px}.apbox.err{color:#b42318}.apbox .aphead{font-weight:600}
.apbox button{margin-top:8px}
.gwarn li{color:#d97706}.glen{color:var(--muted);font-size:12.5px;margin-top:6px}
.guide pre{margin-top:8px;max-height:320px;overflow:auto;font-size:12px}
.lint{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.chip{background:var(--chip);border:1px solid var(--line);border-radius:99px;padding:2px 10px;
  font-size:12px;color:var(--muted)}
.chip b{color:#d97706;font-weight:650}
.step{display:flex;align-items:center;gap:9px;font-weight:700;font-size:15.5px;margin-bottom:10px}
.snum{display:inline-grid;place-items:center;width:23px;height:23px;border-radius:50%;
  background:var(--accent);color:#fff;font-size:12.5px;flex:none}
.sopt{color:var(--muted);font-weight:400;font-size:12.5px}
.ixrow .ixstat{flex:1}
.usechip{display:inline-flex;align-items:center;gap:4px;background:var(--chip);border:1px solid var(--line);
  border-radius:99px;padding:4px 6px 4px 12px;font-size:13px;color:var(--muted)}
.usechip b{color:var(--ink);font-weight:600}
button.x{background:transparent;color:var(--muted);padding:0 6px;font-weight:500}
.intro{white-space:pre-wrap;font-size:13.5px;margin:2px 0 4px}
.cbox{margin-top:14px}
.chead{display:flex;justify-content:space-between;align-items:center;gap:10px;
  font-weight:650;font-size:13.5px;margin-bottom:6px}
.chead label{font-weight:400;color:var(--muted);font-size:12.5px;display:inline-flex;gap:5px;cursor:pointer}
.cwrap{position:relative}
.cbtn{position:absolute;top:8px;right:8px;opacity:0;transition:opacity .15s;padding:5px 11px;
  font-size:12px;background:var(--panel);color:var(--ink);border:1px solid var(--line);font-weight:600}
.cwrap:hover .cbtn,.cbtn:focus-visible{opacity:1}
@media (hover:none){.cbtn{opacity:1}}
.cbox.done pre{opacity:.45}
#mapbox pre{max-height:420px;overflow:auto}
</style></head><body><div class="wrap">
<header><span class="logo">✍️</span><div><h1>promptx</h1>
<p class="sub">Turns a vague request into an explicit work order · paste the result into your coding agent</p></div>
<button class="themebtn" id="tb">◑ Theme</button></header>
__BACKLINK__

<div class="card">
  <div class="step"><span class="snum">1</span>Project<span class="sopt">optional · indexing a folder lets the prompt name real files</span></div>
  <div class="row">
    <input type="text" id="dir" list="folders" placeholder="Project folder on the server, e.g. __ROOT0__/my-app">
    <datalist id="folders"></datalist>
    <button class="ghost" id="pick">Pick folder on this computer…</button>
    <input type="file" id="picker" webkitdirectory directory multiple hidden>
  </div>
  <div class="ixrow">
    <span class="ixstat" id="ixstat"></span>
    <button id="scan" hidden>Scan folder</button>
    <button id="refresh" hidden>Rescan folder</button>
  </div>
  <div class="prog" id="prog" hidden>
    <div class="ptrack"><div class="pbar" id="pbar"></div></div>
    <div class="ptxt" id="ptxt"></div>
  </div>
  <details class="more" id="mapd" hidden><summary>View project map</summary>
    <div class="sgrp"><button class="ghost" id="msum">Summary</button>
      <button class="ghost" id="mfull">Full map</button><span class="ixstat" id="mmeta"></span></div>
    <div id="mapbox"></div>
  </details>
</div>

<div class="card">
  <div class="step"><span class="snum">2</span>Request</div>
  <textarea id="q" placeholder="What do you want done?&#10;e.g. build out the gtm adapters package" autofocus></textarea>
  <div class="lint" id="qlint"></div>
  <div class="sty">
    <div class="sgrp"><span class="slab">Preset</span><select id="preset"></select>
      <button class="ghost" id="psave">Save as…</button>
      <button class="ghost" id="pdel" hidden>Delete</button>
      <button class="ghost" id="apgo" hidden title="Your local model reads the request and suggests a shape, add-ons, language and format. Only a suggestion: change anything, or undo.">Autopilot</button>
      <span class="ixstat err" id="pwarn" hidden></span></div>
    <div class="apbox" id="apbox" hidden></div>
    <div class="sgrp" id="shapes"><span class="slab">Shape</span></div>
    <div class="sdesc" id="shdesc"></div>
    <div class="sgrp" id="addons"><span class="slab">Add-ons</span></div>
    <div class="sgrp"><span class="slab">Language</span><select id="plain"></select>
      <span class="slab">Format</span><select id="fmt"></select>
      <label title="Also flag common prompt words like simple, fast, clean (promptx's own list)">
        <input type="checkbox" id="gvague"> flag general vague words</label></div>
    <details class="more" id="more"><summary>More: role, audience, exclude, examples, last failure</summary>
      <div id="fields"></div></details>
    <div class="guide" id="guide">
      <div class="ghead">What this combination does</div>
      <div class="gout" id="gout"></div>
      <ul class="geff" id="geff"></ul>
      <ul class="gwarn" id="gwarn"></ul>
      <div class="glen" id="glen"></div>
      <details class="more" id="gexact"><summary>Show the instructions sent to the model (without a project folder)</summary>
        <div class="hint">System prompt, then your message, exactly as sent when no project folder is set. With a folder, the file map is added to your message, and an indexed folder also swaps in the structural-map version of the base rules.</div>
        <pre id="gsys"></pre><pre id="gusr"></pre></details>
    </div>
  </div>
  <div class="row">
    <select id="model" title="The model that rewrites your request"></select>
    <span class="usechip" id="usechip" hidden>Using project: <b id="usename"></b>
      <button class="x" id="usex" title="Do not use a project folder for this prompt">✕</button></span>
    <button id="go">Expand prompt</button>
  </div>
  <div class="hint">⌘↵ / Ctrl↵ to expand · the model above rewrites your request; it is not the model you paste the result into</div>
  <div class="mbox" id="mbox"></div>
</div>

<div class="card out" id="out" hidden>
  <div class="step"><span class="snum">3</span>Result</div>
  <div class="outhead"><span class="meta" id="meta"></span>
    <button class="ghost" id="again">Try again</button></div>
  <div id="res"></div>
  <div class="lint" id="olint"></div>
</div>

<div class="hist" id="hist" hidden><h2>Earlier</h2><div id="hlist"></div></div>

<footer><b>promptx v__VERSION__</b> · <b>When to use it:</b> building or changing files, anywhere the agent needs a precise spec.
<b>When not to:</b> audits and code review, since promptx sees file names but not contents, so ask your agent directly for those.
Always read the expansion before running it; it commits confidently to one reading of an ambiguous request.</footer>

<script>
const $=i=>document.getElementById(i);
const MODELS=__MODELS__;
const ROOTS=__ROOTS__;
const tb=$('tb');
tb.onclick=()=>{const c=document.documentElement.getAttribute('data-theme');
  const n=c==='light'?'dark':'light';document.documentElement.setAttribute('data-theme',n);
  localStorage.setItem('px_theme',n)};
const st=localStorage.getItem('px_theme');if(st)document.documentElement.setAttribute('data-theme',st);

MODELS.forEach(m=>{const o=document.createElement('option');o.value=m[0];
  o.textContent=`${m[1]} · ${m[2]}`;$('model').appendChild(o)});
$('dir').value=localStorage.getItem('px_dir')||'';
/* a saved model may be gone if PROMPTX_MODELS_FILE changed the list */
const savedModel=localStorage.getItem('px_model');
$('model').value=MODELS.some(m=>m[0]===savedModel)?savedModel:MODELS[0][0];

/* ---- project folders and the structural index ---- */
let FOLDERS=[];
function fmtAge(ts){if(!ts)return'';const s=Math.floor(Date.now()/1000)-ts;
  if(s<90)return'just now';if(s<5400)return Math.round(s/60)+'m ago';
  if(s<172800)return Math.round(s/3600)+'h ago';return Math.round(s/86400)+'d ago'}
function curFolder(){return FOLDERS.find(f=>f.path===$('dir').value.trim())}
function esc(t){const d=document.createElement('div');d.textContent=t;return d.innerHTML}
/* Can THIS host read that path? Anything outside the project roots lives on
   another machine, so scanning has to happen there and be pushed here. */
function onThisHost(p){return ROOTS.some(r=>p===r||p.startsWith(r.replace(/\/+$/,'')+'/'))}
function pushHint(d){
  /* Only suggest the CLI when the key is a real absolute path. A folder-name
     key came from the browser picker, and `promptx -c promptx` would be wrong. */
  const cli=d.startsWith('/')
    ? ', or run <code>promptx -c '+esc(d)+' --scan --push</code> on that machine' : '';
  return 'click <b>Pick folder on this computer…</b> and pick it'+cli}
/* step 1 -> step 2 link: which folder the prompt will use, and the map viewer */
let mapFor='',mapSeq=0;
function drawUse(){
  const d=$('dir').value.trim(),f=curFolder();
  /* Fix my writing and Image prompt never use a project folder */
  $('usechip').hidden=!d||STY.standalone.includes(OPTS.shape);
  $('usename').textContent=d.replace(/\/+$/,'').split('/').pop()+
    (f&&f.indexed?' (indexed)':' (file names only)');
  $('mapd').hidden=!(f&&f.indexed);
  if(mapFor!==d){mapFor=d;mapSeq++;$('mapbox').innerHTML='';$('mmeta').textContent=''}}
async function loadMap(mode){
  const d=$('dir').value.trim(),my=++mapSeq;$('mmeta').textContent='loading…';$('mapbox').innerHTML='';
  try{const r=await (await fetch('/api/map',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({dir:d,mode})})).json();
    if(my!==mapSeq)return;   /* folder changed, rescanned or another map was asked for */
    if(r.error){$('mmeta').textContent=r.error;return}
    $('mmeta').textContent=(r.mode==='full'?'full map':'summary')+' · '+r.file_count+' files · '+
      r.text.length.toLocaleString()+' characters';
    $('mapbox').appendChild(codeBox(r.text))}
  catch(e){if(my===mapSeq)$('mmeta').textContent='map failed: '+e}}
function drawIx(){
  drawUse();
  const d=$('dir').value.trim(),f=curFolder(),s=$('ixstat');
  const scan=$('scan'),ref=$('refresh');
  $('pick').textContent='Pick folder on this computer…';
  if(!d){s.textContent='';s.className='ixstat';scan.hidden=true;ref.hidden=true;return}
  const here=onThisHost(d);
  const base=d.replace(/\/+$/,'').split('/').pop();
  if(f&&f.indexed){
    const age=Math.floor(Date.now()/1000)-f.scanned_at;
    const stale=age>1800;   /* 30 min: agents edit fast */
    if(here){
      s.textContent='indexed · '+f.file_count+' files · '+fmtAge(f.scanned_at);
      s.className='ixstat on';scan.hidden=true;ref.hidden=false}
    else{
      /* A pushed index. This host cannot rescan the laptop, and on plain HTTP
         the browser cannot re-read a folder without a user gesture either:
         so the one-click Rescan button below opens the native picker; picking
         the folder again is the whole interaction. */
      s.innerHTML='indexed from another machine · '+f.file_count+' files · '+
        fmtAge(f.scanned_at)+
        (stale?' <b>⚠ may be stale: if the agent edited files, rescan before expanding</b>':'');
      s.className=stale?'ixstat err':'ixstat on';scan.hidden=true;ref.hidden=true;
      $('pick').textContent='Rescan “'+base+'”…'}
    }
  else{
    if(here){
      s.textContent='not indexed: it can see file names only';
      s.className='ixstat';scan.hidden=false;ref.hidden=true}
    else{
      s.innerHTML='not on this NAS: '+pushHint(d);
      s.className='ixstat';scan.hidden=true;ref.hidden=true}}}
async function loadFolders(){
  try{const r=await fetch('/api/folders');FOLDERS=(await r.json()).folders||[]}
  catch(e){FOLDERS=[]}
  mapFor='';mapSeq++;   /* folders reload after every scan: drop any map shown or pending from before it */
  const dl=$('folders');dl.innerHTML='';
  FOLDERS.forEach(f=>{const o=document.createElement('option');o.value=f.path;
    if(f.indexed)o.label='indexed · '+f.file_count+' files';dl.appendChild(o)});
  drawIx()}
async function doScan(force){
  const d=$('dir').value.trim();
  if(!d){$('ixstat').textContent='pick a project folder first';
    $('ixstat').className='ixstat err';return}
  const b=force?$('refresh'):$('scan'),label=b.textContent;
  b.disabled=true;b.textContent='Reading…';
  $('ixstat').textContent='reading file structure…';$('ixstat').className='ixstat';
  try{
    const r=await fetch('/api/scan',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({dir:d,force:!!force})});
    const j=await r.json();
    if(j.error){$('ixstat').textContent=j.error;$('ixstat').className='ixstat err'}
    else{await loadFolders();
      $('ixstat').textContent='indexed '+j.file_count+' files in '+j.seconds+'s'+
        (j.reused?' ('+j.parsed+' read, '+j.reused+' unchanged)':'')+
        (j.truncated?' · truncated':'');
      $('ixstat').className='ixstat on'}}
  catch(e){$('ixstat').textContent='scan failed';$('ixstat').className='ixstat err'}
  b.disabled=false;b.textContent=label}
/* ---- scanning a folder on THIS computer ----
   The NAS cannot read your laptop, but the browser can. <input webkitdirectory>
   works on plain HTTP (unlike showDirectoryPicker, which needs a secure
   context), so the whole scan runs here and only the structural map is sent. */
const SKIP_DIRS=new Set(['.git','.hg','.svn','node_modules','__pycache__','.venv',
  'venv','env','dist','build','.next','target','.mypy_cache','.pytest_cache',
  '.ruff_cache','.tox','.eggs','site-packages','.idea','.vscode','coverage',
  '.nyc_output','vendor','.terraform','.gradle','Pods','DerivedData']);
const CODE_EXT=new Set(['.py','.js','.jsx','.ts','.tsx','.mjs','.cjs','.go','.rs',
  '.rb','.java','.kt','.swift','.c','.h','.cpp','.hpp','.cs','.php','.sh','.bash','.zsh']);
const DOC_EXT=new Set(['.md','.markdown','.rst','.txt','.adoc']);
const CONF_EXT=new Set(['.json','.yaml','.yml','.toml','.ini','.cfg','.env']);
const MAX_FILES=2000,MAX_BYTES=400000,MAX_ENTRIES=30,SKEL_BUDGET=16000000,ENC=new TextEncoder();

function extOf(p){const i=p.lastIndexOf('.');return i<0?'':p.slice(i).toLowerCase()}
function relOf(f){const p=f.webkitRelativePath||f.name;const i=p.indexOf('/');
  return i<0?p:p.slice(i+1)}
function skipRel(rel){return rel.split('/').some(s=>SKIP_DIRS.has(s)||s.startsWith('.'))}
function firstLine(t){for(const l of (t||'').split('\n')){const x=l.trim();
  if(x)return x.slice(0,160)}return ''}
function uniq(a,n){return [...new Set(a)].slice(0,n)}

/* skeleton:start
   Python files: the regex outline below is only a fallback. The browser also
   builds a SKELETON of each .py file and the server parses it with the same
   ast code the command line uses, so both produce the same map (issue #5).
   The skeleton keeps only what that parser reads: top-level imports, def and
   class names with argument NAMES (no defaults, annotations or bases), the
   first line of the module, top-level def and class docstrings, method
   names, top-level UPPERCASE names (never their values) and the last argument of
   sys.path calls.
   Every body becomes "...". Anything it cannot cut safely is left out.
   tests/test_browser_parity.py runs this code under node and checks that the
   server's map of the skeleton equals its map of the full file, and that
   bodies, values and defaults never appear in it. */

/* The string prefix (r, b, f, rb, ...) at the end of s, or ''. */
const PY_C='[\\p{L}\\p{Nl}\\p{Mn}\\p{Mc}\\p{Nd}\\p{Pc}\\u2118\\u212e\\u309b\\u309c\\u00b7\\u0387\\u1369-\\u1371\\u19da]';
const PY_ID='[\\p{L}\\p{Nl}_\\u2118\\u212e\\u309b\\u309c]'+PY_C+'*';
const PY_NAME=new RegExp('^'+PY_ID+'$','u');
const PY_END=new RegExp('^'+PY_C,'u');
function pyPrefix(s){const m=s.match(/(?:^|[^\p{L}\p{N}\p{M}_])([rRbBuUfF]{1,2})$/u);return m?m[1]:''}

/* End index of the string literal whose quote is at i. Handles f-strings,
   including Python 3.12 replacement fields that reuse the outer quote. */
function pyStrEnd(src,i,isF){
  const n=src.length,c=src[i],tri=src[i+1]===c&&src[i+2]===c;
  let j=i+(tri?3:1);
  while(j<n){const d=src[j];
    if(d==='\\'){j+=(isF&&(src[j+1]==='{'||src[j+1]==='}'))?1:2;continue}
    if(tri){if(d===c&&src[j+1]===c&&src[j+2]===c)return j+3}
    else{if(d===c)return j+1;if(d==='\n')return j}
    if(isF&&d==='{'){if(src[j+1]==='{'){j+=2;continue}j=pyFieldEnd(src,j+1);continue}
    j++}
  return n}
/* Index just past the "}" closing an f-string replacement field. */
function pyFieldEnd(src,j){
  const n=src.length;let depth=0,spec=false;
  while(j<n){const d=src[j];
    if(spec){
      if(d==='{'){j=pyFieldEnd(src,j+1);continue}
      if(d==='}')return j+1;
      j++;continue}
    if(d==='#'){while(j<n&&src[j]!=='\n')j++;continue}
    if(d==='"'||d==="'"){j=pyStrEnd(src,j,/[fF]/.test(pyPrefix(src.slice(Math.max(0,j-3),j))));continue}
    if(d==='('||d==='['||d==='{')depth++;
    else if(d===')'||d===']')depth--;
    else if(d==='}'){if(depth===0)return j+1;depth--}
    else if(d===':'&&depth===0)spec=true;
    else if(d==='!'&&depth===0&&src[j+1]!=='=')spec=true;
    j++}
  return n}

function pyLines(src){
  src=src.replace(/\r\n?/g,'\n');
  const L=[],n=src.length;let i=0,depth=0,cur=null;
  while(i<n){
    if(!cur){
      let j=i,ind=0;
      while(j<n&&(src[j]===' '||src[j]==='\t'||src[j]==='\f')){ind=src[j]==='\f'?0:ind+1;j++}
      if(j>=n)break;
      if(src[j]==='\n'){i=j+1;continue}
      if(src[j]==='#'){while(j<n&&src[j]!=='\n')j++;i=j;continue}
      cur={ind:ind,text:'',strs:[],sm:new Map(),c0:[],e0:[],s0:[]};i=j;depth=0}
    const c=src[i];
    if(c==='#'){while(i<n&&src[i]!=='\n')i++;continue}
    if(c==='\\'&&src[i+1]==='\n'){cur.text+=' ';i+=2;continue}
    if(c==='\n'){i++;if(depth>0){cur.text+='\n';continue}L.push(cur);cur=null;continue}
    if(c==='"'||c==="'"){
      const pre=pyPrefix(cur.text);
      const j=pyStrEnd(src,i,/[fF]/.test(pre));
      const tok={s:cur.text.length,e:cur.text.length+(j-i),pre:pre};
      cur.strs.push(tok);cur.sm.set(tok.s,tok);
      cur.text+=src.slice(i,j);i=j;continue}
    if(c==='('||c==='['||c==='{')depth++;
    else if(c===')'||c===']'||c==='}')depth=Math.max(0,depth-1);
    else if(depth===0){
      if(c===':')cur.c0.push(cur.text.length);
      else if(c===';')cur.s0.push(cur.text.length);
      else if(c==='='&&src[i+1]!=='='&&!'=!<>+-*/%&|^@:'.includes(src[i-1]||''))
        cur.e0.push(cur.text.length)}
    cur.text+=c;i++}
  if(cur)L.push(cur);
  return L}

/* The docstring if text[a,b) is one plain (or r/u) string and nothing else,
   reduced to a safe prefix of its first line: up to the first character
   whose meaning Python and JS could disagree on (a backslash, tab, control
   or special line-break character) and at most the 160 characters the map
   keeps. Python shows that prefix unchanged, so the upload is never more
   than the map; an unusual first line can only make the summary shorter.
   Leading blank lines and line continuations before the text are kept. */
const PY_UNSAFE=/[\\\t\n\x00-\x1f\x7f-\x9f\u2028\u2029\ufeff]/;
function pyDoc(ln,a,b){
  const t=ln.text;
  while(a<b&&/\s/.test(t[a]))a++;
  while(b>a&&/\s/.test(t[b-1]))b--;
  const tk=ln.strs.find(x=>x.e===b&&x.s-x.pre.length===a);
  if(!tk||!/^[rRuU]?$/.test(tk.pre))return '';
  const q=t[tk.s],len=tk.e-tk.s;
  const tri=len>=6&&t[tk.s+1]===q&&t[tk.s+2]===q;
  const inner=tri?t.slice(tk.s+3,tk.e-3):t.slice(tk.s+1,tk.e-1),raw=/[rR]/.test(tk.pre);
  let p=0;
  for(;;){
    if(p<inner.length&&' \t\n'.includes(inner[p])){p++;continue}
    if(!raw&&inner[p]==='\\'&&inner[p+1]==='\n'){p+=2;continue}
    break}
  let e=p;
  while(e<inner.length&&e-p<400&&!PY_UNSAFE.test(inner[e]))e++;
  let c=inner.slice(p,e);
  if(!c.trim())return '';
  if(c.length>160){let x=160;while(x<c.length&&c[x]===' ')x++;c=c.slice(0,Math.min(c.length,x+1))}
  const kept=inner.slice(0,p)+c;
  for(const Q of [q,q==='"'?"'":'"']){
    const Q3=Q+Q+Q;
    if(!kept.endsWith(Q)&&!kept.includes(Q3))return tk.pre+Q3+kept+Q3}
  return ''}

function pyParts(ln){
  const out=[];let a=0;
  for(const p of ln.s0){out.push([a,p]);a=p+1}
  out.push([a,ln.text.length]);return out}

/* Walk text from i, skipping string tokens; returns the index of the bracket
   that closes the one at i, or -1. */
function pyClose(ln,i){
  const t=ln.text;let d=0;
  for(let j=i;j<t.length;j++){
    const tk=ln.sm.get(j);if(tk){j=tk.e-1;continue}
    const c=t[j];
    if(c==='('||c==='['||c==='{')d++;
    else if(c===')'||c===']'||c==='}'){d--;if(d===0)return j}}
  return -1}


/* "def name(a, b, *args, **kw):" with argument NAMES only: no defaults,
   annotations or return type, which the map does not show. '' if odd. */
function pyDefHead(ln){
  const t=ln.text,m=t.match(new RegExp('^(async\\s+)?def\\s+('+PY_ID+')\\s*','u'));
  if(!m)return '';
  let i=m[0].length;
  if(t[i]==='['){const e=pyClose(ln,i);if(e<0)return '';i=e+1;while(/\s/.test(t[i]||''))i++}
  if(t[i]!=='(')return '';
  const end=pyClose(ln,i);if(end<0)return '';
  const params=[];let seg='',depth=0,skip=false,lam=0;
  const flush=()=>{const p=seg.trim();if(p)params.push(p);seg='';skip=false;lam=0};
  for(let j=i+1;j<end;j++){
    const tk=ln.sm.get(j);
    if(tk){if(!skip)return '';j=tk.e-1;continue}
    const c=t[j];
    if(c==='('||c==='['||c==='{'){depth++;continue}
    if(c===')'||c===']'||c==='}'){depth--;continue}
    if(depth>0)continue;
    if(skip){
      if(!PY_END.test(t[j-1]||'')&&t.startsWith('lambda',j)&&!PY_END.test(t[j+6]||'')){lam++;j+=5;continue}
      if(c===':'&&lam>0){lam--;continue}
      if(c===','&&lam===0)flush();
      continue}
    if(c===','){flush();continue}
    if(c==='='||c===':'){skip=true;continue}
    seg+=c}
  flush();
  for(const p of params)
    if(!(p==='*'||p==='/'||new RegExp('^\\*{0,2}'+PY_ID+'$','u').test(p.replace(/\s+/g,''))))return '';
  return (m[1]?'async ':'')+'def '+m[2]+'('+params.map(p=>p.replace(/\s+/g,'')).join(', ')+'):'}

function pyClassHead(ln){
  const m=ln.text.match(new RegExp('^class\\s+('+PY_ID+')\\s*[([:]','u'));
  return m?'class '+m[1]+':':''}

/* sys.path.insert(...) / .append(...) as one whole call and nothing else. */
function pySysPath(ln,a,b){
  const t=ln.text;
  while(a<b&&/\s/.test(t[a]))a++;
  while(b>a&&/\s/.test(t[b-1]))b--;
  const m=t.slice(a,b).match(new RegExp('^'+PY_ID+'(?:\\s*\\.\\s*'+PY_ID+')*\\s*\\.\\s*path\\s*\\.\\s*(?:insert|append)\\s*\\(','u'));
  if(!m)return '';
  const open=a+m[0].length-1;
  if(pyClose(ln,open)!==b-1)return '';
  const segs=[];let s0=open+1,d=0;
  for(let j=open+1;j<b-1;j++){
    const tk=ln.sm.get(j);if(tk){j=tk.e-1;continue}
    const c=t[j];
    if(c==='('||c==='['||c==='{')d++;
    else if(c===')'||c===']'||c==='}')d--;
    else if(c===','&&d===0){segs.push([s0,j]);s0=j+1}}
  segs.push([s0,b-1]);
  const keyword=([x,y])=>{let dd=0;
    for(let j=x;j<y;j++){const tk=ln.sm.get(j);if(tk){j=tk.e-1;continue}
      const c=t[j];
      if('([{'.includes(c))dd++;else if(')]}'.includes(c))dd--;
      else if(c==='='&&dd===0&&t[j+1]!=='='&&!'=!<>:'.includes(t[j-1]))return true}
    return /^\s*\*\*/.test(t.slice(x,y))};
  const pos=segs.filter(([x,y])=>t.slice(x,y).trim()&&!keyword([x,y]));
  const last=pos.length?t.slice(...pos[pos.length-1]).trim():'';
  if(last.length>400)return '';
  return m[0]+last+')'}

const PY_IMPORT=/^(?:import|from)(?![\p{L}\p{N}_])[\p{L}\p{N}_.\s,()*]*$/u;
function pyUpper(x){x=x.normalize('NFKC');return x.toUpperCase()===x&&x.toLowerCase()!==x}

function pySkeleton(src){
  const L=pyLines(src),out=[];let first=true;
  for(let k=0;k<L.length;k++){
    const ln=L[k];
    if(ln.ind>0)continue;
    const t=ln.text,head=t.match(/^(?:async\s+def|def|class)(?![\p{L}\p{N}\p{M}\p{Pc}])/u);
    if(head){
      let m=k+1;const body=[];
      while(m<L.length&&L[m].ind>0)body.push(L[m++]);
      k=m-1;first=false;
      const isClass=head[0]==='class';
      const h=isClass?pyClassHead(ln):pyDefHead(ln);
      const c=ln.c0.length?ln.c0[0]:-1;
      if(!h||c<0)continue;
      out.push(h);
      let doc='';
      if(body.length)doc=pyDoc(body[0],...pyParts(body[0])[0]);
      else{const r=pyLines(t.slice(c+1))[0];if(r)doc=pyDoc(r,...pyParts(r)[0])}
      if(doc)out.push('    '+doc);
      if(isClass&&body.length){
        const bi=body[0].ind;
        for(const b of body){
          if(b.ind!==bi||!/^(?:async\s+def|def)(?![\p{L}\p{N}\p{M}\p{Pc}])/u.test(b.text))continue;
          const bh=pyDefHead(b);if(bh)out.push('    '+bh+' ...')}}
      out.push('    ...');continue}
    /* "if x: A = 1; import y" is a one-line block: nothing in it is top level */
    if(/^(?:if|elif|else|for|while|try|except|finally|with|async)(?![\p{L}\p{N}\p{M}\p{Pc}])/u.test(t)||
       (/^(?:match|case)(?![\p{L}\p{N}\p{M}\p{Pc}])/u.test(t)&&ln.c0.length&&!(ln.e0.length&&ln.e0[0]<ln.c0[0]))){
      first=false;continue}
    let ei=0;
    for(const [a,b] of pyParts(ln)){
      const s=t.slice(a,b).trim();if(!s)continue;
      if(first){first=false;const d=pyDoc(ln,a,b);if(d){out.push(d);continue}}
      if(/^(?:import|from)(?![\p{L}\p{N}\p{M}\p{Pc}])/u.test(s)){if(PY_IMPORT.test(s))out.push(s);continue}
      while(ei<ln.e0.length&&ln.e0[ei]<a)ei++;
      const eq=[];for(let x=ei;x<ln.e0.length&&ln.e0[x]<b;x++)eq.push(ln.e0[x]);
      if(eq.length){
        const names=[];let p0=a;
        for(const p of eq){let g=t.slice(p0,p).trim();
          for(let r=0;r<20&&/^\(.*\)$/s.test(g);r++)g=g.slice(1,-1).trim();
          if(PY_NAME.test(g)&&pyUpper(g))names.push(g);p0=p+1}
        if(names.length)out.push(names.map(x=>x+' = ').join('')+'...');
        continue}
      const sp=pySysPath(ln,a,b);if(sp)out.push(sp)}
    first=false}
  return out.join('\n')+'\n'}
/* skeleton:end */

/* The server side uses Python's ast, so it is immune to prose. Here we only
   have regex, and without this stripping we harvest "imports" and "classes"
   out of docstrings: a prompt containing the line "import them." really did
   show up as a dependency. Strip strings and comments before matching.
   \x22 is a double quote; literal ones would close the Python raw string. */
function stripPy(src){
  return src.replace(/[rubf]{0,2}\x22\x22\x22[\s\S]*?\x22\x22\x22/g,'""')
            .replace(/[rubf]{0,2}'''[\s\S]*?'''/g,"''")
            .replace(/#[^\n]*/g,'')}
function stripJs(src){
  return src.replace(/\/\*[\s\S]*?\*\//g,'')
            .replace(/^[ \t]*\/\/[^\n]*/gm,'')}

function pyOutline(src){
  const d=src.match(/^\s*(?:\x22\x22\x22|''')([\s\S]{0,400}?)(?:\x22\x22\x22|''')/);
  const doc=d?firstLine(d[1]):'';
  const code=stripPy(src);
  const imports=[],defs=[];
  /* [ \t]* not \s*, because \s matches newlines, so a greedy ^(\s*) can start at an
     earlier blank line and swallow them, making every top-level def look
     indented (and therefore like a method). */
  for(const m of code.matchAll(/^[ \t]*import\s+([\w.]+)/gm))
    imports.push(m[1].replace(/\.+$/,''));
  for(const m of code.matchAll(/^[ \t]*from\s+([\w.]+)\s+import\s/gm))imports.push(m[1]);
  for(const m of code.matchAll(/^([ \t]*)(?:async\s+)?def\s+(\w+\s*\([^)]{0,140}\))/gm))
    /* names only: this outline is uploaded too, and a regex cannot tell a
       default value or a string from an argument name */
    defs.push((m[1].length?'    .':'def ')+m[2].match(/^\w+/)[0]+'(...)');
  for(const m of code.matchAll(/^[ \t]*class\s+(\w+)/gm))defs.push('class '+m[1]);
  for(const m of code.matchAll(/^([A-Z][A-Z0-9_]{2,})\s*=/gm))defs.push(m[1]+' = ...');
  for(const m of code.matchAll(/^sys\.path\.(insert|append)\(([^)\n]{0,90})/gm))
    defs.push('sys.path.'+m[1]+'('+m[2]+')  # imports below resolve relative to this');
  return {imports:uniq(imports,20),defs:defs.slice(0,MAX_ENTRIES),doc:doc}}

/* What a browser scan uploads for one .py file. The fallback outline is the
   regex outline of the SKELETON, never of the source: the skeleton holds only
   safe text, while regex over real source picks up default values, strings
   and body code. If no skeleton can be built, the outline is empty. */
function pyUpload(text){
  let skel=null;
  try{skel=pySkeleton(text)}catch(err){}
  return {skel:skel,outline:skel===null?{imports:[],defs:[],doc:''}:pyOutline(skel)}}

function jsOutline(src){
  const code=stripJs(src);
  const imports=[],defs=[];
  for(const m of code.matchAll(/(?:from|require\()\s*['"]([^'"]+)['"]/g))imports.push(m[1]);
  for(const m of code.matchAll(/^[ \t]*(?:export\s+)?(?:async\s+)?function\s+(\w+\s*\([^)]{0,140}\))/gm))
    defs.push('function '+m[1].replace(/\s+/g,' '));
  for(const m of code.matchAll(/^[ \t]*(?:export\s+)?class\s+(\w+)/gm))defs.push('class '+m[1]);
  for(const m of code.matchAll(/^[ \t]*(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s*)?\(/gm))
    defs.push('const '+m[1]+'(...)');
  return {imports:uniq(imports,20),defs:defs.slice(0,MAX_ENTRIES),doc:''}}

function mdOutline(src){
  const heads=[];
  for(const m of src.matchAll(/^(#{1,4})\s+(.+)$/gm))
    heads.push('  '.repeat(m[1].length-1)+m[1]+' '+m[2].trim());
  const body=src.replace(/^#{1,4}\s+.+$/gm,'').trim();
  return {imports:[],defs:heads.slice(0,MAX_ENTRIES),doc:firstLine(body),
          words:body.split(/\s+/).length}}

function confOutline(src,ext){
  let keys=[];
  if(ext==='.json'){try{const o=JSON.parse(src);
    if(o&&typeof o==='object'&&!Array.isArray(o))keys=Object.keys(o)}catch(e){}}
  else{for(const m of src.matchAll(/^([A-Za-z_][\w.-]*)\s*[:=]/gm))keys.push(m[1])}
  /* key NAMES only; values are where secrets live */
  return {imports:[],defs:uniq(keys,MAX_ENTRIES),doc:''}}

function outlineFor(rel,src){
  const e=extOf(rel);
  if(e==='.py')return pyOutline(src);
  if(['.js','.jsx','.ts','.tsx','.mjs','.cjs'].includes(e))return jsOutline(src);
  if(DOC_EXT.has(e))return mdOutline(src);
  if(CONF_EXT.has(e))return confOutline(src,e);
  if(CODE_EXT.has(e)){const defs=[];
    for(const m of src.matchAll(/^\s*(?:pub\s+|public\s+|static\s+|export\s+)*(?:func|fn|class|struct|interface|type|impl)\s+(\w[\w<>, ]{0,80})/gm))
      defs.push(m[1].trim());
    return {imports:[],defs:defs.slice(0,MAX_ENTRIES),doc:''}}
  return null}

function showProg(done,total,label){
  $('prog').hidden=false;
  const pct=total?Math.round(done/total*100):0;
  $('pbar').style.width=pct+'%';
  $('ptxt').textContent=label||(done+' / '+total+' files  ·  '+pct+'%')}

async function scanLocal(fileList){
  const all=[...fileList];
  if(!all.length)return;

  /* The browser gives the folder NAME but never its absolute path; that is a
     deliberate privacy boundary, not something to work around. So never demand
     the full path: if the box already holds one whose last segment matches what
     was picked, keep it (it will line up with `promptx -c <path>` on the CLI).
     Otherwise just key the index by folder name and fill the box in, so picking
     a folder is all it ever takes. */
  const picked=all[0].webkitRelativePath.split('/')[0];
  const typed=$('dir').value.trim();
  const typedBase=typed.replace(/\/+$/,'').split('/').pop();
  const root=(typed && typedBase===picked) ? typed : picked;
  if(root!==typed)$('dir').value=root;

  const keep=[];
  for(const f of all){
    const rel=relOf(f);
    if(!rel||skipRel(rel))continue;
    keep.push({f,rel});
    if(keep.length>=MAX_FILES)break}

  showProg(0,keep.length,'reading '+keep.length+' files (of '+all.length+' in the folder)…');
  const files={};let parsed=0,skelBytes=0,skelFailed=0;
  for(let i=0;i<keep.length;i++){
    const {f,rel}=keep[i];
    const e={size:f.size,mtime:Math.floor(f.lastModified/1000)};
    const ext=extOf(rel);
    if(f.size<=MAX_BYTES&&(CODE_EXT.has(ext)||DOC_EXT.has(ext)||CONF_EXT.has(ext))){
      try{const text=await f.text();
        if(ext==='.py'){
          /* the server parses the skeleton with ast; the outline beside it is
             the fallback, and is built from the skeleton too (see pyUpload) */
          const u=pyUpload(text);
          Object.assign(e,u.outline);parsed++;
          if(u.skel===null)skelFailed++;
          else{
            /* bytes as sent: UTF-8 plus one escape byte per newline, quote or backslash */
            const sz=ENC.encode(u.skel).length+(u.skel.match(/[\n"\\]/g)||[]).length;
            if(skelBytes+sz<=SKEL_BUDGET){e.skel=u.skel;skelBytes+=sz}}}
        else{const o=outlineFor(rel,text);if(o){Object.assign(e,o);parsed++}}}
      catch(err){}}
    files[rel]=e;
    if(i%8===0||i===keep.length-1){showProg(i+1,keep.length);
      await new Promise(r=>setTimeout(r,0))}}

  showProg(keep.length,keep.length,'uploading map…');
  const payload={root:root,scanned_at:Math.floor(Date.now()/1000),
    file_count:Object.keys(files).length,parsed:parsed,reused:0,
    truncated:keep.length>=MAX_FILES,files:files};
  try{
    const r=await fetch('/api/index',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const j=await r.json();
    if(j.error){$('ixstat').textContent=j.error;$('ixstat').className='ixstat err'}
    else{await loadFolders();
      $('ixstat').textContent='indexed '+j.file_count+' files ('+parsed+
        ' read for structure, '+(j.exact||0)+' Python files parsed exactly'+
        (skelFailed?', '+skelFailed+' by pattern only':'')+'): ready to use';
      $('ixstat').className='ixstat on'}}
  catch(err){$('ixstat').textContent='upload failed: '+err;
    $('ixstat').className='ixstat err'}
  setTimeout(()=>{$('prog').hidden=true},1200)}

$('pick').onclick=()=>$('picker').click();
$('picker').onchange=e=>{scanLocal(e.target.files);e.target.value=''};

$('scan').onclick=()=>doScan(false);
$('refresh').onclick=()=>doScan(false);
$('dir').addEventListener('input',drawIx);
$('dir').addEventListener('change',drawIx);
loadFolders();

function drawModel(){
  const m=MODELS.find(x=>x[0]===$('model').value)||MODELS[0];
  $('mbox').innerHTML=`<div class="mhead"><span class="mname"></span>
    <span class="mcost"></span><span class="mtag"></span></div><div class="mdesc"></div>`;
  $('mbox').querySelector('.mname').textContent=m[1];
  $('mbox').querySelector('.mcost').textContent=m[2];
  $('mbox').querySelector('.mtag').textContent='· '+m[3];
  $('mbox').querySelector('.mdesc').textContent=m[4];   /* plain text: a models file is data, not markup */
}
$('model').onchange=()=>{localStorage.setItem('px_model',$('model').value);drawModel()};
drawModel();

/* ---- output styles, presets and the vague-word lint (0.4.0) ---- */
const STY=__STYLES__;
const AUTOPILOT=__AUTOPILOT__;
const SHAPE_LABEL=Object.fromEntries(STY.shapes.map(s=>[s[0],s[1]]));
function optsFrom(o){return Object.assign({},STY.defaults,o||{},
  {addons:[...((o&&o.addons)||[])]})}
let OPTS=optsFrom(JSON.parse(localStorage.getItem('px_opts')||'null'));
function addSel(sel,items,val){sel.innerHTML='';items.forEach(i=>{const o=document.createElement('option');
  o.value=i[0];o.textContent=i[1];sel.appendChild(o)});sel.value=val}
function buildStyles(){
  STY.shapes.forEach(s=>{const l=document.createElement('label');l.title=s[2];
    l.innerHTML='<input type="radio" name="shape">';l.firstChild.value=s[0];
    l.append(' '+s[1]);$('shapes').appendChild(l);
    if(s[0]==='stages'){const m=document.createElement('label');m.id='smwrap';
      m.title='Tighter limits for a ~2B model such as MiniCPM5';
      m.innerHTML='<input type="checkbox" id="small"> small model';$('shapes').appendChild(m)}});
  STY.addons.forEach(a=>{const l=document.createElement('label');l.title=a[2];l.dataset.shapes=a[3].join(',');
    l.innerHTML='<input type="checkbox" class="addon">';l.firstChild.value=a[0];
    l.append(' '+a[1]);$('addons').appendChild(l)});
  addSel($('plain'),STY.plain,'off');addSel($('fmt'),STY.formats,'markdown');
  STY.fields.forEach(f=>{const d=document.createElement('label');d.className='fld';
    d.innerHTML='<span></span><textarea class="xf"></textarea>';d.children[0].textContent=f[1];
    d.children[1].dataset.k=f[0];d.children[1].placeholder=f[2];$('fields').appendChild(d)});
  /* #preset has its own handler: picking a preset is not a manual edit */
  document.querySelectorAll('.sty input,.sty select:not(#preset),.sty textarea').forEach(el=>{
    el.addEventListener('change',readOpts);if(el.tagName==='TEXTAREA')el.addEventListener('input',readOpts)})}
function drawStyles(){
  document.querySelectorAll('input[name=shape]').forEach(r=>r.checked=r.value===OPTS.shape);
  const sh=STY.shapes.find(s=>s[0]===OPTS.shape);$('shdesc').textContent=sh?sh[2]:'';
  $('smwrap').hidden=OPTS.shape!=='stages';$('small').checked=!!OPTS.small_model;
  document.querySelectorAll('#addons label').forEach(l=>{const ok=l.dataset.shapes.split(',').includes(OPTS.shape);
    const cb=l.firstChild;cb.disabled=!ok;l.className=ok?'':'off';cb.checked=ok&&OPTS.addons.includes(cb.value)});
  const alone=STY.standalone.includes(OPTS.shape);
  $('plain').value=OPTS.plain;$('plain').disabled=alone;
  $('fmt').value=OPTS.format;$('fmt').disabled=alone;$('gvague').checked=OPTS.general_vague!==false;
  /* only assign when different, so typing mid-text does not move the caret */
  document.querySelectorAll('.xf').forEach(t=>{const v=OPTS[t.dataset.k]||'';if(t.value!==v)t.value=v;
    t.disabled=OPTS.shape==='fix_writing'||(OPTS.shape==='image'&&t.dataset.k==='role')});
  if(STY.fields.some(f=>OPTS[f[0]]))$('more').open=true;
  drawUse()}
function readOpts(){
  const r=document.querySelector('input[name=shape]:checked');
  const shape=r?r.value:'work_order';
  /* filter against the NEWLY chosen shape, not the checkboxes' old disabled state */
  const fits=v=>(STY.addons.find(a=>a[0]===v)||[,,,[]])[3].includes(shape);
  const o={shape,small_model:$('small').checked,
    addons:[...document.querySelectorAll('.addon')].filter(c=>c.checked&&fits(c.value)).map(c=>c.value),
    plain:$('plain').value,format:$('fmt').value,general_vague:$('gvague').checked};
  document.querySelectorAll('.xf').forEach(t=>o[t.dataset.k]=t.value);
  setOpts(o)}
/* Any manual change means the settings no longer match the chosen preset. */
function setOpts(o){OPTS=optsFrom(o);localStorage.setItem('px_opts',JSON.stringify(OPTS));
  $('preset').value='';drawStyles();$('pdel').hidden=true;lintInput()}
function styleTag(o){o=o||{};const bits=[SHAPE_LABEL[o.shape]||'Work order'];
  if(o.small_model)bits.push('small model');(o.addons||[]).forEach(a=>{const x=STY.addons.find(y=>y[0]===a);
    if(x)bits.push(x[1])});if(o.plain&&o.plain!=='off')bits.push('plain: '+o.plain);
  if(o.format&&o.format!=='markdown')bits.push(o.format);return bits.join(' + ')}

let PRESETS={builtin:[],user:[]};
async function loadPresets(sel){
  try{PRESETS=await (await fetch('/api/presets')).json()}
  catch(e){PRESETS={builtin:[],user:[],warning:'could not load presets: '+e}}
  $('pwarn').textContent=PRESETS.warning||'';$('pwarn').hidden=!PRESETS.warning;
  const p=$('preset');p.innerHTML='<option value="">(none)</option>';
  [['Built-in','builtin'],['Saved on the NAS','user']].forEach(([lab,k])=>{
    if(!(PRESETS[k]||[]).length)return;const g=document.createElement('optgroup');g.label=lab;
    PRESETS[k].forEach(x=>{const o=document.createElement('option');o.value=k+':'+x.name;
      o.textContent=x.name+(x.version?'  (v'+x.version+')':'');g.appendChild(o)});p.appendChild(g)});
  p.value=sel||'';$('pdel').hidden=!(p.value||'').startsWith('user:')}
/* ---- Autopilot: the local model suggests settings; the user decides ---- */
let AP_PREV=null;
$('apgo').hidden=!AUTOPILOT;
function apMsg(text,err){const b=$('apbox');b.hidden=false;b.className='apbox'+(err?' err':'');
  b.textContent=text}
$('apgo').onclick=async()=>{
  const req=$('q').value.trim();if(!req){apMsg('Type your request first.',true);return}
  const b=$('apgo');b.disabled=true;b.textContent='Autopilot…';apMsg('Asking the local model…');
  try{const j=await (await fetch('/api/autopilot',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({request:req,dir:$('dir').value.trim()})})).json();
    if(j.error){apMsg(j.error,true);return}
    /* Undo restores only what Autopilot set, so text typed in More since then
       survives; a second run keeps the settings from before the first one. */
    const AP_KEYS=['shape','small_model','addons','plain','format'];
    if(!AP_PREV||$('apbox').hidden){AP_PREV={};AP_KEYS.forEach(k=>AP_PREV[k]=JSON.parse(JSON.stringify(OPTS[k])))}
    setOpts(Object.assign({},OPTS,j.opts));
    const box=$('apbox');box.hidden=false;box.className='apbox';box.textContent='';
    const h=document.createElement('div');h.className='aphead';
    h.textContent='Autopilot suggestion ('+j.model+', '+j.seconds+'s). Only a suggestion: change anything, or undo.';
    box.appendChild(h);const ul=document.createElement('ul');
    const li=t=>{const x=document.createElement('li');x.textContent=t;ul.appendChild(x)};
    li((SHAPE_LABEL[j.opts.shape]||j.opts.shape)+(j.opts.small_model?' (small model)':'')+
       (j.why.shape?': '+j.why.shape:''));
    j.opts.addons.forEach(a=>{const x=STY.addons.find(y=>y[0]===a);
      li('Add-on '+(x?x[1]:a)+(j.why.addons[a]?': '+j.why.addons[a]:''))});
    if(!j.opts.addons.length)li('No add-ons');
    const pl=STY.plain.find(y=>y[0]===j.opts.plain),fm=STY.formats.find(y=>y[0]===j.opts.format);
    li('Language: '+(pl?pl[1]:j.opts.plain)+(j.why.plain?': '+j.why.plain:''));
    li('Format: '+(fm?fm[1]:j.opts.format)+(j.why.format?': '+j.why.format:''));
    if(j.dropped.length)li('Ignored (not available for this shape, or unknown): '+j.dropped.join(', '));
    box.appendChild(ul);
    const u=document.createElement('button');u.className='ghost';u.textContent='Undo';
    u.onclick=()=>{if(AP_PREV)setOpts(Object.assign({},OPTS,AP_PREV));AP_PREV=null;box.hidden=true};
    box.appendChild(u)}
  catch(e){apMsg('Autopilot failed: '+e+'. Your settings are unchanged.',true)}
  finally{b.disabled=false;b.textContent='Autopilot'}};

$('preset').onchange=()=>{const v=$('preset').value;if(!v){$('pdel').hidden=true;return}
  const [k,...n]=v.split(':');const x=(PRESETS[k]||[]).find(y=>y.name===n.join(':'));
  if(x){OPTS=optsFrom(x.opts);localStorage.setItem('px_opts',JSON.stringify(OPTS));drawStyles();lintInput()}
  $('pdel').hidden=k!=='user'};
$('psave').onclick=async()=>{const name=(prompt('Save the current settings as a preset on the NAS. Name:')||'').trim();
  if(!name)return;
  if((PRESETS.user||[]).some(x=>x.name===name)&&
     !confirm('A saved preset named "'+name+'" already exists. Replace it?'))return;
  const r=await (await fetch('/api/presets',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({action:'save',name,opts:OPTS})})).json();
  if(r.error){alert(r.error);return}await loadPresets('user:'+name)};
$('pdel').onclick=async()=>{const v=$('preset').value;if(!v.startsWith('user:'))return;const name=v.slice(5);
  if(!confirm('Delete the preset "'+name+'"? A copy of the previous preset file is kept on the NAS.'))return;
  const r=await (await fetch('/api/presets',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({action:'delete',name})})).json();if(r.error){alert(r.error);return}await loadPresets('')};

function drawLint(el,items){el.innerHTML='';(items||[]).forEach(f=>{const c=document.createElement('span');
  c.className='chip';c.title=f.rule+' · source: '+f.source;
  c.innerHTML='<b></b> <i></i>';c.children[0].textContent=f.term+(f.count>1?' ×'+f.count:'');
  c.children[1].textContent=f.hint;c.children[1].style.fontStyle='normal';el.appendChild(c)})}
/* the guide follows every option change; the exact-text view also follows typing */
function fillList(el,items){el.innerHTML='';(items||[]).forEach(t=>{const li=document.createElement('li');
  li.textContent=t;el.appendChild(li)});el.hidden=!(items||[]).length}
let guideT=0,guideSeq=0;
function drawGuide(){clearTimeout(guideT);guideT=setTimeout(async()=>{const my=++guideSeq;
  try{const r=await (await fetch('/api/guide',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({opts:OPTS,request:$('q').value.trim()||'(your request goes here)'})})).json();
    if(my!==guideSeq)return;  /* a newer request is in flight; drop this stale answer */
    $('gout').textContent='Output: '+r.guide.output;fillList($('geff'),r.guide.effects);
    fillList($('gwarn'),r.guide.warnings);$('glen').textContent=r.guide.length;
    $('gsys').textContent=r.system;$('gusr').textContent=r.user}
  catch(e){$('gout').textContent='guide unavailable: '+e}},250)}
let lintT=0;
function lintInput(){drawGuide();clearTimeout(lintT);lintT=setTimeout(async()=>{const t=$('q').value.trim();
  if(!t){drawLint($('qlint'),[]);return}
  try{const r=await (await fetch('/api/lint',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({text:t,opts:OPTS,kind:'input'})})).json();drawLint($('qlint'),r.lint)}catch(e){}},600)}
$('q').addEventListener('input',lintInput);
buildStyles();drawStyles();loadPresets('');lintInput();

let hist=JSON.parse(localStorage.getItem('px_hist')||'[]');
function drawHist(){if(!hist.length){$('hist').hidden=true;return}
  $('hist').hidden=false;$('hlist').innerHTML='';
  hist.slice(0,6).forEach(h=>{const d=document.createElement('div');d.className='hitem';
    d.innerHTML='<div class="hq"></div><div class="hm"></div>';
    d.children[0].textContent=h.q;
    d.children[1].textContent=h.model+(h.opts?' · '+styleTag(h.opts):'')+(h.v?' · v'+h.v:'');
    d.onclick=()=>{show(h.text,h.tag||h.model,false,h.parts,h.rules_added);$('q').value=h.q;drawLint($('olint'),h.lint);
      /* entries from before 0.4.0 carry no opts: they were made with the defaults */
      setOpts(h.opts||STY.defaults)};$('hlist').appendChild(d)})}

/* ---- result boxes: each one has a copy button that appears on hover ---- */
async function copyText(t,btn){
  /* navigator.clipboard needs a secure context; the NAS page is plain HTTP */
  let ok=true;
  try{await navigator.clipboard.writeText(t)}
  catch(e){const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);
    a.select();try{ok=document.execCommand('copy')}catch(e2){ok=false}a.remove()}
  const label=btn.dataset.label||'Copy';
  btn.textContent=ok?'Copied ✓':'Copy failed: select the text and press ⌘C';
  setTimeout(()=>btn.textContent=label,ok?1400:3500)}
function codeBox(t,isErr){const w=document.createElement('div');w.className='cwrap';
  const p=document.createElement('pre');p.textContent=t;if(isErr)p.className='err';w.appendChild(p);
  if(!isErr){const b=document.createElement('button');b.className='cbtn';b.textContent='Copy';
    b.title='Copy this box';b.onclick=()=>copyText(t,b);w.appendChild(b)}
  return w}
function headedBox(title,t,doneTick){const c=document.createElement('div');c.className='cbox';
  const h=document.createElement('div');h.className='chead';const s=document.createElement('span');
  s.textContent=title;h.appendChild(s);
  if(doneTick){const l=document.createElement('label');l.innerHTML='<input type="checkbox"> done';
    l.firstChild.onchange=e=>c.classList.toggle('done',e.target.checked);h.appendChild(l)}
  c.appendChild(h);c.appendChild(codeBox(t));return c}
function show(t,m,isErr,parts,rulesAdded){$('out').hidden=false;const res=$('res');res.innerHTML='';
  $('meta').textContent=isErr?'error':m;
  if(rulesAdded&&!isErr){const a=document.createElement('div');a.className='hint';
    a.textContent='Loop guard: the expander left the STOP RULES out, so promptx added the standard ones.';
    res.appendChild(a)}
  if(isErr){res.appendChild(codeBox(t,true))}
  else if(parts&&parts.stages&&parts.stages.length>1){
    if(parts.intro){const i=document.createElement('div');i.className='intro';i.textContent=parts.intro;res.appendChild(i)}
    if((parts.tail||'').includes('CUT OFF')){const w=document.createElement('div');w.className='ixstat err';
      w.textContent='This output was cut off at the token limit: the last stage is probably incomplete. See the box at the bottom.';
      res.appendChild(w)}
    const n=document.createElement('div');n.className='hint';
    n.textContent=parts.stages.length+' stages: paste them in order, one at a time. Hover a box to copy it.'+
      (parts.rules_attached?' The stop rules are already included in every stage.':'')+' ';
    const all=document.createElement('button');all.className='ghost';all.dataset.label='Copy all stages';
    all.textContent='Copy all stages';all.style.cssText='padding:3px 10px;font-size:12px';
    all.onclick=()=>copyText(t,all);n.appendChild(all);
    res.appendChild(n);
    parts.stages.forEach(s=>res.appendChild(headedBox(s.title,s.text,true)));
    if(parts.rules&&!parts.rules_attached)res.appendChild(headedBox('Stop rules (paste with any stage)',parts.rules));
    if(parts.tail)res.appendChild(headedBox('Added by promptx',parts.tail))}
  else{res.appendChild(codeBox(t))}
  $('out').scrollIntoView({behavior:'smooth',block:'nearest'})}
async function run(){const q=$('q').value.trim();if(!q)return;
  const model=$('model').value,dir=$('dir').value.trim();
  localStorage.setItem('px_dir',dir);localStorage.setItem('px_model',model);
  $('go').disabled=true;$('go').innerHTML='<span class="spin"></span>';
  $('out').hidden=false;$('res').innerHTML='<pre>Thinking…</pre>';
  $('meta').textContent=model;drawLint($('olint'),[]);
  try{const r=await fetch('/api/expand',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({request:q,model,dir,opts:OPTS})});const d=await r.json();
    if(d.error){show(d.error,model,true)}else{const tag=model+' · '+styleTag(d.opts)+' · v'+d.version;
      show(d.text,tag,false,d.parts,d.rules_added);drawLint($('olint'),d.lint);
      hist.unshift({q,model,tag,text:d.text,parts:d.parts,rules_added:d.rules_added,
        opts:d.opts,v:d.version,lint:d.lint});
      hist=hist.slice(0,20);localStorage.setItem('px_hist',JSON.stringify(hist));drawHist()}}
  catch(e){show(String(e),model,true)}
  $('go').disabled=false;$('go').textContent='Expand prompt'}
$('go').onclick=run;$('again').onclick=run;
$('q').addEventListener('keydown',e=>{if((e.metaKey||e.ctrlKey)&&e.key==='Enter')run()});
$('usex').onclick=()=>{$('dir').value='';localStorage.setItem('px_dir','');drawIx()};
$('msum').onclick=()=>loadMap('summary');$('mfull').onclick=()=>loadMap('full');
drawHist();
</script></div></body></html>"""


def _js(value):
    """JSON for an inline <script>: escape "<" so no string can close the tag."""
    return json.dumps(value).replace("<", "\\u003c")


def render_page():
    """Fill the page's placeholders in ONE pass, so text inside one value (a
    model description, a folder name) can never be mistaken for another
    placeholder and substituted in turn."""
    values = {
        "__MODELS__": _js(MODELS),
        "__ROOTS__": _js(PROJECT_ROOTS),
        "__ROOT0__": html.escape(PROJECT_ROOTS[0].rstrip("/")),
        "__BACKLINK__": (f'<a class="back" href="{html.escape(HOME_URL)}">← Home</a>'
                         if HOME_URL else ""),
        "__STYLES__": _js(promptx_styles.ui_meta()),
        "__AUTOPILOT__": "true" if SPARK_VLLM_MODEL else "false",
        "__VERSION__": html.escape(VERSION),
    }
    return re.sub("|".join(values), lambda m: values[m.group(0)], PAGE)


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        route = self.path.split("?")[0]

        if route == "/api/folders":
            self._j({"folders": list_folders()})
            return

        if route == "/api/version":
            self._j({"version": VERSION, "styles_schema": promptx_styles.SCHEMA})
            return

        if route == "/api/presets":
            self._j(promptx_styles.list_presets(INDEX_DIR))
            return

        if route not in ("/", "/index.html"):
            self.send_error(404)
            return
        body = render_page().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 <= n <= MAX_POST_BYTES:
                self._j({"error": f"request size must be 0 to {MAX_POST_BYTES // 1_000_000} MB"})
                return
            p = json.loads(self.rfile.read(n))
        except (ValueError, json.JSONDecodeError):
            self._j({"error": "bad request"})
            return

        if self.path == "/api/expand":
            opts = promptx_styles.normalize(p.get("opts"))
            info = {}
            text, err = expand(p.get("request", ""),
                               p.get("model", MODELS[0][0]),
                               p.get("dir", ""), opts, info)
            self._j({"error": err} if err else
                    {"text": text, "opts": opts, "version": VERSION,
                     "lint": info.get("lint", []), "parts": info.get("parts"),
                     "rules_added": info.get("rules_added", False)})
            return

        if self.path == "/api/autopilot":
            self._j(autopilot(p.get("request", ""), p.get("dir", "")))
            return

        if self.path == "/api/map":
            self._j(project_map(p.get("dir", ""), p.get("mode")))
            return

        if self.path == "/api/lint":
            self._j({"lint": promptx_styles.lint(str(p.get("text", ""))[:20000],
                                                 promptx_styles.normalize(p.get("opts")),
                                                 "input" if p.get("kind") == "input" else "output")})
            return

        if self.path == "/api/guide":
            # What the chosen options will do, plus the exact instructions that
            # would be sent. No model call. Without a project folder: a folder
            # adds its file map to the user message at expand time.
            o = promptx_styles.normalize(p.get("opts"))
            req = str(p.get("request", ""))[:20000]
            self._j({"guide": promptx_styles.guide(o),
                     "system": promptx_styles.system_prompt(SYSTEM, o),
                     "user": promptx_styles.user_message(req, o)})
            return

        if self.path == "/api/presets":
            self._j(promptx_styles.change_preset(INDEX_DIR, p.get("action"), p.get("name"),
                                                 p.get("opts"), VERSION))
            return

        if self.path == "/api/scan":
            self._j(do_scan(p.get("dir", ""), bool(p.get("force"))))
            return

        if self.path == "/api/index":
            self._j(store_index(p))
            return

        self.send_error(404)

    def _j(self, o):
        b = json.dumps(o).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7331)
    ap.add_argument("--host", default="0.0.0.0")
    a = ap.parse_args()
    print(f"promptx v{VERSION} serving on http://{a.host}:{a.port}  key={'yes' if api_key() else 'NO'}")
    with S((a.host, a.port), H) as s:
        s.serve_forever()
