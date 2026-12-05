"""Browser vs command-line parity for Python files (issue #5).

The hosted page scans folders in the browser, where Python's ast is not
available. It sends a skeleton of each .py file instead, and the server parses
that with promptx_index._python_outline, the function the command line uses.
These tests run the page's skeleton code under node and require:

  1. parity: the outline of the skeleton equals the outline of the full file,
     for tricky fixtures, this repo's own code, and a sample of the standard
     library (hundreds of real-world files);
  2. privacy: function bodies and assigned values never appear in a skeleton.

Skipped when node is not installed.

Run:  python3 -m unittest discover -s tests -p 'test_browser_parity.py' -v
"""

import json
import pathlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import promptx_index  # noqa: E402

NODE = shutil.which("node")

DRIVER = """
const fs=require('fs');
const srcs=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const out=srcs.map(s=>{try{return pySkeleton(s)}catch(e){return null}});
fs.writeFileSync(process.argv[3],JSON.stringify(out));
"""

# Each case is a full file. The outline of its skeleton must match the outline
# of the file itself.
FIXTURES = {
    "module docstring, multi-line": '"""\n\n   Summary line here.\n\n   More text.\n"""\nimport os\n',
    "docstring not first": 'import os\n"""not a docstring"""\nX = 1\n',
    "raw docstring with backslash": 'r"""C:\\path\\x is here\nsecond"""\n',
    "docstring ending in quote": '"""He said "hi"\nmore"""\n',
    "single-quoted docstring": "'''one'''\nA = 2\n",
    "bytes is not a docstring": 'b"""bytes"""\n',
    "f-string is not a docstring": 'f"""{1}"""\n',
    "multi-line signature with defaults": (
        "def f(a,\n      b=(1, 2),\n      *args: int,\n      c: 'x:y' = {'k': 1},\n"
        "      **kw) -> dict[str, int]:\n    '''Doc.'''\n    return {}\n"),
    "async and decorators": (
        "import functools\n@functools.cache\nasync def g(x):\n    \"\"\"Fetch.\"\"\"\n"
        "    await x\n\n@dec(a=1)\nclass C(Base, metaclass=M):\n    '''Class doc.'''\n"
        "    X = 1\n    @property\n    def p(self): return 1\n    async def q(self, *a, **k):\n"
        "        def inner(): pass\n        return inner\n    if True:\n        def hidden(self): pass\n"),
    "one-line bodies": "def f(): 'doc'\ndef g(x): return x\nclass K: pass\n",
    "constants and chained assignment": (
        "A = B = 3\nc = 4\nD: int = 5\nE, F = 1, 2\nG.x = 1\nH += 1\nI = lambda a=1, b=2: a\n"
        "J = {'k': 'v',\n     'l': [1, 2]}\nK = 1; L = 2\nif True: M = 1\n__all__ = ['x']\n"),
    "sys.path": (
        "import os, sys\nsys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))\n"
        "sys.path.append('x')\npath.insert(0, 'y')\nfrom swarm import foo\n"),
    "imports in blocks are not top level": (
        "try:\n    import ujson as json\nexcept ImportError:\n    import json\n"
        "if __name__ == '__main__':\n    import argparse\n    def main(): pass\n"),
    "parenthesised and relative imports": "from . import (a,\n    b)\nfrom ..x.y import z as w\nimport a.b.c\n",
    "strings with comment and bracket chars": (
        "X = '# not a comment ('\ndef f(a='}', b=\"#\"):\n    s = '''\n)\n'''\n    return s\n"
        "Y = \"\"\"\ndef fake(): pass\nclass Fake: pass\n\"\"\"\n"),
    "backslash continuation": "Z = 1 + \\\n    2\ndef h(a, \\\n      b):\n    pass\n",
    "nested quotes and escapes": "S = 'it\\'s'\nT = \"a\\\"b\"\ndef q(x='\\n'): '''Esc\\nape'''\n",
    "tabs and CRLF": "class T:\r\n\t'''Tab doc.'''\r\n\tdef m(self):\r\n\t\treturn 1\r\n",
    "match statement": "match = 1\nmatch match:\n    case 1:\n        X = 2\n",
    "comment-only and blank lines": "# header\n\n\n# another\nimport os  # trailing\n\n\ndef f():  # c\n    pass\n",
    # Found in review of 0.7.0: each of these broke the first version.
    "3.12 f-string reusing its quote with #": (
        'def a():\n    print(f"{"#" * 40}")\n    return 1\n\ndef b(x):\n    """B doc."""\n'
        "class C:\n    def m(self): pass\nLIMIT = 5\n"),
    "3.12 f-string reusing its quote with a bracket": (
        'def label(name, args):\n    return f"{name}{"(" if args else ""}"\n\n'
        "def other(x):\n    return x\n\nclass Thing:\n    pass\n"),
    "f-string format specs and conversions": (
        "W = 3\ndef f(x):\n    return f\"{x!r:>{W}} {x:'^10} {{literal}} {x['k']}\"\nY = 1\n"),
    "raw f-string with braces after backslash": 'def g(x):\n    return rf"\\{x}"\nZ = 2\n',
    "docstring first line ends in a quote": 'def c():\n    """Connect to the "db"\n\n    More.\n    """\n',
    "docstring first line with escapes": 'def m():\n    """Match \\\\d+ digits\\t now.\n\n    More.\n    """\n',
    "defaults, annotations, keyword-only, positional-only": (
        "def f(a, b: int = 1, /, c=lambda x, y: (x, y), *args, d: 'str' = \"v\", e, **kw) -> 'R':\n"
        "    pass\nasync def g[T](x: T = None) -> T: pass\nclass K[T](Base[T], metaclass=M): pass\n"),
    "form feed resets the indent": "\x0cdef f(a):\n    pass\n\x0c\nclass K:\n    pass\n",
    "bytes and f-string first statements are not docstrings": (
        'def f(): f"{1}"\nclass C:\n    b"bytes"\n    def m(self): pass\n'),
    "sys.path call combined with something else": "import sys\nsys.path.insert(0, 'x') or print('y')\n",
    "docstring opening with a line continuation": (
        '"""\\\nusage: tool [options]\n\nMore.\n"""\nfrom. x import y\n'),
    "docstring first line continued": (
        'def f():\n    """Compute the area \\\n    under a curve.\n\n    More."""\n'),
    "raw docstring first line ends in a backslash": "def g():\n    r'''Path C:\\\n    more'''\n",
    # Found in the second review round.
    "3.12 comment inside an f-string field": (
        'def report(parts):\n    return f"""{\n        ", ".join(parts)  # 1) count first\n    }"""\n\n'
        "def other(x):\n    return x\n\nclass Thing:\n    def m(self): pass\n"),
    "docstring with an escaped newline in its first line": 'def f():\n    "Summary.\\nDetails."\n',
    "docstring first line longer than the map keeps": (
        'def f():\n    """' + "word " * 60 + 'end.\n\n    More."""\n'),
    "docstring long line with a space at the cut": 'def f():\n    """' + "a" * 159 + "  b" * 5 + '"""\n',
    "non-ASCII names with combining marks": "class \u0917\u0923\u0928\u093e:\n    pass\ndef \u0917\u0923\u0928\u093e2(x):\n    pass\n",
    "parenthesised and NFKC-normalised names": "(LIMIT) = 5\n\U0001d400\U0001d401 = 1\n",
    "sys.path with keywords and several arguments": (
        "import sys, os\nsys.path.insert(len('abc'), os.path.join('a', 'b'),)\nsys.path.append(p := 'x')\n"),
    # Third review round.
    "one-line blocks are not top level": (
        "import sys\nif True: x = 1; HIDDEN = 2\nif v: pass; import backport\n"
        "if 1: pass; sys.path.insert(0, 'lib')\ntry: import json\n"
        "except ImportError: json = None; import simplejson\nmatch = 1; SHOWN = 2\n"),
    "Other_ID characters in names": "def a\u00b7b():\n    pass\ndef f(\u2118):\n    pass\n",
}

