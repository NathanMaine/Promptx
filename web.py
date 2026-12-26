#!/usr/bin/env python3
"""promptx-web: browser UI for turning vague requests into explicit work orders.

    promptx-web                     # serve on :7331 and open a browser
    promptx-web --port 8899
    promptx-web --no-open

Runs locally because it needs your OpenRouter key and read access to your
projects. Nothing leaves your machine except the expansion request itself.
"""

import argparse
import http.client
import http.server
import json
import os
import pathlib
import socketserver
import threading
import urllib.error
import urllib.request
import webbrowser

import promptx_local

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
LOCAL_URL = os.getenv("PROMPTX_LOCAL_URL", "http://localhost:11434/v1/chat/completions")
# No default: it must name the model your server has loaded.
LOCAL_MODEL = os.getenv("PROMPTX_LOCAL_MODEL", "")
LOCAL_THINKING = promptx_local.thinking(os.getenv("PROMPTX_LOCAL_THINKING"))
INDEX_DIR = pathlib.Path(os.getenv("PROMPTX_INDEX_DIR",
                                   str(pathlib.Path.home() / ".promptx/index")))

# Optional; without it the UI works on filenames alone.
try:
    import promptx_index
except ImportError:
    promptx_index = None

try:
    from promptx_version import VERSION
except ImportError:
    VERSION = "unknown"

MODELS = [
    ("google/gemini-2.5-flash-lite", "Gemini Flash Lite: fast, cheap (default)"),
    ("qwen/qwen3.7-flash", "Qwen3.7 Flash: cheapest"),
    ("qwen/qwen3.8-max", "Qwen3.8 Max: flagship, 1M context"),
    ("meta-llama/llama-3.1-8b-instruct", "Llama 3.1 8B: small, literal"),
    ("inclusionai/ling-3.0-flash:free", "Ling 3.0 Flash: free tier"),
    ("anthropic/claude-haiku-4.5", "Claude Haiku: best instructions"),
    ("__local__", "Local model server: free, slower, verbose"),
]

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

# Replaces the names-only clause rather than appending to it; the two would
# contradict each other, and a model told both things at once will hedge.
SYSTEM_DEEP = SYSTEM.replace(
    """IMPORTANT: You can see file NAMES but not file CONTENTS. If the task requires \
reading code to answer (an audit, a review, "what does X do"), do NOT invent \
findings. Instead instruct the agent to read the relevant files first and \
report what it actually finds.""",
    """You have been given a STRUCTURAL MAP of the project: per file, its imports, \
class and function signatures, and docstrings; per document, its heading outline. \
You can see what exists and what each piece is for.

You do NOT have the full source. So:
- You MAY state which files are relevant, what is missing, what is inconsistent \
between docs and code, and what a change must touch.
- You MAY NOT assert what a function body does beyond what its name, signature, \
and docstring show. Where the task depends on the implementation, instruct the \
agent to read that specific file first, naming it exactly.
- For documentation tasks, compare the heading outlines against the code \
structure and name concrete gaps: docs describing code that no longer exists, \
and code with no documentation covering it.""")


def api_key():
    k = os.getenv("OPENROUTER_API_KEY")
    if k:
        return k
    auth = pathlib.Path.home() / ".local/share/opencode/auth.json"
    if auth.exists():
        try:
            entry = json.loads(auth.read_text()).get("openrouter") or {}
            if entry.get("key"):
                return entry["key"]
        except (json.JSONDecodeError, OSError):
            pass
    return None


def repo_context(root, max_files=600):
    try:
        root = pathlib.Path(root).expanduser().resolve()
    except (OSError, RuntimeError):
        return None, "bad path"
    if not root.is_dir():
        return None, f"not a directory: {root}"
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
            "build", ".next", "target", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
    out = []
    # skip names are matched below the root only: a project that lives under a
    # folder called build or env must not read as empty
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            full = pathlib.Path(dirpath, name)
            if name not in skip and full.is_file():
                out.append(full.relative_to(root))
    names = [str(p) for p in sorted(out)[:max_files]]
    if len(out) >= max_files:
        names.append("... (truncated)")
    return ("\n".join(names) if names else "(empty)"), None


def deep_context(root):
    """Structural map for a folder, if `promptx -c DIR --scan` has built one.

    This UI has no Scan button; scanning is a CLI action. If an index exists it
    is used automatically, and refreshed first, so the two tools stay in sync.
    """
    if promptx_index is None or not root:
        return None
    idx = promptx_index.current_index(root, INDEX_DIR)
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


