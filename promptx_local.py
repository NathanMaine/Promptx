"""Calling a model server of your own: thinking on or off.

PROMPTX_LOCAL_THINKING applies to local models only, and unset means off: a
thinking model on modest hardware can spend the whole time limit reasoning and
never write the work order.
"""

import json
import socket
import sys
import urllib.error
import urllib.request

def thinking(value):
    """PROMPTX_LOCAL_THINKING as True or False."""
    v = (value or "").strip().lower()
    if v in ("", "off", "false", "0", "no"):
        return False
    if v in ("on", "true", "1", "yes"):
        return True
    raise SystemExit(f"promptx: PROMPTX_LOCAL_THINKING={value!r} must be on or off (or unset).")


def time_limit(on):
    """Seconds to wait. on is None for a hosted model."""
    return 900 if on else 180


def attempts(payload, on):
    """The request bodies to try, best first: a server that rejects one is sent
    the next. on is None for a hosted model, which gets the payload as it is."""
    if on is None:
        return [payload]
    template = {"chat_template_kwargs": {"enable_thinking": on}}
    if on:
        # No reasoning_effort: Ollama rejects a level for a model that cannot
        # think. vLLM refuses a max_tokens that does not fit the model's
        # context, and another server may refuse the field: drop each alone.
        more = dict(payload, max_tokens=max(payload["max_tokens"], 8000))
        return [dict(more, **template), dict(payload, **template), more, payload]
    # Ollama turns thinking off only for reasoning_effort; vLLM and llama.cpp
    # read chat_template_kwargs. A server may reject either one.
    effort = {"reasoning_effort": "none"}
    return [dict(payload, **effort, **template), dict(payload, **template),
            dict(payload, **effort), payload]


def urlopen(url, payload, headers, on, timeout):
    """POST the request, moving down attempts() while the server rejects it."""
    bodies = attempts(payload, on)
    for n, body in enumerate(bodies, 1):
        req = urllib.request.Request(url, json.dumps(body).encode(), headers)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code not in (400, 422) or n == len(bodies):
                raise
            print(f"promptx: HTTP {e.code} from the model server; asking again with "
                  f"different thinking settings.", file=sys.stderr)


def timed_out(exc):
    """The server took the request and did not answer in time. A time-out while
    connecting arrives wrapped in URLError, and is not this."""
    return isinstance(exc, (socket.timeout, TimeoutError))


def hint(on):
    """What to try when a local model ran out of time or tokens."""
    if on:
        return ("PROMPTX_LOCAL_THINKING=on lets the model think, which takes far "
                "longer: unset it, or use a smaller model.")
    return ("PROMPTX_LOCAL_THINKING is off, so the model was asked not to think. If "
            "your server ignores or rejects that, turn thinking off in the server, "
            "or use a smaller model.")