SECRET_BODY = "BODY_SECRET_7f3a"
SECRET_VALUE = "VALUE_SECRET_91bc"

# None of these may put SECRET_BODY or SECRET_VALUE into the skeleton.
LEAK_CASES = {
    "f-string desync after sys.path": (
        'import sys\nsys.path.insert(0, f"{"#"}lib")\ndef login(u):\n'
        f'    password = "{SECRET_BODY}"\n    return password\nAPI_KEY = "{SECRET_VALUE}"\n'),
    "docstring ending in a quote": (
        'def connect():\n    """Connect to the "db"\n\n'
        f'    Example: connect(password="{SECRET_VALUE}")\n    """\n    return 1\n'),
    "docstring with a backslash": (
        f"def m():\n    \"\"\"Match \\\\d+ digits.\n\n    token = '{SECRET_VALUE}'\n    \"\"\"\n"),
    "default argument values": (
        f'def f(user, password="{SECRET_VALUE}"):\n    pass\n'
        f'class C:\n    def m(self, token="{SECRET_VALUE}"): pass\n'),
    "f-string first statement": 'def f(): f"{1}' + SECRET_BODY + '"\n',
    "bytes first statement": f'class C:\n    b"{SECRET_BODY}"\n',
    "sys.path call followed by more": f"import sys\nsys.path.insert(0, 'x') or leak('{SECRET_BODY}')\n",
    "lowercase and annotated assignment values": (
        f'token = "{SECRET_VALUE}"\nKEY: str = "{SECRET_VALUE}"\nA = B = "{SECRET_VALUE}"\n'),
    # Second review round: these leaked through the regex outline or the skeleton.
    "tuple default": f'def connect(host, auth=("admin", {SECRET_VALUE})):\n    pass\n',
    "comma and paren inside a string default": f'def f(msg="Hello, {SECRET_VALUE})"):\n    pass\n',
    "lambda default": f"def f(key=lambda A, {SECRET_VALUE}: A):\n    pass\n",
    "hash inside a string default": f'def f(a="#", b=1):\n    x = (1, {SECRET_BODY})\n',
    "stray triple quote earlier in the file": (
        f"X = \"'''\"\ndef g(b=(2, {SECRET_VALUE})):\n    return ({SECRET_BODY}, 1)\n"),
    "comment inside an f-string field": (
        'X = f"""{\n    "".join(parts)  # }\n    + """\n'
        f'import {SECRET_BODY}\n"""\n}}"""\n'),
    "escaped newline in a docstring": f'def f():\n    "Summary.\\n{SECRET_VALUE} details"\n',
    "docstring tail past 160 characters": f'def f():\n    """{"w " * 90}{SECRET_VALUE}"""\n',
    "sys.path first argument": f"import sys\nsys.path.insert(len('{SECRET_VALUE}'), 'lib')\n",
    # Third review round: docstring text past what the map shows.
    "backslash early in a long docstring": f'def f():\n    """a\\b {"x" * 300} {SECRET_VALUE}"""\n',
    "continued docstring lines": f'def f():\n    """Summary \\\n    {SECRET_VALUE} more."""\n',
    "tabs before the 160-character cut": 'def f():\n    """a' + "\t" * 25 + SECRET_VALUE + '"""\n',
    "octal escape line break": f'def f():\n    """Summary\\012{SECRET_VALUE}"""\n',
    "byte order mark as blank": f'def f():\n    """\ufeff\n    {SECRET_VALUE} line"""\n',
    "byte order marks before the text": 'def f():\n    """' + "\ufeff" * 200 + SECRET_VALUE + '"""\n',
}
PRIVACY_SRC = f'''"""Module doc."""
import os
API_KEY = "{SECRET_VALUE}"
TOKEN: str = "{SECRET_VALUE}"
def login(user):
    """Log in."""
    password = "{SECRET_BODY}"
    return password
class Client:
    def call(self):
        return "{SECRET_BODY}"
'''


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