def expand(request, model, ctx_dir):
    ctx, err, deep = (None, None, None)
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
                f"whose body you cannot see, instruct the agent to read that "
                f"specific file first. If something it depends on is missing "
                f"entirely, say so and instruct the agent to create it.")
    elif ctx:
        user = (f"Project structure:\n```\n{ctx}\n```\n\nRequest: {request}\n\n"
                f"Use the ACTUAL paths above. If something the request depends on "
                f"is missing from the tree, say so explicitly and instruct the "
                f"agent to create it first.")

    local = model == "__local__"
    if local and not LOCAL_MODEL:
        return None, ("No local model configured. Set PROMPTX_LOCAL_MODEL to the model your "
                      "server has loaded (see .env.example).")
    payload = {
        "model": LOCAL_MODEL if local else model,
        "messages": [{"role": "system", "content": SYSTEM_DEEP if deep else SYSTEM},
                     {"role": "user", "content": user}],
        "temperature": 0.3, "max_tokens": 2400,
    }
    on = LOCAL_THINKING if local else None
    timeout = promptx_local.time_limit(on)
    headers = {"Content-Type": "application/json"}
    url = LOCAL_URL if local else OPENROUTER_URL
    if not local:
        key = api_key()
        if not key:
            return None, "No OpenRouter key found. Set OPENROUTER_API_KEY, or pick the local model."
        headers["Authorization"] = f"Bearer {key}"
        headers["HTTP-Referer"] = "http://localhost"
        headers["X-Title"] = "promptx-web"

    try:
        with promptx_local.urlopen(url, payload, headers, on, timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = json.loads(e.read()).get("error", {}).get("message", "")
        except Exception:
            pass
        return None, f"HTTP {e.code}: {body or 'request rejected'}"
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        if local and promptx_local.timed_out(e):
            return None, (f"No answer from {url} within {timeout} s. "
                          f"{promptx_local.hint(on)}")
        return None, f"Cannot reach {url}: {e}"
    except ValueError as e:   # not JSON, or an unusable URL
        return None, f"Bad response from {url}: {e}"

    text, err = reply_text(data)
    if err:
        if local and "token limit" in err:
            err += " " + promptx_local.hint(on)
        return None, err

    # A work order that stops mid-sentence is worse than a short one: the agent
    # executes the visible steps and never learns the rest existed. Surface it.
    if (data.get("choices") or [{}])[0].get("finish_reason") == "length":
        text += ("\n\n**WARNING: this work order was CUT OFF at the token limit "
                 "and is incomplete.** Steps after the last one shown are missing. "
                 "Narrow the request, or point -c at a subdirectory.")
        if on:
            text += " " + promptx_local.hint(on)

    # Guarantee the evidence gate in code, not by sampling. See
    # promptx_index.verification_block for why this is not a second model.
    if deep and promptx_index is not None:
        idx = promptx_index.load_index(ctx_dir, INDEX_DIR)
        if idx and not promptx_index.has_verification(text):
            text = text + "\n\n" + promptx_index.verification_block(idx)
        if idx:
            text += promptx_index.lint_block(promptx_index.lint_plan(text, idx))
    return text, None


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>promptx</title>
<link rel="icon" href="data:,">
<style>
:root{
  --bg-canvas:#FAFAFA;--bg-surface:#FFFFFF;--bg-subtle:#F4F4F5;--bg-code:#F8FAFC;--bg-overlay:rgba(9,9,11,.45);
  --border-subtle:#E4E4E7;--border-strong:#D4D4D8;--border-focus:#0066FF;
  --text-primary:#09090B;--text-secondary:#52525B;--text-muted:#71717A;--text-inverse:#FFFFFF;
  --accent-primary:#0066FF;--accent-primary-hover:#0052CC;--accent-primary-tint:#EFF6FF;--accent-line:#93C5FD;
  --autopilot-bg:#F0F7FF;--autopilot-border:#BAE0FF;--autopilot-text:#0052CC;--autopilot-hover:#E0F0FF;
  --lint-bg:#FFFBEB;--lint-border:#FDE68A;--lint-text:#92400E;--lint-badge-bg:#FEF3C7;--warn-line:#D97706;
  --status-ok-bg:#F0FDF4;--status-ok-border:#BBF7D0;--status-ok-text:#15803D;
  --status-err-bg:#FEF2F2;--status-err-border:#FECACA;--status-err-text:#B91C1C;
  --font-sans:'Geist',-apple-system,BlinkMacSystemFont,'Inter','Segoe UI',Roboto,sans-serif;
  --font-mono:'Geist Mono','JetBrains Mono','SFMono-Regular',Menlo,Monaco,Consolas,monospace;
  --text-xs:.75rem;--text-sm:.8125rem;--text-base:.875rem;--text-mono-sm:.8125rem;
  --radius-sm:4px;--radius-md:6px;--radius-lg:8px;
  --topbar-height:48px;--rail-width:460px;
  --shadow-popover:0 4px 12px rgba(9,9,11,.06),0 1px 2px rgba(9,9,11,.04);
  color-scheme:light;
}
:root[data-theme=dark]{
  --bg-canvas:#09090B;--bg-surface:#131316;--bg-subtle:#1F1F23;--bg-code:#101014;--bg-overlay:rgba(0,0,0,.6);
  --border-subtle:#27272A;--border-strong:#3F3F46;--border-focus:#3B82F6;
  --text-primary:#FAFAFA;--text-secondary:#B4B4BB;--text-muted:#8E8E96;
  --accent-primary:#2563EB;--accent-primary-hover:#1D4ED8;--accent-primary-tint:#172554;--accent-line:#2563EB;
  --autopilot-bg:#0B1A33;--autopilot-border:#1E3A6E;--autopilot-text:#93C5FD;--autopilot-hover:#10244A;
  --lint-bg:#2A2006;--lint-border:#6B4E0B;--lint-text:#FCD34D;--lint-badge-bg:#3D2E08;
  --status-ok-bg:#062312;--status-ok-border:#14532D;--status-ok-text:#4ADE80;
  --status-err-bg:#2A0B0B;--status-err-border:#7F1D1D;--status-err-text:#F87171;
  color-scheme:dark;
}
*{box-sizing:border-box}
body{margin:0;font-family:var(--font-sans);font-size:var(--text-base);line-height:1.5;
  color:var(--text-primary);background:var(--bg-canvas);-webkit-font-smoothing:antialiased}
[hidden]{display:none!important}
svg{width:14px;height:14px;flex:none;fill:none;stroke:currentColor;stroke-width:1.75;
  stroke-linecap:round;stroke-linejoin:round}
button,input,select,textarea{font:inherit;color:inherit}
button{cursor:pointer}
button:disabled{opacity:.5;cursor:default}
:focus-visible{outline:2px solid var(--border-focus);outline-offset:1px}
textarea,input[type=text],select{background:var(--bg-surface);border:1px solid var(--border-strong);
  border-radius:var(--radius-md)}
textarea:focus,input[type=text]:focus,select:focus{outline:none;border-color:var(--border-focus);
  box-shadow:0 0 0 3px rgba(0,102,255,.12)}
textarea{width:100%;resize:vertical;padding:10px 12px;line-height:1.5}
.px-btn{display:inline-flex;align-items:center;justify-content:center;gap:5px;padding:4px 10px;
  min-height:28px;font-size:var(--text-sm);font-weight:500;background:var(--bg-surface);
  border:1px solid var(--border-strong);border-radius:var(--radius-md);white-space:nowrap}
.px-btn:hover:not(:disabled){background:var(--bg-subtle)}
.px-btn.accent{color:var(--accent-primary);border-color:var(--accent-primary)}
.px-btn.accent:hover:not(:disabled){background:var(--accent-primary-tint)}
.px-btn.ok{color:var(--status-ok-text);border-color:var(--status-ok-border);background:var(--status-ok-bg)}
.sec{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--text-secondary)}
.mono-badge{display:inline-grid;place-items:center;width:22px;height:22px;background:var(--text-primary);
  color:var(--bg-surface);font:700 11px var(--font-mono);border-radius:var(--radius-sm)}
