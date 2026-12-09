# llama.cpp

The module installs Arch's `llama-cpp` with the `ggml-vulkan` backend and
configures the packaged user unit `llama-server.service` as a router: one
loopback HTTP server that starts a child `llama-server` per model on demand.
Clients are the [Assistant](../../desktop/quickshell/ARCHITECTURE.md#assistant),
[Pip](../../desktop/quickshell/ARCHITECTURE.md#companion) and
[Project Tools](../../dev/tools/projects/ARCHITECTURE.md#ai). The unit is never
enabled; each client runs `systemctl --user start` and waits for the listener.
Nothing stops it automatically, and none of the clients stop it as a side effect.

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

The packaged unit sandboxes the process with `ProtectHome=tmpfs` and exposes
only its `CacheDirectory=` entries under systemd's `%C`, which is `~/.cache`
even though the session's `XDG_CACHE_HOME` points elsewhere. The drop-in
therefore sets `HF_HUB_CACHE=%C/huggingface/hub` and
`MESA_SHADER_CACHE_DIR=%C/mesa_shader_cache`; without them the router sees no
models and recompiles Vulkan shaders on every start. Everything outside the
cache directories stays hidden from the server. The unit's optional
`EnvironmentFile=%E/llama/server/environment.conf` may set `LLAMA_ARG_PORT`
or `LLAMA_API_KEY`. Clients parse the same file (simple `KEY=VALUE`, optional
quotes), always connect to `127.0.0.1` and bypass proxies and redirects.

On the Zephyrus, the [hardware module](../../hardware/devices/zephyrus/ARCHITECTURE.md)
adds `zephyrus-gpu.conf`, which pins Vulkan to the RX 6800S through Mesa's
device-select layer. Without it the router splits layers across the iGPU and
the dGPU. In Eco mode, when the dGPU is absent, Mesa falls back to the default
device.

## Presets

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

Tags are the contract with clients: `chat` marks a model for the Assistant and
Pip, `tools` enables tool calling, `vision` accepts images, `reasoning` has a
thinking switch and `speech` marks Pip's voice. `default` marks the chat model
clients list first and fall back to when a stored choice no longer exists. `c` sets the context window;
without it the router fits the largest window that fits free memory.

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

## Memory and power

amdgpu runtime power management suspends the dGPU within minutes of the last
request even with a model loaded, moving its VRAM to GTT (system memory: 5.4 GB
for `qwen3.5-4b`); the first request afterwards pays about 2 s to migrate it
back. The router's idle sleep then unloads the model and releases that memory
(GTT fell to Kokoro's 0.4 GB). The router process itself holds no device memory.

Measured on the Zephyrus (RX 6800S, 8 GB) with the real unit and the private
evaluation harness, warm medians unless noted. Pinning both engines to the dGPU,
`qwen3.5-4b` (UD-Q4_K_XL, 32,768-token window) compared with Lemonade 2026.50.7's
Vulkan backend on the same files:

| `qwen3.5-4b`, core chat pack | Router | Lemonade |
| --- | --- | --- |
| First text | 77 ms | 89 ms |
| Decode | 54.7 tokens/s | 56.3 tokens/s |
| First text from unloaded (includes load) | 2.8 s | 4.6 s |
| Device memory | 5.0 GB | 4.9 GB |
| Desktop tools pack | 6/7 cases (one trial hit the harness's round cap) | 7/7 |

| Preset | Decode | Device memory | Notes |
| --- | --- | --- | --- |
| `gemma-4-12b` | 15 tokens/s | 7.1 GB | Part of the model stays in host memory; about 11 s to load |
| `spark-x2.6-4b` | 40 tokens/s | 5.8 GB | Q8_0 |
| `kokoro` | — | 0.4 GB | 0.38 s per sentence (RTF 0.11); 1.26 s on the CPU |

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
