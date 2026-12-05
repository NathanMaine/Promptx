#!/usr/bin/env python3
"""Measure how often a browser scan's Python map matches the command line's.

For every .py file under the given folders, compare the command line's
outline (promptx_index._python_outline on the full file) with:
  - the browser skeleton path: the page's pySkeleton under node, parsed by
    the same function on the server (0.7.0 and later);
  - the 0.6.0 browser regex outline (pyOutline from the v0.6.0 tag), the
    baseline issue #5 was about.

Usage:
  python3 scripts/parity-report.py                  # the standard library
  python3 scripts/parity-report.py DIR [DIR ...]    # your own code
  add --show N to print the first N mismatching files

Needs node. Files the command line cannot parse are not counted.
"""

import argparse
import json
import pathlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import promptx_index  # noqa: E402

DRIVER = """
const fs=require('fs');
const srcs=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const out=srcs.map(s=>{let k=null,r=null;
  try{k=pySkeleton(s)}catch(e){}
  try{r=OLD.pyOutline(s)}catch(e){}
  return [k,r]});
fs.writeFileSync(process.argv[3],JSON.stringify(out));
"""


def summary_only_shorter(got, want):
    """Same map except that some docstring summaries are cut shorter.

    The browser sends a docstring only up to its first backslash, tab or
    control character (and at most 160 characters), so an unusual first line
    can give a shorter summary than the command line's. Never a longer one.
    """
    if got is None or want is None or got["imports"] != want["imports"]:
        return False
    if not want["doc"].startswith(got["doc"]) or len(got["defs"]) != len(want["defs"]):
        return False
    return all(w.startswith(g) for g, w in zip(got["defs"], want["defs"]))


def _scanner(page):
    return page[page.index("function firstLine"):page.index("function jsOutline")]


def page_js():
    """The page's scanner code from server.py, plus the 0.6.0 one as OLD."""
    page = (ROOT / "server.py").read_text(encoding="utf-8")
    old = subprocess.run(["git", "-C", str(ROOT), "show", "v0.6.0:server.py"],
                         capture_output=True, text=True, check=True).stdout
    return ("const MAX_ENTRIES=30;\n" + _scanner(page) +
            "\nconst OLD=(function(){\n" + _scanner(old) + "\nreturn {pyOutline};})();\n")


def collect(dirs, skip=()):
    files = []
    for d in dirs:
        for p in sorted(pathlib.Path(d).rglob("*.py")):
            if any(part in skip for part in p.parts):
                continue
            try:
                if p.is_file() and p.stat().st_size <= promptx_index.MAX_PARSE_BYTES:
                    files.append((str(p), p.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return files


def run(files, batch=2000):
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "run.js").write_text(page_js() + DRIVER, encoding="utf-8")
        for i in range(0, len(files), batch):
            chunk = files[i:i + batch]
            (d / "in.json").write_text(json.dumps([s for _, s in chunk]), encoding="utf-8")
            subprocess.run(["node", str(d / "run.js"), str(d / "in.json"), str(d / "out.json")],
                           check=True, timeout=1800)
            yield from zip(chunk, json.loads((d / "out.json").read_text(encoding="utf-8")))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dirs", nargs="*", help="folders to scan (default: the standard library)")
    ap.add_argument("--show", type=int, default=0, help="print the first N mismatching files")
    a = ap.parse_args()
    if not shutil.which("node"):
        sys.exit("node is not installed; it runs the page's JavaScript")
    # The stdlib folder also holds site-packages; leave that out by default.
    dirs = a.dirs or [sysconfig.get_paths()["stdlib"]]
    skip = () if a.dirs else ("site-packages",)

    total = skel_ok = shorter = regex_ok = fallback = 0
    bad = []
    for (path, src), (skel, regex) in run(collect(dirs, skip)):
        want = promptx_index._python_outline(src.replace("\r\n", "\n").replace("\r", "\n"))
        if want is None:
            continue
        total += 1
        got = promptx_index._python_outline(skel) if skel is not None else None
        if got is None:
            fallback += 1
        if got == want:
            skel_ok += 1
        elif summary_only_shorter(got, want):
            shorter += 1
        else:
            bad.append(path)
        regex_ok += regex == want

    if not total:
        sys.exit("no parseable .py files found")
    print(f"Python {sys.version.split()[0]}, {total} files the command line can parse")
    print(f"  skeleton path identical: {skel_ok} ({skel_ok / total:.1%}),"
          f" {fallback} fell back to regex")
    print(f"  same entries, a summary cut shorter: {shorter} ({shorter / total:.1%})")
    print(f"  different:               {len(bad)}")
    print(f"  0.6.0 regex identical:   {regex_ok} ({regex_ok / total:.1%})")
    for p in bad[:a.show]:
        print("  differs:", p)


if __name__ == "__main__":
    main()
