# Sourced by both the foreground server and the Studio LaunchAgent installer.
QWEN4_MODEL="Qwen4-35B-A3B/UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
if [[ "${LLAMA_SERVE_MODEL:-$QWEN4_MODEL}" == "$QWEN4_MODEL" ]]; then
  LLAMA_SERVE_MODEL="$QWEN4_MODEL"
  : "${LLAMA_SERVE_ALIAS:=qwen4-35b-a3b}"
  : "${LLAMA_SERVE_BIN:=$HOME/.local/opt/llama-qwen4/bin/llama-server}"
  : "${LLAMA_SERVE_HOST:=127.0.0.1}"
  : "${LLAMA_SERVE_PORT:=8082}"
  : "${LLAMA_SERVE_PARALLEL:=2}"
  : "${LLAMA_SERVE_CTX_PER_SLOT:=131072}"
  : "${LLAMA_SERVE_REASONING_EFFORT:=low}"
  : "${LLAMA_SERVE_REASONING_BUDGET:=4096}"
  : "${LLAMA_SERVE_SPEC_TYPE:=draft-mtp}"
  # Matching-prefix caching works independently of this unsupported KV-shift feature.
  : "${LLAMA_SERVE_CACHE_REUSE:=0}"
  : "${LLAMA_SERVE_EXTRA_ARGS=--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0 --cache-ram 8192}"
fi
