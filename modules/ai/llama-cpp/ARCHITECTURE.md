# llama.cpp

The module installs Arch's `llama-cpp` with the `ggml-vulkan` backend and
configures the packaged user unit `llama-server.service` as a router: one
loopback HTTP server that starts a child `llama-server` per model on demand.
Clients are the [Assistant](../../desktop/quickshell/ARCHITECTURE.md#assistant),
[Pip](../../desktop/quickshell/ARCHITECTURE.md#companion) and
[Project Tools](../../dev/tools/projects/ARCHITECTURE.md#ai). Nothing runs
until something uses it, and it stops itself once idle.

## Lifecycle

llama-server has neither socket activation nor an idle exit, so three user
units around the packaged one provide them:

- `llama-server-proxy.socket` (enabled, `sockets.target`) listens on
  `127.0.0.1:9931`, the address every client uses. Only systemd holds it.
- The first connection starts `llama-server-proxy.service`, a
  `systemd-socket-proxyd` to the router's own listener on `127.0.0.1:9930`. It
  requires the router and is `BindsTo=` it, so it stops whenever the router
  does and the socket takes the next connection. Its `ExecStartPre=` waits for
  the router's `/health`: the packaged unit is `Type=simple`, active before it
  listens, and an `ExecStartPost=` in the router's sandbox fails at
  `226/NAMESPACE` (a second process cannot join its namespaces in the user
  manager).
- `llama-server-idle.service`, pulled in by the router (`Wants=`) and bound to
  it, runs `/usr/local/lib/llama-server/idle.py watch 9930`. Every 30 s it reads
  `GET /models`, which never wakes a model. Once no instance is `loading`,
  `loaded` or `downloading` for a whole poll, and the router has run for at least
  the presets' `sleep-idle-seconds`, it stops `llama-server.service`. An unused
  start stops after ten minutes; after use it stops a poll after the last model
  falls asleep, about ten minutes after the last request. A download in progress
  keeps it running, whether or not a client watches. A failed read never stops it.

Clients also start the unit directly (`systemctl --user start`) for explicit
actions and wait for it to answer. Their read-only status checks must not
connect while the router is stopped, because the socket would start it: they
check `llama-server.service` first and stay off the port while it is inactive
and the socket listens. Without the socket (not installed or disabled), they
probe the port as before, so a server started by hand still works.

## Service

`/etc/systemd/user/llama-server.service.d/desktop.conf` replaces `ExecStart`:

- `--models-preset /etc/llama/server/models.ini` selects the curated catalogue.
- `--no-ui` disables the bundled web app. Built-in server tools, the agent mode
  and the MCP CORS proxy are off by default and stay off.
- `--models-max 2` keeps a chat model and Pip's voice loaded together; a third
  load evicts the least recently used instance. `--models-memory-margin 1024`
  leaves 1 GiB of device memory free when the router fits a load.
- `--metrics` exposes `/metrics`, which is how clients tell a busy instance from
  an idle one.
- `--host 127.0.0.1 --port 9930` is the internal listener behind the socket.

The packaged unit sandboxes the process with `ProtectHome=tmpfs` and exposes
only its `CacheDirectory=` entries under systemd's `%C`, which is `~/.cache`
even though the session's `XDG_CACHE_HOME` points elsewhere. The drop-in
therefore sets `HF_HUB_CACHE=%C/huggingface/hub` and
`MESA_SHADER_CACHE_DIR=%C/mesa_shader_cache`; without them the router sees no
models and recompiles Vulkan shaders on every start. Everything outside the
cache directories stays hidden from the server. The unit's optional
`EnvironmentFile=%E/llama/server/environment.conf` may set `LLAMA_API_KEY`;
the idle watcher reads it too. Clients parse the same file (simple `KEY=VALUE`,
optional quotes), always connect to `127.0.0.1` and bypass proxies and
redirects. They also read `LLAMA_ARG_PORT` there as their port (default 9931);
the router ignores it because `--port` on the command line wins. Moving the
port therefore takes a socket drop-in with the new `ListenStream=` as well.

On the Zephyrus, the [hardware module](../../hardware/devices/zephyrus/ARCHITECTURE.md)
adds `zephyrus-gpu.conf`, which pins Vulkan to the RX 6800S through Mesa's
device-select layer. Without it the router splits layers across the iGPU and
the dGPU. In Eco mode, when the dGPU is absent, Mesa falls back to the default
device.

## Presets

For model intake, evaluation and tuning, start with
`modules/ai/model-eval/AGENTS.md` in the companion `dotfiles-private` checkout.
That directory contains the profiles, guarded runner, fixtures, verdicts and
private results. Add a desktop preset only after recording its measured
capabilities and limitations; do not put prompts or raw traces in this repo.

`/etc/llama/server/models.ini` is the catalogue. Section names are the stable
model IDs that clients store in their preferences; renaming one forgets those
choices. `[*]` applies to every preset and to cached models without a preset:

- `offline = true`: a load never fetches files. Downloads happen only through
  `POST /models`, which clients call explicitly. Without it, the first load of a
  model with a missing projector silently downloaded it during a chat request.
- `sleep-idle-seconds = 600`: an idle instance unloads its weights and KV cache;
  its next request reloads it. Status reads (`/models`, `/props`, `/metrics`,
  `/health`) neither wake it nor reset the timer.
- `dedup-cache-models = true`: the cache entry for a preset's files is hidden
  once downloaded, so each model is listed once.

Keep the [Assistant card](../../desktop/quickshell/ARCHITECTURE.md#assistant)
in sync with each chat reference. Compare candidate workloads with the
closest existing preset. Prefer a replacement when it covers the same role
and has a measured advantage. Keep a separate entry when it serves a
distinct language, device budget or workflow. Download size should reflect
the router transfer, including any projector it fetches for a text-only preset.

Tags are the contract with clients: `chat` marks a model for the Assistant and
Pip, `tools` enables tool calling, `vision` accepts images, `reasoning` has a
thinking switch and `speech` marks Pip's voice. `default` marks the chat model
clients list first and fall back to when a stored choice no longer exists. `c` sets the context window;
without it the router fits the largest window that fits free memory.

### Single-session presets

The 64k Qwen4 preset shares the coding weights but disables automatic projector
loading, uses one slot, caps host prompt caching at 512 MiB and disables
reasoning. Its 26 CPU expert layers and lazy embedding placement are important.
The larger window is for long text tasks. Short coding accuracy has been
inconsistent. GPT-OSS uses native MXFP4, one 32k slot, low reasoning effort
and automatic fitting with a 1024 MiB target. Only advertise chat because
desktop actions and handling rejected operations have been unreliable.

Both can approach the 8 GiB device limit even alone. Avoid concurrent inference
when testing. The training context reported by the catalogue can exceed the
active window. Read the loaded instance's generation settings via `/props`.
See the private model evaluation verdicts for workload and memory details.

Ministral 3 8B and BgGPT 4 27B are optional 16k text presets. Both use one
slot and skip loading a projector. The router still fetches a projector for
Ministral. Keep BgGPT on `load-mode = dio` to limit page cache pressure.
Its automatic loading mode exceeded the host swap guard. The direct read
runs fit on AC with one model active. Avoid overlapping with other large
inference jobs.

## Router behaviour relied on

Verified with llama.cpp 1.1.1 (build 12977):

- `GET /models` lists presets and cached models with status (`unloaded`,
  `loading`, `loaded`, `sleeping`, `downloading`, `incomplete`), tags,
  modalities, sidecars and measured memory per device. `context_length` is
  present only once a model's files are complete. `?reload=1` rescans sources.
- `POST /models` takes a Hugging Face reference (`owner/repo:TAG`), not a
  preset name. A preset's download appears as a separate entry under that
  reference. Byte progress is published only as `download_progress` events on
  `GET /models/sse`.
- `POST /models/unload` on a downloading entry cancels it, leaving an
  `incomplete` entry; whether its partial `.downloadInProgress` blob survives
  varied between runs. An interrupted download (the router stopped, a network
  failure) is also `incomplete` and keeps its blob; `POST /models` again resumes
  from it. Deleting the entry removes the partial files.
- `DELETE /models?model=owner/repo:TAG` removes cached files, including a
  preset's (the preset itself is not removable). Afterwards the preset still
  reports `context_length` until a `reload=1` rescan.
- `/props`, `/metrics`, `/apply-template`, `/tokenize` and the OpenAI endpoints
  route by `model` (query or body). `autoload=false` refuses to start an
  instance. A prompt longer than the window fails with HTTP 400
  `exceed_context_size_error` and both token counts.
- `chat_template_kwargs.enable_thinking` switches thinking for templates that
  support it; reasoning streams as `reasoning_content`.
- `POST /v1/audio/speech` with `response_format: pcm` returns signed 16-bit mono
  samples; the rate is in `Content-Type` (`audio/pcm;rate=24000;…` for Kokoro).

Pi 1.8.0's built-in `llama.cpp` provider reads `LLAMA_BASE_URL` and discovers the
router's models after startup. Its command-line `--provider llama.cpp --model …`
fails because that catalogue arrives too late, so Project Tools starts plain `pi`.
In a real Pi session, `qwen4-35b-a3b-coding` stopped with `length` after one
output token following file reads; the server reported about 12,621 input
tokens in its 16,384-token window. Pi 1.8.0 estimates input size and clamps
requested output using a 4,096-token safety margin, with a minimum of one token.
That clamp can explain this stop, although the estimate and request limit were
not captured, so the exact cause is unconfirmed. Use smaller reads or a fresh
session, or the 32,768-token `qwen3.5-9b` preset. Raising Qwen4's context and
the resulting memory and responsiveness cost have not been measured.
Pi also exposes bare Hugging Face cache entries: they inherit router defaults,
not a tested preset. In particular, Inkling 2 Mini loaded that way used a 4,096
token window, less than Pi's prompt. Its evaluated 32,768-token llama.cpp
configuration exceeded the 3 GiB swap guard before returning a chat result, so
it has not been added as a desktop preset.

## Memory and power

amdgpu runtime power management suspends the dGPU within minutes of the last
request even with a model loaded, moving its VRAM to GTT (system memory: 5.4 GB
for `qwen3.5-4b`); the first request afterwards pays about 2 s to migrate it
back. The router's idle sleep then unloads the model and releases that memory
(GTT fell to Kokoro's 0.4 GB). The router process itself holds no device memory.

Measured on the Zephyrus (RX 6800S, 8 GB) with the real unit and the private
evaluation harness, warm medians unless noted. With `qwen3.5-4b`
(UD-Q4_K_XL, 32,768-token window) on the dGPU, first text took 77 ms,
decode ran at 54.7 tokens/s, first text from unloaded took 2.8 s, and device
memory was 5.0 GB. The desktop tools pack passed 6/7 cases; one trial hit the
harness's round cap.

| Preset | Decode | Device memory | Notes |
| --- | --- | --- | --- |
| `qwen3.5-9b` | 20–25 tokens/s | 7.1 GB | 32,768 context; core chat 5/5, desktop tools 7/7, coding v3 6/7 cases |
| `qwen4-35b-a3b` | 23 tokens/s | 7.2 GB | 16,384 context; core chat 5/5 and desktop tools 7/7 cases |
| `gemma-4-12b` | 15 tokens/s | 7.1 GB | Part of the model stays in host memory; about 11 s to load |
| `spark-x2.6-4b` | 40 tokens/s | 5.8 GB | Q8_0 |
| `kokoro` | — | 0.4 GB | 0.38 s per sentence (RTF 0.11); 1.26 s on the CPU |

The `qwen3.5-9b` measurements used unsloth's UD-Q4_K_XL at revision
`3885219b6810b007914f3a7950a8d1b469d598a5`, llama.cpp b12977 and Vulkan on
the RX 6800S. The small evaluation packs do not establish general capability;
Bulgarian and Vietnamese replies need native-speaker review. The tested
configuration uses the router's default placement, not a completed tuning
sweep. Image and thinking controls have not been evaluated for this preset, so
only its chat and tools capabilities are exposed. Desktop responsiveness and
battery impact while it is running have not been measured. A new download can
resolve a newer repository revision and should be evaluated again. Detailed artifact
hashes and results are in the private model-evaluation harness.

The `qwen4-35b-a3b` preset uses unsloth's UD-IQ2_XXS, with the first 26
layers' experts in host memory, the per-layer embedding tensor on the CPU and
lazy loading. This placement and the 2 GiB prompt-cache limit were measured on
the RX 6800S with llama.cpp b12977; other hardware may need different settings.
The tested model revision was `3260a77d6f04ad2a5b227b1915b6a1d148140fad`.
One cold trial reached first text in 6.67 s with files already in the OS page
cache. The language pack passed all trials in five of six cases; its outputs
need native-speaker review. Coding coverage is incomplete; image input, thinking
controls, desktop responsiveness and battery impact remain unmeasured. The
placement has not won a systematic tuning sweep; the model files and projector
are about 23.4 GB. Running it alongside Kokoro or another model has not been
measured.
The tested llama.cpp build has a known Qwen tool-parser issue with a parameter
following an empty parameter (upstream #33752); the small tool pack does not
cover that case.

In longer coding trials, two cases completed but the next was stopped when
system swap use crossed 3 GiB. These samples do not identify which allocation
caused the pressure. The profile needs further memory work before it can be
recommended for sustained coding sessions.

A 128 MiB GPU expert-cache variant passed the same short chat cases but reduced
median decode from 23.4 to 13.1 tokens/s and raised sampled peak VRAM by about
140 MiB. It is disabled in the preset. Longer-context behavior and desktop
responsiveness were not measured in this comparison.

The Pi-only `qwen4-35b-a3b-coding` preset shares these files and changes only
the checkpoint maximum from 32 to four. It passed seven coding cases with two
trials each and per-case restarts; sampled swap stayed below 2.64 GiB. In the
two cases completed with both settings, median time for one rose from 27.8 to
40.9 s and the other fell from 38.8 to 36.6 s. These small, non-interleaved
samples cannot isolate the cause of the difference. The default-checkpoint
coding run stopped on the third case after swap crossed 3 GiB. Long sessions,
desktop responsiveness and battery impact remain unmeasured for both settings.

Time to the first text of a short `qwen3.5-4b` reply, three runs each, model
files in the page cache:

| State | First text |
| --- | --- |
| Model loaded | 0.05 s |
| Router running, model unloaded | 2.5 s |
| Router running, model sleeping (the state ten minutes after use, before the idle stop) | 2.55 s |
| Router stopped, request through the socket | 4.75 s (7.3 s the first time) |

A stopped router costs about 2.2 s more: 0.8 s until it listens, while it scans
presets and the cache, and up to 1.5 s for `--models-memory-margin`'s per-model
memory measurement, which runs once per start in the background and which a
load waits for. A plain `GET /models` through the socket answers after 2.0 s.
While stopped, nothing of the server runs; once it idles, it stops with its
sleeping instances (each kept about 270 MB of host memory) and the router
(about 190 MB).

### Prompt reuse

Each instance keeps recent prompts and processes only what differs from the
longest matching prefix. Hybrid models such as Qwen3.5 cannot roll their state
back to an arbitrary token, only to a context checkpoint, and checkpoints are at
least `--checkpoint-min-step` (8,192 by default) tokens apart. For a prompt of a
few thousand tokens that leaves one checkpoint near its end: a change anywhere
before it reprocesses the whole prompt. Text that changes between requests must
therefore come last in the system message, after the tool definitions that
the Qwen templates put first.

Pip's prompt is about 4,300 tokens, 3,800 of them tool definitions. Its minute
clock used to follow the persona; on `qwen3.5-4b`, each turn in a new minute then
reprocessed everything (0 tokens reused, 7.9–8.6 s of prompt processing) and
the first sentence was synthesized 8.3–9.0 s after the request. With the clock
last (`system_tail`), it reuses about 3,950 tokens, processes the rest in
0.45–1.3 s and has the first sentence's audio ready after 1.05–2.1 s
(synthesis measured after the stream, three conversations of four turns).
Moving the clock into the latest user message reused more but made the model
call tools such as `remember` or `web_search` unprompted in 24 of 40
follow-up turns, against 1 of 40 with the clock last and 5 of 40 before.

`GET /models` answers in 2–10 ms; the Assistant's status operation, including
Python startup, takes 0.2 s. The Mesa shader cache stays at about 7 MB. A
request for another model while one streams waits for that stream to finish,
then evicts idle instances; the running reply is never interrupted. System idle
power was not measured (the laptop was on AC with charging held); the dGPU's
own `runtime_status` shows `suspended` once the router is idle.

## Updates

Arch packages update the server through pacman and Topgrade. Downloaded model
files keep the revision they were fetched at; there is no automatic model
update. Deleting and downloading again fetches the current revision.
