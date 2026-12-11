# llama.cpp

A local model server for the [Assistant](../../desktop/quickshell/README.md#assistant),
Pip and Pi. It runs only on this machine and nothing of it runs until you use
it: sending a message, talking to Pip, starting Pi or pressing **Start
llama.cpp** starts it. A model loads on its first request and is released after
ten idle minutes, when the server stops too; at most two models stay loaded.
The first message after that takes about 5 s instead of 2.5 s.

| Model | Used for |
| --- | --- |
| `qwen3.5-4b` | Chat with tools, images and thinking; the default |
| `qwen3.5-9b` | Chat with tools; also useful for coding |
| `qwen4-35b-a3b` | Larger chat model with tools; about 23.4 GB to download, with swap pressure during coding |
| `gemma-4-12b` | Chat with tools and images; slower, more capable |
| `spark-x2.6-4b` | Chat with thinking; no tools |
| `kokoro` | Pip's voice |

Download chat models from the Assistant's model list. In Pi, opened with
Project Tools' **Open Pi**, use `/llama` to load a model and `/model` to select
it. `/llama` also lists other models already in the Hugging Face cache
(`~/.cache/huggingface/hub`); those entries may lack settings suitable for Pi.
Choose a named preset such as `qwen3.5-9b` or `qwen4-35b-a3b-coding` for
coding. After downloading Qwen4, its
`qwen4-35b-a3b-coding` preset uses fewer context checkpoints: it completed the
coding evaluation under the memory guard, though one short case took longer
than with the chat preset.

Handy commands:

```sh
systemctl --user status llama-server    # running or not
systemctl --user stop llama-server      # stop now; the next use starts it again
journalctl --user -u llama-server -e    # load errors
curl -s http://127.0.0.1:9931/models | jq '.data[] | {id, status: .status.value}'
```

Any connection to port 9931, including `curl`, starts the server. An API key
(`LLAMA_API_KEY=…`) goes in `~/.config/llama/server/environment.conf`; clients
read the same file. Stop the service after changing it.

Loads never download: a model must be downloaded before it can answer.
Downloaded files stay at the revision fetched; delete and download again for a
newer one. See [ARCHITECTURE.md](ARCHITECTURE.md) for the presets, the router's
behaviour and measurements.