def _stdlib_sample(limit=400):
    """Real-world files: the standard library, sorted so the sample is stable."""
    base = pathlib.Path(sysconfig.get_paths()["stdlib"])
    out = []
    for p in sorted(base.rglob("*.py")):
        if any(part in ("test", "tests", "site-packages", "idle_test", "lib2to3")
               for part in p.parts):
            continue
        try:
            if p.stat().st_size > promptx_index.MAX_PARSE_BYTES:
                continue
            src = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out.append((str(p.relative_to(base)), src))
        if len(out) >= limit:
            break
    return out


def _skeletons(sources):
    """Run the page's own skeleton code (cut from server.py) under node."""
    page = (ROOT / "server.py").read_text(encoding="utf-8")
    start = page.index("/* skeleton:start")
    end = page.index("/* skeleton:end */")
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "run.js").write_text(page[start:end] + DRIVER, encoding="utf-8")
        (d / "in.json").write_text(json.dumps(sources), encoding="utf-8")
        subprocess.run([NODE, str(d / "run.js"), str(d / "in.json"), str(d / "out.json")],
                       check=True, timeout=300)
        return json.loads((d / "out.json").read_text(encoding="utf-8"))


@unittest.skipUnless(NODE, "node is not installed")
class SkeletonParity(unittest.TestCase):

    def _check(self, cases):
        names = [n for n, _ in cases]
        skels = _skeletons([s for _, s in cases])
        failures, compared = [], 0
        for name, (_, src), skel in zip(names, cases, skels):
            # the command line reads with universal newlines
            want = promptx_index._python_outline(src.replace("\r\n", "\n").replace("\r", "\n"))
            if want is None:
                continue  # the CLI cannot parse it either; nothing to match
            compared += 1
            got = promptx_index._python_outline(skel) if skel is not None else None
            if got != want and not summary_only_shorter(got, want):
                failures.append(f"{name}\n  want {want}\n  got  {got}\n  skeleton:\n{skel}")
        return compared, failures

    def test_fixtures(self):
        compared, failures = self._check(list(FIXTURES.items()))
        if sys.version_info >= (3, 12):   # older Pythons cannot parse the 3.12 syntax ones
            self.assertEqual(compared, len(FIXTURES))
        self.assertEqual(failures, [], "\n\n".join(failures))

    def test_this_repo(self):
        files = sorted(p for p in ROOT.rglob("*.py")
                       if not any(x.startswith(".") or x == "__pycache__"
                                  for x in p.relative_to(ROOT).parts))
        cases = [(str(p.relative_to(ROOT)), p.read_text(encoding="utf-8")) for p in files]
        compared, failures = self._check(cases)
        self.assertGreater(compared, 5)
        self.assertEqual(failures, [], "\n\n".join(failures))

    def test_stdlib_sample(self):
        cases = _stdlib_sample()
        compared, failures = self._check(cases)
        self.assertGreater(compared, 200)
        self.assertEqual(failures, [], f"{len(failures)} of {compared} differ:\n\n"
                         + "\n\n".join(failures[:5]))

    def test_huge_default_is_fast(self):
        """A 390 KB default value once took 45 s on the page's main thread."""
        import time
        src = "def f(a=(" + '"",' * 130_000 + ")):\n    pass\n"
        t0 = time.monotonic()
        skel = _skeletons([src])[0]
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(promptx_index._python_outline(skel), promptx_index._python_outline(src))

    def test_privacy(self):
        skel = _skeletons([PRIVACY_SRC])[0]
        self.assertNotIn(SECRET_BODY, skel)
        self.assertNotIn(SECRET_VALUE, skel)
        self.assertIn("API_KEY = ...", skel)
        self.assertEqual(promptx_index._python_outline(skel),
                         promptx_index._python_outline(PRIVACY_SRC))

    def test_no_leaks(self):
        skels = _skeletons(list(LEAK_CASES.values()))
        for name, skel in zip(LEAK_CASES, skels):
            with self.subTest(name):
                self.assertIsNotNone(skel)
                self.assertNotIn(SECRET_BODY, skel)
                self.assertNotIn(SECRET_VALUE, skel)

    def test_no_leaks_in_upload(self):
        """Everything uploaded for a file (skeleton and fallback outline)."""
        page = (ROOT / "server.py").read_text(encoding="utf-8")
        js = page[page.index("function firstLine"):page.index("function jsOutline")]
        driver = ("const MAX_ENTRIES=30;\n" + js + "\nconst fs=require('fs');"
                  "const s=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));"
                  "fs.writeFileSync(process.argv[3],JSON.stringify(s.map(x=>pyUpload(x))));")
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "run.js").write_text(driver, encoding="utf-8")
            (d / "in.json").write_text(json.dumps(list(LEAK_CASES.values()) + [PRIVACY_SRC]),
                                       encoding="utf-8")
            subprocess.run([NODE, str(d / "run.js"), str(d / "in.json"), str(d / "out.json")],
                           check=True, timeout=60)
            outlines = json.loads((d / "out.json").read_text(encoding="utf-8"))
        for name, o in zip(list(LEAK_CASES) + ["PRIVACY_SRC"], outlines):
            with self.subTest(name):
                self.assertNotIn(SECRET_BODY, json.dumps(o))
                self.assertNotIn(SECRET_VALUE, json.dumps(o))


