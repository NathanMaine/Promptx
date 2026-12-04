#!/bin/bash
# Adds a promptx card to a homelab dashboard that is served by an nginx
# container.
#
# Why this exists: a dashboard served from a container keeps its HTML inside
# the container (or a named volume), not in the host file you may be editing,
# so host-side edits never show up. This script edits the page inside the
# container instead. See docs/deployment.md, "Adding a dashboard tile".
#
# Settings (environment variables):
#   PROMPTX_URL     required: where promptx is reached, e.g. http://my-nas:7331/
#   DASH_PORT       the port the dashboard container publishes (default 8888)
#   DASH_SECTION    text inside the section to add the card to, e.g.
#                   "Automation". Unset or not found: the card goes at the end
#                   of the page body.
#   DASH_HOST_COPY  optional host file to keep in sync with the served page
#   DASH_HOST_OWNER optional owner for that file, e.g. me:users
#
# The card uses a simple "card / chead / desc / open" markup. If your
# dashboard uses different classes, edit CARD below to match.
#
# Run:  sudo PROMPTX_URL=http://my-nas:7331/ bash scripts/add-promptx-tile.sh
#
# Idempotent: re-running it does nothing if the card is already there.

set -euo pipefail

PROMPTX_URL="${PROMPTX_URL:-}"
DASH_PORT="${DASH_PORT:-8888}"
DASH_SECTION="${DASH_SECTION:-}"
DASH_HOST_COPY="${DASH_HOST_COPY:-}"
DASH_HOST_OWNER="${DASH_HOST_OWNER:-}"

if [ -z "$PROMPTX_URL" ]; then
    echo "Set PROMPTX_URL to where promptx is reached, for example:"
    echo "  sudo PROMPTX_URL=http://my-nas:7331/ bash $0"
    exit 1
fi
if [ "$(id -u)" != "0" ]; then
    echo "This needs root (docker access). Run:"
    echo "  sudo PROMPTX_URL=$PROMPTX_URL bash $0"
    exit 1
fi

echo "==> finding the container publishing port $DASH_PORT"
CID=$(docker ps --format '{{.ID}} {{.Ports}} {{.Names}}' | grep -F ":$DASH_PORT->" | awk '{print $1}' | head -1)
if [ -z "${CID:-}" ]; then
    echo "ERROR: no running container publishes $DASH_PORT. Currently running:"
    docker ps --format '  {{.Names}}  {{.Ports}}'
    exit 1
fi
NAME=$(docker inspect -f '{{.Name}}' "$CID" | sed 's|^/||')
echo "    container: $NAME  ($CID)"

echo "==> locating the dashboard page inside it"
SRC=$(docker exec "$CID" sh -c \
    "for d in /usr/share/nginx/html /var/www /app /srv /html; do [ -f \$d/index.html ] && echo \$d/index.html && break; done" || true)
if [ -z "${SRC:-}" ]; then
    echo "ERROR: could not find index.html inside the container."
    echo "Look manually with:  docker exec -it $CID sh"
    exit 1
fi
echo "    file: $SRC"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
docker cp "$CID:$SRC" "$WORK/page.html" >/dev/null

echo "==> adding the card"
python3 - "$WORK/page.html" "$PROMPTX_URL" "$DASH_SECTION" <<'PYEOF'
import html as h
import sys

path, url, section = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, encoding="utf-8") as fh:
    page = fh.read()

# A card from an older version of this script has no data-app marker, but it
# does link to promptx: treat either as already present.
if 'data-app="promptx"' in page or url.rstrip("/") in page:
    print("    already present: nothing to do")
    sys.exit(0)

CARD = (
    '\n  <div class="card" data-app="promptx"><div class="chead"><span class="emoji">\U0001F3AF</span>'
    '<div><p class="cname">promptx</p></div></div>\n'
    '    <p class="desc">Indexes a project and turns a vague request into an explicit '
    'prompt (work orders, small-model stages, specs) so coding agents execute instead '
    'of guessing.</p>\n'
    f'    <a class="open" href="{h.escape(url)}" target="_blank" rel="noopener">Open ↗</a></div>\n'
)

def card_end(start):
    """Index just past the </div> that closes the <div> opening at start."""
    depth, i = 0, start
    while True:
        o, c = page.find("<div", i), page.find("</div>", i)
        if c == -1:
            return -1
        if o != -1 and o < c:
            depth, i = depth + 1, o + 4
        else:
            depth, i = depth - 1, c + 6
            if depth == 0:
                return i


at = -1
if section:
    anchor = page.find(section)
    if anchor != -1:
        # the section runs until the next heading; add after its last card
        nxt = [x for x in (page.find(t, anchor + len(section)) for t in ("<h1", "<h2", "<h3", "<section"))
               if x != -1]
        region_end = min(nxt) if nxt else len(page)
        last = page.rfind('<div class="card"', anchor, region_end)
        if last != -1:
            at = card_end(last)
if at == -1:
    at = page.rfind("</body>")
if at == -1:
    print("    ERROR: found neither the section nor </body>", file=sys.stderr)
    sys.exit(1)

with open(path, "w", encoding="utf-8") as fh:
    fh.write(page[:at] + CARD + page[at:])
print("    card added")
PYEOF

if grep -q 'data-app="promptx"' "$WORK/page.html"; then
    echo "==> backing up and writing it back"
    docker exec "$CID" sh -c "cp '$SRC' '$SRC.bak' 2>/dev/null || true"
    docker cp "$WORK/page.html" "$CID:$SRC" >/dev/null
    docker exec "$CID" sh -c "nginx -s reload 2>/dev/null || true"

    # keep a host copy in sync, if you keep one, so it is not misleading later
    if [ -n "$DASH_HOST_COPY" ]; then
        cp "$WORK/page.html" "$DASH_HOST_COPY"
        [ -n "$DASH_HOST_OWNER" ] && chown "$DASH_HOST_OWNER" "$DASH_HOST_COPY"
    fi

    sleep 1
    if curl -s -m 10 "http://127.0.0.1:$DASH_PORT/" | grep -q 'data-app="promptx"'; then
        echo ""
        echo "DONE: the promptx card is live on port $DASH_PORT (hard-refresh the page)."
    else
        echo ""
        echo "Written, but port $DASH_PORT is still serving the old page."
        echo "Try:  docker restart $CID"
    fi
else
    echo "Nothing changed."
fi