h1{margin:0;font-size:15px;font-weight:600;letter-spacing:-.025em}
.ver{font-size:var(--text-xs);color:var(--text-muted);background:var(--bg-subtle);padding:1px 6px;
  border-radius:var(--radius-sm);font-variant-numeric:tabular-nums}
.readas{display:inline-block;max-width:100%;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;
  background:var(--bg-subtle);border:1px solid var(--border-subtle);border-radius:var(--radius-sm);
  padding:2px 8px;font:12px var(--font-mono)}
pre{margin:0;white-space:pre-wrap;word-wrap:break-word;tab-size:4;
  font:var(--text-mono-sm)/1.6 var(--font-mono)}
.spin{display:inline-block;width:13px;height:13px;border:2px solid rgba(255,255,255,.35);
  border-top-color:#fff;border-radius:50%;animation:s .7s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}
.wrap{max-width:760px;margin:0 auto;padding:24px 20px 64px}
header{display:flex;align-items:center;gap:8px;margin-bottom:4px}
.iconbtn{display:inline-grid;place-items:center;width:28px;height:28px;padding:0;margin-left:auto;
  background:var(--bg-surface);border:1px solid var(--border-subtle);border-radius:var(--radius-md);
  color:var(--text-secondary)}
.iconbtn:hover{background:var(--bg-subtle)}
.sub{color:var(--text-muted);font-size:var(--text-sm);margin:0 0 16px}
.card{background:var(--bg-surface);border:1px solid var(--border-subtle);border-radius:var(--radius-lg)}
.ask{padding:16px}
#q{min-height:112px;display:block}
.row{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap;align-items:center}
input[type=text],select{flex:1;min-width:190px;padding:7px 10px;font-size:var(--text-sm)}
.px-btn-primary{height:38px;padding:0 16px;display:inline-flex;align-items:center;justify-content:center;gap:8px;
  background:var(--accent-primary);color:var(--text-inverse);border:1px solid var(--accent-primary);
  border-radius:var(--radius-md);font-weight:500}
.px-btn-primary:hover:not(:disabled){background:var(--accent-primary-hover)}
.px-kbd{font:11px var(--font-mono);padding:1px 5px;background:rgba(255,255,255,.18);border-radius:3px}
.hint{color:var(--text-muted);font-size:var(--text-xs);margin-top:8px}
.out{margin-top:20px;overflow:hidden}
.outhead{display:flex;align-items:center;gap:8px;min-height:44px;padding:6px 12px;
  border-bottom:1px solid var(--border-subtle)}
.tl{flex:1;min-width:0;display:flex;align-items:center;gap:8px;overflow:hidden}
.meta{color:var(--text-muted);font-size:var(--text-xs);padding:8px 24px;border-top:1px solid var(--border-subtle)}
#res{padding:20px 24px}
#res.err{background:var(--status-err-bg);color:var(--status-err-text)}
.hist{margin-top:24px}.hist h2{margin:0 0 8px}
.hitem{background:var(--bg-surface);border:1px solid var(--border-subtle);border-radius:var(--radius-md);
  padding:8px 12px;margin-bottom:6px;cursor:pointer}
.hitem:hover{border-color:var(--accent-primary)}
.hitem .q{font-size:var(--text-sm)}.hitem .m{color:var(--text-muted);font-size:var(--text-xs);margin-top:2px}
@media (max-width:600px){.wrap{padding:16px 12px 48px}.outhead{flex-wrap:wrap}.tl{flex-basis:100%}}
</style></head><body>
<div class="wrap">
<header><span class="mono-badge">px</span><h1>promptx</h1><span class="ver">v__VERSION__</span>
  <button class="iconbtn" id="tb" title="Light or dark" aria-label="Light or dark"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 3v18M12 7l6 3M12 12l8.5 3"/></svg></button></header>
<p class="sub">Turns a vague request into an explicit work order. Paste the result into your coding agent.</p>

<div class="card ask">
  <textarea id="q" aria-label="Request" placeholder="What do you want done? e.g. build out the gtm adapters package" autofocus></textarea>
  <div class="row">
    <input type="text" id="dir" aria-label="Project folder" placeholder="Project folder (optional, but recommended)">
    <select id="model" aria-label="Model"></select>
    <button class="px-btn-primary" id="go"><span>Expand</span><span class="px-kbd">⌘↵</span></button>
  </div>
  <div class="hint">⌘↵ or Ctrl↵ to submit. The folder lets it name real file paths.</div>
</div>

<div class="card out" id="out" hidden>
  <div class="outhead">
    <div class="tl"><span class="readas" id="readas" hidden></span></div>
    <button class="px-btn" id="again">Try again</button>
    <button class="px-btn accent" id="copy">Copy prompt</button>
  </div>
  <pre id="res"></pre>
  <div class="meta" id="meta"></div>
</div>

<div class="hist" id="hist" hidden><h2 class="sec">Earlier</h2><div id="hlist"></div></div>
</div>
<script>
const $=i=>document.getElementById(i);
/* light unless this browser chose dark */
const root=document.documentElement;
if(localStorage.getItem('px_theme')==='dark')root.setAttribute('data-theme','dark');
$('tb').onclick=()=>{const n=root.getAttribute('data-theme')==='dark'?'light':'dark';
  root.setAttribute('data-theme',n);localStorage.setItem('px_theme',n)};
const MODELS=__MODELS__;
MODELS.forEach(([v,l])=>{const o=document.createElement('option');o.value=v;o.textContent=l;$('model').appendChild(o)});
$('dir').value=localStorage.getItem('px_dir')||'';
$('model').value=localStorage.getItem('px_model')||MODELS[0][0];
let hist=JSON.parse(localStorage.getItem('px_hist')||'[]');
let last='';

const label=id=>(MODELS.find(m=>m[0]===id)||[,id])[1];
function drawHist(){
  if(!hist.length){$('hist').hidden=true;return}
  $('hist').hidden=false;$('hlist').innerHTML='';
  hist.slice(0,6).forEach(h=>{
    const d=document.createElement('div');d.className='hitem';
    d.innerHTML=`<div class="q"></div><div class="m"></div>`;
    d.children[0].textContent=h.q;
    d.children[1].textContent=label(h.model);
    d.onclick=()=>{show(h.text,h.model,h.q);$('q').value=h.q};
    $('hlist').appendChild(d)});
}
let copyT=0;
function resetCopy(){clearTimeout(copyT);$('copy').textContent='Copy prompt';$('copy').classList.remove('ok')}
function readAs(text){
  const m=text.trimStart().split('\n')[0].match(/^(?:\*\*)?READ AS:(?:\*\*)? *(.*)$/);
  $('readas').hidden=!m;$('readas').textContent=m?'READ AS: '+m[1]:'';$('readas').title=m?m[1]:''}
function show(text,model,q,isErr){
  last=text;$('out').hidden=false;
  $('res').textContent=text;
  $('res').className=isErr?'err':'';
  $('meta').textContent=isErr?'error':label(model);
  $('copy').hidden=!!isErr;resetCopy();readAs(isErr?'':text);
  $('res').scrollIntoView({behavior:'smooth',block:'nearest'});
}
async function run(){
  const q=$('q').value.trim(); if(!q||$('go').disabled)return;
  const model=$('model').value, dir=$('dir').value.trim();
  localStorage.setItem('px_dir',dir);localStorage.setItem('px_model',model);
  const goLabel=$('go').innerHTML;
  $('go').disabled=true;$('go').innerHTML='<span class="spin"></span>';
  $('out').hidden=false;$('res').textContent='Thinking…';$('res').className='';
  $('meta').textContent=label(model);$('copy').hidden=true;readAs('');
  try{
    const r=await fetch('/api/expand',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({request:q,model,dir})});
    const d=await r.json();
    if(d.error){show(d.error,model,q,true)}
    else{show(d.text,model,q);
      hist.unshift({q,model,text:d.text});hist=hist.slice(0,20);
      localStorage.setItem('px_hist',JSON.stringify(hist));drawHist()}
  }catch(e){show(String(e),model,q,true)}
  $('go').disabled=false;$('go').innerHTML=goLabel;
}
$('go').onclick=run;
$('again').onclick=run;
$('q').addEventListener('keydown',e=>{if((e.metaKey||e.ctrlKey)&&e.key==='Enter')run()});
$('copy').onclick=async()=>{
  let ok=true;
  try{await navigator.clipboard.writeText(last)}
  catch(e){const t=document.createElement('textarea');t.value=last;document.body.appendChild(t);
    t.select();try{ok=document.execCommand('copy')}catch(e2){ok=false}t.remove()}
  clearTimeout(copyT);$('copy').textContent=ok?'Copied ✓':'Copy failed: select the text and press ⌘C';
  $('copy').classList.toggle('ok',ok);copyT=setTimeout(resetCopy,ok?1800:3500)};