class StoreIndex(unittest.TestCase):
    """The server side of a browser scan: skeletons parsed, never stored."""

    def setUp(self):
        import server
        self.server = server
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(server, "INDEX_DIR", pathlib.Path(self.tmp.name))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def _stored(self, root):
        p = promptx_index.cache_path(root, pathlib.Path(self.tmp.name))
        return json.loads(p.read_text(encoding="utf-8"))["files"]

    def test_parsed_and_not_stored(self):
        regex = {"imports": [], "defs": ["def f(a=1)"], "doc": ""}
        deep = "import sys\nsys.path.insert(0, " + "+".join(["1"] * 3000) + ")\n"
        files = {
            "a.py": dict(regex, skel="import os\ndef f(a):\n    'Doc.'\n    ...\n"),
            "B.PY": dict(regex, skel="def g(x):\n    ...\n"),
            "broken.py": dict(regex, skel="def broken(:\n"),
            "deep.py": dict(regex, skel=deep),
            "hex.py": dict(regex, skel="import sys\nsys.path.append(0x" + "f" * 6000 + ")\n"),
            "notes.md": {"defs": ["# Title"], "skel": "X = 1\n"},
            "odd.py": 5,
        }
        r = self.server.store_index({"root": "/r", "files": files})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(r["exact"], 4)   # a.py, B.PY, deep.py, hex.py
        got = self._stored("/r")
        self.assertFalse(any(isinstance(e, dict) and "skel" in e for e in got.values()))
        self.assertEqual(got["a.py"]["defs"], ["def f(a)  \u2014 Doc."])
        self.assertEqual(got["B.PY"]["defs"], ["def g(x)"])
        self.assertEqual(got["broken.py"]["defs"], ["def f(a=1)"])   # regex outline kept
        self.assertTrue(got["deep.py"]["defs"][0].startswith("sys.path.insert(?)"))
        self.assertEqual(got["notes.md"]["defs"], ["# Title"])

    def test_post_size_limits(self):
        import http.client
        import threading
        srv = self.server.S(("127.0.0.1", 0), self.server.H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            port = srv.server_address[1]
            for length in ("-1", str(self.server.MAX_POST_BYTES + 1)):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                c.putrequest("POST", "/api/lint")
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", length)
                c.endheaders()
                body = json.loads(c.getresponse().read())
                c.close()
                with self.subTest(length):
                    self.assertIn("request size", body.get("error", ""))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
