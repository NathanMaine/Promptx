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

# Dropped in this order when a server rejects the request. Ollama turns thinking
# off only for reasoning_effort; vLLM and llama.cpp read chat_template_kwargs.
FIELDS = ("reasoning_effort", "chat_template_kwargs")


def thinking(value):
    """PROMPTX_LOCAL_THINKING as True or False."""
    v = (value or "").strip().lower()
    if v in ("", "off", "false", "0", "no"):
        return False
    if v in ("on", "true", "1", "yes"):
        return True
    raise SystemExit(f"promptx: PROMPTX_LOCAL_THINKING={value!r} must be on or off (or unset).")


def prepare(payload, on):
    """Add the thinking fields to a local request. Returns its time limit."""
    payload["chat_template_kwargs"] = {"enable_thinking": on}
    if not on:
        payload["reasoning_effort"] = "none"
        return 180
    # No reasoning_effort: Ollama rejects a level for a model that cannot think.
    payload["max_tokens"] = max(payload["max_tokens"], 8000)
    return 900


def urlopen(req, timeout):
    """urllib's urlopen. A server that rejects a thinking field is asked again
    without it; a request that has none is sent once."""
    while True:
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = json.loads(req.data)
            field = next((f for f in FIELDS if f in body), None)
            if e.code not in (400, 422) or field is None:
                raise
            print(f"promptx: HTTP {e.code} from the model server; asking again "
                  f"without {field}.", file=sys.stderr)
            del body[field]
            req.data = json.dumps(body).encode()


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
