# Lemonade

The module declares Python for Lemonade's ROCm wheel installer. Arch's Python
package supplies `venv` and its bundled pip; Lemonade owns the downloaded ROCm
runtime and backend binaries. The AMD GPU module supplies the Vulkan driver.

## Updates

The module contributes a Topgrade custom command, `lemonade-update`. It targets
the local user service, starts it on demand and reads the configured port and
API keys without shell evaluation. It refuses root execution and an active
system instance. Explicit loopback CLI options disable discovery of other servers.

After a server package upgrade, the helper restarts the user service only when
no model is busy, streaming or pinned, no download is active and model sync is
idle. Idle loaded models are released by that restart. Otherwise it reports the
stale server and asks for a retry after a manual restart; `--check` never restarts.

Backend selection uses `/v1/system-info`: only `update_required` and
`update_available` entries are installed, through native `lemonade backends
install RECIPE:BACKEND`. New, unsupported and externally managed backends are
left alone. The helper rechecks pending states because Lemonade can retain an
older backend after a failed download while returning success.

`lemonade update-models --wait` updates existing downloaded models through
Lemonade's native sync workflow, keeping its failure reporting and live progress.
This does not select new model families or quantizations or enable updates at
server startup. `lemonade-update --check` lists pending backends and invokes the
native model update preview. Backend failures do not prevent the model step;
either kind of failure makes the Topgrade command fail.
