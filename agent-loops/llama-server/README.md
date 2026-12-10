# Mac Studio local inference

Pi and other OpenAI-compatible clients use `qwen4-35b-a3b` at
`http://100.77.197.1:8080/v1`. The render-priority gateway owns that tailnet
endpoint and forwards admitted requests to llama.cpp on `127.0.0.1:8082`.

The Studio has an M4 Max with 40 GPU cores and 128 GiB of unified memory. It
loads the text-only configuration of Unsloth's Qwen4-35B-A3B UD-Q4_K_M in two
GGUF shards (about 33 GiB on disk). The second shard holds the learned n-gram
embedding table and is memory-mapped. Two sessions share the model and each has
a 131,072-token context. The gateway reduces concurrency while rendering and
pauses inference under memory pressure.

## Install on the Studio

Run from the Studio's runtime checkout. Preparation downloads and checks the
two GGUF shards and the official macOS arm64 llama.cpp runtime. It verifies
existing model files on subsequent runs. The runtime lives alongside Homebrew.
The installer restarts the registered backend, so check for active sessions and
keep the previous plist before switching models.

```bash
cd ~/agent-runtime/just-understanding-data/agent-scripts
python3 agent-loops/llama-server/prepare-qwen4.py
curl -fsS http://100.77.197.1:8080/healthz
curl -fsS http://127.0.0.1:8082/slots
cp ~/Library/LaunchAgents/com.jud.llama-server.plist \
  "state/llama-server/previous-$(date +%Y%m%d-%H%M%S).plist"  # existing install
./scripts/install-launchd-tasks.sh --task llama-server
```

The pinned sources and SHA-256 digests are in `prepare-qwen4.py`.
`qwen4-profile.sh` specifies the runtime, alias, and server settings used by
both foreground tests and launchd. The reasoning effort defaults to `low`
with a 4,096-token reasoning budget. Requests can select a Qwen4-supported
effort. The client output limit also has to leave room for the answer.

Qwen4 uses its embedded prediction head to draft up to two tokens at a time.
To disable drafting and reinstall only this backend, run
`LLAMA_SERVE_SPEC_TYPE=none ./scripts/install-launchd-tasks.sh --task llama-server`.
Rerun the installer without the override to restore two-token drafting.

[Qwen4 speculative decoding](https://unsloth.ai/docs/models/qwen4#mtp-speculative-decoding)

[Qwen4 model card](https://huggingface.co/Qwen/Qwen4-35B-A3B) ·
[Quantized weights](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/3260a77d6f04ad2a5b227b1915b6a1d148140fad/UD-Q4_K_M) ·
[llama.cpp runtime](https://github.com/ggml-org/llama.cpp/releases/tag/b13146)

## Verify

```bash
curl -fsS http://100.77.197.1:8080/v1/models
curl -fsS http://100.77.197.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen4-35b-a3b","messages":[{"role":"user","content":"What is 12 times 12?"}],"max_tokens":512}'
curl -fsS http://127.0.0.1:8082/slots
```

The model list should show `qwen4-35b-a3b` and the private slot endpoint
should show two entries with `n_ctx` equal to 131072 each. Run a real Pi
tool call through the gateway to verify the complete client path. The gateway
returns HTTP 429 or 503 when host admission is restricted. Inspect its
`/healthz` response for the active count, capacity and reason.

## Operations

The LaunchAgent is `com.jud.llama-server`. Logs are under
`state/llama-server/logs/`. To release memory for maintenance, touch
`state/llama-server/disabled` and run
`launchctl kill TERM gui/$(id -u)/com.jud.llama-server`. Remove the marker to
allow launchd to restart it.

To roll back, boot out the backend, wait for its launchd entry to disappear,
then restore and bootstrap the saved plist. Keep its referenced runtime and
GGUF shards until the new service has passed its checks.
