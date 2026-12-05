#!/usr/bin/env python3
"""Run a fixed set of requests through a promptx server's Autopilot and print
what it suggested, how long each took, and anything it dropped.

Usage:
  python3 scripts/autopilot-report.py                       # http://localhost:7331
  python3 scripts/autopilot-report.py http://my-nas:7331
  python3 scripts/autopilot-report.py URL --repeat 3        # spread of timings

The server needs a local vLLM model (PROMPTX_SPARK_VLLM_MODEL). Nothing is
expanded and no settings are saved: Autopilot only suggests.
"""

import argparse
import json
import statistics
import urllib.request

REQUESTS = [
    "rename the variable usr to user in main.py",
    "add a dark mode toggle to the settings page",
    "let users share a todo list with a teammate and edit it together",
    "write a regex that matches US phone numbers",
    "hey can u fix my email: i wanted to tell you that the meeting is moved to tuesday "
    "becuase john is sick",
    "a logo for a coffee shop called Night Owl, moody and minimal",
    "write the requirements for a password reset flow so I can hand them to the dev team",
    "the checkout total is sometimes off by one cent, find and fix it",
    "migrate the whole app from Flask to FastAPI",
    "build a CLI that downloads all my GitHub stars into a CSV; I'll run it with MiniCPM 2B "
    "locally",
    "make it better",
    "which is better for our job queue, Redis streams or RabbitMQ? we need at-least-once "
    "delivery",
]


def ask(base, request):
    body = json.dumps({"request": request, "dir": ""}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/api/autopilot", body,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url", nargs="?", default="http://localhost:7331")
    ap.add_argument("--repeat", type=int, default=1)
    a = ap.parse_args()
    times, errors = [], 0
    for _ in range(a.repeat):
        for q in REQUESTS:
            r = ask(a.url, q)
            if r.get("error"):
                errors += 1
                print(f"ERROR | {q[:60]} | {r['error']}")
                continue
            o = r["opts"]
            times.append(r["seconds"])
            small = " +small" if o["small_model"] else ""
            print(f"{r['seconds']:5.1f}s | {o['shape'] + small:18s} | "
                  f"{','.join(o['addons']) or '-':28s} | {o['plain']}/{o['format']} | "
                  f"dropped {r['dropped']} | {q[:55]}")
    if times:
        print(f"\n{len(times)} answers, {errors} errors | seconds: min {min(times)}, "
              f"median {statistics.median(times)}, max {max(times)}")


if __name__ == "__main__":
    main()
