# Architecture

## Goal

Move execution-adjacent agent work onto a local NVIDIA GPU to reduce
cloud-token spend, while keeping cloud reasoning available behind a
compressed-context handoff.

## Stack

```
agentic CLI / harness
        |
        v
  local-agent-router  (router/, optional)
        |
        |-- :8080 /v1   qwen3.5-4b   -> Qwen3.5-4B  UD-Q4_K_XL
        |
        '-- :8081 /v1   qwen3.5-9b   -> Qwen3.5-9B  UD-Q4_K_XL
                                             (escalate to Codex from here)
```

The router (when running) owns model selection, system-prompt injection,
sampling, schema enforcement, and Codex packet construction. The harness
owns tool execution.

## Why two tiers

A single 7-9B model is either too weak for hard reasoning or too slow for
tight tool loops. Splitting them lets:

- the 4B run hot for the high-frequency, low-ambiguity loop work
  (parsing test output, picking the next inspection command, summarizing logs)
- the 9B handle the stuff where 4B's confidence drops off (multi-file plans,
  ambiguous failures, packet quality review)
- cloud Codex stay on a strict diet of pre-compressed packets

## Why llama.cpp not vLLM

vLLM works well for high-concurrency multi-user serving, but on a single
workstation GPU (10–24 GiB) llama.cpp's `server-cuda` image is a better fit:

- runs GGUF natively (UD-Q4_K_XL dynamic quants)
- supports schema-constrained JSON via `response_format`
- exposes `--cache-type-k q8_0`/`q4_0` for KV quantization without
  long-context-recall regressions
- has low enough runtime overhead to stack or quickly swap containers across GPUs

## Schema-constrained outputs

llama.cpp's server expects the OpenAI structured-outputs envelope, not a flat
schema:

```json
{
  "response_format": {
    "type": "json_schema",
    "json_schema": {
      "name": "AgentDecision",
      "strict": true,
      "schema": { ... }
    }
  }
}
```

Sending `{"type": "json_schema", "schema": ...}` (the simpler form some
inference servers accept) makes llama.cpp ignore the schema silently and
return whatever JSON the model felt like producing. The router and
`tests/agent_decision_schema.py` use the correct envelope.

## Generation defaults

Qwen3.5 enables thinking mode by default. For an execution agent, disable
thinking unless the route explicitly wants deep reasoning.

| Route             | temperature | top_p | top_k | max_tokens | enable_thinking |
| ----------------- | ----------: | ----: | ----: | ---------: | --------------- |
| exec              |        0.20 |  0.80 |    20 |       1024 | false           |
| smart             |        0.30 |  0.80 |    20 |       2048 | false           |
| smart_reasoning   |        0.60 |  0.95 |    20 |       4096 | true            |
| chat              |        0.70 |  0.80 |    20 |       2048 | false           |

Pass non-thinking via `chat_template_kwargs: {"enable_thinking": false}`.
`/think` and `/nothink` soft switches are not officially supported on Qwen3.5.

## Example VRAM budget (10 GiB card)

After driver reservation (~365 MiB), available VRAM is ~9.8 GiB.

| Component                           | Approx |
| ----------------------------------- | -----: |
| 4B UD-Q4_K_XL weights               | ~3.0 GiB |
| 4B 32K KV at q8_0                   | ~0.5 GiB |
| 4B runtime / scheduler              | ~0.7 GiB |
| 9B UD-Q4_K_XL weights               | ~6.0 GiB |
| 9B 16K KV at q8_0                   | ~0.6 GiB |
| 9B runtime / scheduler              | ~0.7 GiB |

Both tiers at full configured context simultaneously: ~11.5 GiB → OOM on a 10 GiB
GPU (while both fit comfortably side-by-side on a 24 GiB GPU).

Mitigation order on tight VRAM:

1. Run `exec` always-on, `smart` on demand (default).
2. Reduce `ctx_size` (e.g. `16384` → `8192`).
3. Drop `kv_type` from `q8_0` → `q4_0`.
4. Use partial GPU/CPU offload (or `n_cpu_moe` for MoE models).

## Bind / network posture

Containers map host `<bind_ip>:<port>` (Tailscale IPv4 by default, or `127.0.0.1`
when `bind = "localhost"`) to the container's `:8080`. There is no LAN or public
listener by default.

## Persistence

GGUF files live on the host under `gguf_dir` (default `~/llm-models/gguf`) and
are bind-mounted read-only at `/models`. Runtime metadata caches in the Docker
named volume `llamacpp-cache`.

## Out of scope (deliberately)

- Multi-user serving — single-developer / small-team agent loop only
- Fine-tuning
- Vision / video input
- Cross-host cluster scheduling — point clients at whichever host runs the model
