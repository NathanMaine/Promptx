#!/usr/bin/env python3
"""Measure how often a model writes em dashes in work orders, with the
no-em-dash sentence in the system prompt (as shipped) and without it.

Each request is expanded --runs times per variant by calling server.expand
in this process, so it reads the same configuration as server.py (the
environment, or the .env file PROMPTX_ENV points at). Nothing is saved.

Usage:
  python3 scripts/emdash-report.py                          # local model, no project
  python3 scripts/emdash-report.py --dir /srv/projects/app  # with an indexed folder
  python3 scripts/emdash-report.py --runs 5 --json out.json
  python3 scripts/emdash-report.py --model google/gemini-2.5-flash-lite

The 0.9.2 numbers in CHANGELOG.md came from --runs 3 against a small indexed
demo project on Qwen4-35B-A3B (local vLLM, PROMPTX_LOCAL_THINKING=off).
"""

import argparse
import json
import pathlib
import statistics
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import server  # noqa: E402

DASH = "—"
RULE = (" Never use the em dash character (U+2014); use a colon, comma, semicolon, "
        "period or parentheses instead.")
REQUESTS = [
    "add a simple dark mode toggle to the settings page, make it nice",
    "let users share a todo list with a teammate and edit it together",
    "add due dates to todos and show overdue ones in red",
]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dir", default="", help="project folder to expand against (default: none)")
    ap.add_argument("--runs", type=int, default=3, help="runs per request per variant (default 3)")
    ap.add_argument("--model", default="__local_vllm__", help="model id (default: the local vLLM slot)")
    ap.add_argument("--json", help="also write every run to this file")
    a = ap.parse_args()
    if a.runs < 1:
        sys.exit("--runs must be at least 1")

    new = (server.SYSTEM, server.SYSTEM_DEEP)
    if not all(RULE in s for s in new):
        sys.exit("the shipped system prompt no longer contains the no-em-dash sentence; "
                 "update RULE in this script")
    variants = {"without rule": tuple(s.replace(RULE, "") for s in new), "with rule": new}

    rows = {}
    for name, (system, deep) in variants.items():
        server.SYSTEM, server.SYSTEM_DEEP = system, deep
        rows[name] = []
        for req in REQUESTS:
            for _ in range(a.runs):
                t = time.time()
                text, err = server.expand(req, a.model, a.dir)
                text = text or ""
                rows[name].append({"request": req, "dashes": text.count(DASH),
                                   "words": len(text.split()), "seconds": round(time.time() - t, 1),
                                   "error": err})
                print(f"  {name:12}  {rows[name][-1]['seconds']:5.1f}s  "
                      f"dashes={rows[name][-1]['dashes']:<3} {req[:50]}"
                      + (f"  ERROR {err}" if err else ""), flush=True)
    server.SYSTEM, server.SYSTEM_DEEP = new

    print(f"\nmodel {a.model}, {len(REQUESTS)} requests x {a.runs} runs,"
          f" folder {a.dir or '(none)'}")
    for name, rs in rows.items():
        ok = [r for r in rs if not r["error"]]
        hit = sum(1 for r in ok if r["dashes"])
        words = statistics.median(r["words"] for r in ok) if ok else 0
        print(f"  {name:12}  {hit}/{len(ok)} outputs had an em dash"
              f" ({sum(r['dashes'] for r in ok)} in total), median {words:g} words,"
              f" {len(rs) - len(ok)} errors")
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
