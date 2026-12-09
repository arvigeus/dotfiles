# llama.cpp

A local model server for the [Assistant](../../desktop/quickshell/README.md#assistant),
Pip and Pi. It runs only on this machine, starts when one of them needs it and
is never enabled at login. A model loads on its first request and releases its
memory after ten idle minutes; at most two models stay loaded.

| Model | Used for |
| --- | --- |
| `qwen3.5-4b` | Chat with tools, images and thinking; the default |
| `gemma-4-12b` | Chat with tools and images; slower, more capable |
| `spark-x2.6-4b` | Chat with thinking; no tools |
| `kokoro` | Pip's voice |

Download chat models from the Assistant's model list. Project Tools'
**Open Pi** starts the server; choose a model in Pi with `/model`. Pi also lists
other models in the Hugging Face cache (`~/.cache/huggingface/hub`), such as
one downloaded with:

```sh
curl -X POST http://127.0.0.1:9931/models -d '{"model": "owner/repo-GGUF:Q4_K_M"}'
```

Handy commands:

```sh
systemctl --user status llama-server    # running or not
journalctl --user -u llama-server -e    # load errors
curl -s http://127.0.0.1:9931/models | jq '.data[] | {id, status: .status.value}'
```

A different port (`LLAMA_ARG_PORT=…`) or an API key (`LLAMA_API_KEY=…`) goes in
`~/.config/llama/server/environment.conf`; clients read the same file. Restart
the service after changing it.

Loads never download: a model must be downloaded before it can answer.
Downloaded files stay at the revision fetched; delete and download again for a
newer one. See [ARCHITECTURE.md](ARCHITECTURE.md) for the presets, the router's
behaviour and measurements.