drawHist();
</script></body></html>"""


LOOPBACK_NAMES = ("localhost", "127.0.0.1")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _refused(self):
        """403 anything that is not this page or a local tool. Listening on
        127.0.0.1 is not enough: a web page open in your browser can post
        here, and a host name rebound to 127.0.0.1 can also read the answer."""
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if (host.rsplit(":", 1)[0].lower() in LOOPBACK_NAMES
                and origin in (None, f"http://{host}")):
            return False
        self.send_error(403, "open this page as http://localhost")
        return True

    def do_GET(self):
        if self._refused():
            return
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        body = (PAGE.replace("__MODELS__", json.dumps(MODELS))
                    .replace("__VERSION__", VERSION)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self._refused():
            return
        if self.path != "/api/expand":
            self.send_error(404)
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(n))
        except (ValueError, json.JSONDecodeError):
            self._json({"error": "bad request"})
            return
        text, err = expand(payload.get("request", ""),
                           payload.get("model", MODELS[0][0]),
                           payload.get("dir", ""))
        self._json({"error": err} if err else {"text": text})

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=7331)
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()

    url = f"http://localhost:{args.port}"
    if not api_key():
        print("note: no OpenRouter key found: the local model option will still work")
    with Server(("127.0.0.1", args.port), Handler) as httpd:
        print(f"promptx-web v{VERSION} → {url}   (ctrl-c to stop)")
        if not args.no_open:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")


if __name__ == "__main__":
    main()
