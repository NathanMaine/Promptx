# Hosting promptx on a NAS or server

Running `server.py` on an always-on box makes promptx a bookmark from any
device on the LAN (phone, laptop, tablet) with no install anywhere else.

Everything you configure lives in one `.env` file, written like
[`.env.example`](../.env.example): API keys, local model servers, which
folders may be scanned. You never edit code to set up a box. Docker Compose and
systemd load that file; `python3 server.py` run by hand reads only the two API
keys from it.

Below, `<server>` is your box's hostname or IP address, and `/srv/promptx` is
wherever you put the repo. Python 3.9 or newer, standard library only: no pip
install step, so a NAS Python you do not control is good enough.

---

## 1. Get the files onto the box

```bash
ssh <server>
git clone https://github.com/NathanMaine/promptx.git /srv/promptx
cd /srv/promptx
```

No git on the box? Copy the repo over. `scp` fails against some NAS SSH
configurations; piping through `cat` always works:

```bash
tar cf - . | ssh <server> 'mkdir -p /srv/promptx && tar xf - -C /srv/promptx'
```

---

## 2. Configure it

```bash
cp .env.example .env
chmod 600 .env          # a NAS share is visible to more people than a laptop
nano .env
```

The settings that matter:

| Setting | What to put there |
|---|---|
| `OPENROUTER_API_KEY` | Your key from [openrouter.ai/keys](https://openrouter.ai/keys). One key covers every OpenRouter model in the picker. |
| `DEEPSEEK_API_KEY` | Optional: enables the DeepSeek V4 Flash option. |
| `PROMPTX_PROJECTS_DIR` | Docker: the folder on this box that holds your projects. Mounted read-only at `/projects` in the container. |
| `PROMPTX_UID`, `PROMPTX_GID` | Docker: the owner of those project files (`id -u`, `id -g`). |
| `PROMPTX_ROOTS` | Without Docker: the folders the server may list and scan, comma-separated. |
| `PROMPTX_LOCAL_LABEL` | What the picker calls your own machine, e.g. `GPU box`. Blank: "Local model". |
| `PROMPTX_SPARK_URL`, `PROMPTX_SPARK_MODEL` | Optional local Ollama server and the model it has loaded. |
| `PROMPTX_SPARK_VLLM_URL`, `PROMPTX_SPARK_VLLM_MODEL` | Optional local vLLM server and the model it has loaded. |
| `PROMPTX_LOCAL_THINKING` | Optional `on` or `off` (default) for the local slots' thinking. `off` sends `reasoning_effort: "none"` and `chat_template_kwargs.enable_thinking: false`; `on` allows 900 s instead of 180. A server that rejects a field is asked again without it. |
| `PROMPTX_HOME_URL` | Optional link back to your dashboard, shown at the top of the page. |
| `PROMPTX_MODELS_FILE` | Optional JSON file that replaces the picker's model list. |

### Local models

The picker has two free local slots, one per engine. Any OpenAI-compatible
server works in either: Ollama, vLLM, LM Studio, llama.cpp.

```bash
PROMPTX_LOCAL_LABEL=GPU box
PROMPTX_SPARK_URL=http://<gpu-host>:11434/v1/chat/completions
PROMPTX_SPARK_MODEL=<model name>
PROMPTX_SPARK_VLLM_URL=http://<gpu-host>:8000/v1/chat/completions
PROMPTX_SPARK_VLLM_MODEL=<model name>
```

**In Docker, `localhost` is the container itself**, not your machine: use the
LAN address of the machine running the model server. The model name must
match what the server has loaded:
`curl -s http://<gpu-host>:8000/v1/models` shows it. vLLM serves one model at
a time, so when you swap models on the box, update the setting and restart
promptx. A slot whose model is not set tells you so on the page instead of
guessing.

### Your own model list

`PROMPTX_MODELS_FILE` points at a JSON list that replaces the built-in picker:

```json
[
  ["google/gemini-2.5-flash-lite", "Gemini 2.5 Flash Lite", "$0.10/M", "Balanced", "The default."],
  ["__local_vllm__", "GPU box (vLLM)", "free", "Local", "My own server."]
]
```

Each entry is `[id, label, cost, strength, description]`. OpenRouter model
ids go to OpenRouter; `deepseek-...` ids go to DeepSeek; `__local_vllm__` and
`__local__` are the two local slots. A malformed file stops the server at
startup with a message saying what is wrong. In Docker, mount the file (an
example line is commented out in `docker-compose.yml`) and set
`PROMPTX_MODELS_FILE=/app/models.json`; a path that only exists on the host
makes the container exit and restart over and over.

---

## 3. Run it with Docker (recommended)

The code is baked into an image tagged with the version (`promptx:0.10.0`), so
update and rollback are a tag change, never hand-copied files. Keys enter via
`env_file`, the index persists in `./.index`, and project folders are mounted
**read-only**.

```bash
cd /srv/promptx
mkdir -p .index && sudo chown 1000:1000 .index   # use your PROMPTX_UID:PROMPTX_GID
docker compose up -d --build
curl -s localhost:7331/api/version    # {"version": "0.10.0", ...}
```

Create `.index` before the first start, owned by the user in `PROMPTX_UID` /
`PROMPTX_GID`: if Docker creates it, it belongs to root and the container
cannot save indexes or presets.

Compose also sets a healthcheck on `/api/version`, a read-only root
filesystem and `no-new-privileges`: an unauthenticated LAN server should be
the most boxed-in thing on the box.

---

## 4. Or run it with systemd

Without Docker, set `PROMPTX_ROOTS` in `.env`, then install the unit after
replacing its placeholders (the user that owns your project files and the
repo path):

```bash
sudo cp systemd/promptx.service /etc/systemd/system/
sudo nano /etc/systemd/system/promptx.service   # User=, Group=, WorkingDirectory=, ExecStart=, ReadWritePaths=
sudo cp .env /etc/promptx.env && sudo chmod 600 /etc/promptx.env
sudo systemctl daemon-reload
sudo systemctl enable --now promptx
systemctl status promptx --no-pager
```

The unit reads `/etc/promptx.env` through `EnvironmentFile=` (root-owned,
mode 600), so the key is not in the unit itself.

Do not skip a boot-time mechanism. It is easy to start promptx with `nohup`,
confirm it works, and forget, until the box reboots months later and the
bookmark stops answering. If the box has no systemd
(`[ -d /run/systemd/system ] || echo none`), use its own task scheduler with
a boot trigger, or Docker with `restart: unless-stopped`.

### Pick ONE autostart mechanism

If you install the systemd unit **and** run the container, they race for the
port on every boot. Whichever wins, the other fails with
`bind: address already in use`, and because one of them did start, the page
answers and the conflict looks like success. Check before adding a second:

```bash
systemctl is-enabled promptx 2>/dev/null   # unit installed?
docker ps -a --filter name=promptx         # container installed?
```

---

## 5. Confirm

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://<server>:7331/
```

`200` means you are done. Open `http://<server>:7331/` and bookmark it.

---

## Updating

Every release carries a version: `VERSION` at the repo root, shown by
`promptx --version`, in the page footer, in the startup log line, and at
`GET /api/version`. Check it after every update; it shows which release the
box is running.

**Docker:**

```bash
cd /srv/promptx && git pull
docker build --build-arg VERSION="$(cat VERSION)" -t "promptx:$(cat VERSION)" .
# set the image: line in docker-compose.yml to the new tag, then:
docker compose up -d --no-build
curl -s localhost:7331/api/version
```

`VERSION` changes only at a release. If you build from `main` between releases,
the tag and `/api/version` still show the last release, and the build takes over
the old image's tag, so there is nothing to roll back to. Add the commit to the
tag instead: `"promptx:$(cat VERSION)-$(git rev-parse --short HEAD)"`.

**systemd:**

```bash
cd /srv/promptx && git pull
sudo cp .env /etc/promptx.env && sudo chmod 600 /etc/promptx.env   # if you changed .env
sudo systemctl restart promptx
curl -s http://localhost:7331/api/version
```

The unit reads `/etc/promptx.env`, not `.env`: after any settings change,
copy it again before restarting, or the old values stay in effect.

To restart without a password each time, install
[`systemd/50-promptx-restart.rules`](../systemd/50-promptx-restart.rules) in
`/etc/polkit-1/rules.d/` (root-owned, mode 644) with its `subject.user` set to
the unit's `User=`. It lets that user start, stop and restart exactly this unit and nothing
else.

New settings in a release are listed in [CHANGELOG.md](../CHANGELOG.md);
compare your `.env` with `.env.example` after updating.

## Rolling back

**Docker:** put the previous tag back in `image:`, then

```bash
docker compose up -d --no-build
```

`--no-build` matters: the compose file also has a `build:` section, so
without it a missing old image would be rebuilt from the current code and
tagged with the old version. With it, a missing image fails loudly. Keep the
last two images until you are sure.

**systemd:** `git checkout v0.5.0 -- .` (or the tag you want), then restart.
Presets work across versions. A map scanned by 0.9.2 or earlier shows file names
only until you rescan the folder; push again for pushed maps.

---

## Security

**There is no authentication.** Anyone who can reach the port can spend your API
keys (with any model, listed or not), scan folders under the project roots, and
read or overwrite stored maps and presets. The server does not check where a
request comes from, so a hostile web page open in a browser on your network may
be able to do the same.

- LAN only. Do not port-forward it, and do not put it behind a reverse proxy
  without auth. Off the LAN, use a VPN (Tailscale, WireGuard).
- Keep the scannable folders narrow: `PROMPTX_PROJECTS_DIR` or
  `PROMPTX_ROOTS` is the only thing standing between the API and a directory
  listing of the box.
- `chmod 600` the `.env`. On some NAS systems a copy of a file does not keep
  its permissions, so check backups of it too.
- The indexer skips dot-files such as `.env`, and records only key names from
  config files, never values. It does send, as written, the first non-heading
  line of each text or Markdown file and JavaScript or TypeScript `function`
  signatures, default values included.

---

## Adding a dashboard tile

If you keep a homelab dashboard,
[`scripts/add-promptx-tile.sh`](../scripts/add-promptx-tile.sh) adds a promptx
card to a containerized nginx dashboard. It was written for one specific
setup: read it and adjust the addresses and paths before running it.

**The trap it exists to solve:** a dashboard served by a Docker container
keeps its HTML in a **named volume**, not on the host where you wrote it.
Editing the host-side file appears to work (the file changes, the backup is
made) and the served page never updates. Two things make it hard to see:

1. Docker volumes usually live in a **root-only** directory. Filesystem
   searches run as a normal user skip it silently, because
   `find ... 2>/dev/null` hides the permission errors.
2. The served file is often named `index.html`, not the name you edited.

Diagnosing it takes one command: write a *new* file into the directory you
believe is the web root, and ask the server for it.

```bash
echo hi > /path/you/think/is/webroot/probe.html
curl -o /dev/null -w '%{http_code}\n' http://<server>:<dashboard-port>/probe.html
```

`404` means it is not the web root, however many correctly named files live
there. With Docker access the answer is immediate:

```bash
docker inspect <container> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'
```

The edit itself is `docker cp` out, modify, `docker cp` back, then restore the
file's ownership (`docker cp` writes as root).

To manage containers without `sudo`, add yourself to the `docker` group. On
UGREEN's UGOS, `usermod` does not exist; use `gpasswd`:

```bash
sudo gpasswd -a "$USER" docker   # then log out and back in
grep '^docker:' /etc/group       # your username should be after the last colon
```

The `docker` group is effectively root on that host, since it can mount the
host filesystem into a container. Grant it knowingly.
