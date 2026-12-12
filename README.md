# llmops

**Portable local-LLM ops across NVIDIA GPU hosts.**

One repository, zero external Python dependencies. `llmops` manages `llama.cpp`
Docker containers with VRAM-aware GPU selection, static per-model OpenAI-compatible
endpoints bound to Tailscale (or localhost), speculative decoding, MoE CPU expert
offloading, and an optional routing proxy with spend telemetry.

## Quick start

Requirements: Python 3.11+, Docker with the NVIDIA Container Toolkit, and
`nvidia-smi` (plus `tailscale` if you want automatic Tailscale binding).

```bash
git clone https://github.com/adambloebaum/llmops.git
cd llmops
alias llmops="$PWD/bin/llmops"          # or: uv tool install -e .

llmops host                              # detected GPUs, bind IP, config
llmops models                            # registry with fit-on-this-host indicators
llmops up                                # interactive GPU + model picker
llmops use qwen3.5-9b                    # auto-picks GPU with enough free VRAM
llmops use qwen3.5-9b --draft qwen3.5-0.8b  # speculative decoding
llmops status                            # running containers + endpoints
llmops stop qwen3.5-9b
```

`llmops use` waits for `/health` to turn green and prints the static OpenAI base
URL (`http://<bind-ip>:<port>/v1`).

## Design

- **Model registry (`models.toml`)** — declarative table mapping each model to a
  GGUF filename, static port, minimum VRAM floor, context length, KV cache
  quantization, optional MoE CPU expert offload (`n_cpu_moe` / `cpu_moe`), and
  default `--chat-template-kwargs`. Put machine-specific or private models in a
  gitignored `models.local.toml` overlay, which merges automatically.
- **Per-host config (`hosts/<hostname>.toml`)** — optional overrides for GGUF
  directory, bind policy (`tailscale`, `localhost`, or explicit IP), container
  image, and autostart. Anything omitted is auto-detected from `tailscale ip -4`
  and `nvidia-smi`. Copy `hosts/example.toml` to customize a host (per-host files
  are gitignored).
- **Label-driven containers** — `llmops use` launches `llama.cpp` via `docker run`
  with labels (`llmops.model`, `llmops.gpu`, `llmops.port`, `llmops.draft`, `llmops.draft-max`), so
  `status`, `logs`, and `stop` stay decoupled from rigid `docker-compose` service
  files across N models × M GPUs.
- **No surprise auto-start** — nothing runs in the background unless you start it
  explicitly (or opt in with a systemd unit ordered `After=tailscaled.service`).

## Repository layout

```
.
├── models.toml                 vetted model registry (static ports + VRAM floors)
├── hosts/
│   └── example.toml            per-host override template
├── llmops/                     stdlib-only Python CLI package
│   ├── cli.py
│   ├── host.py
│   ├── registry.py
│   └── runner.py
├── bin/llmops                  executable CLI shim
├── router/                     optional OpenAI-compat routing proxy (:8090) + telemetry
├── bench/                      concurrency benchmark + cloud-equivalent spend report
├── docs/                       CLI reference + two-tier architecture rationale
├── skills/add-model/           in-repo agent skill for resolving & registering GGUFs
├── scripts/                    helper scripts (router launcher, skill symlink installer)
└── tests/                      offline unit tests + live endpoint smoke/schema checks
```

## Multi-GPU & multi-host

- **Reuse.** `llmops use <model>` checks the running container first. The port,
  any pinned GPU, draft model and draft limit must match. To change settings,
  run `llmops stop <model>` and repeat the command.
- **Multi-GPU.** New launches pick the GPU with the most free VRAM that
  satisfies `min_vram_gb`. Pass `--gpu N` to pin a specific device. Multiple
  models run side-by-side on separate ports and containers.
- **Multi-host:** Clone the repo on each GPU box. Each host advertises its static
  model endpoints over Tailscale (never exposed to the public LAN).

## Optional routing proxy (`router/`)

`router/` is a stdlib HTTP server (`:8090`) that fronts the model containers behind
a single OpenAI-compatible URL with per-route system prompts, strict JSON-schema
enforcement with one retry, and JSONL request telemetry (`router/logs/router.jsonl`).

```bash
./scripts/run-router.sh
python3 bench/spend_report.py --by route
```

## Client configuration

Point any OpenAI-compatible client (Codex, Continue, Cursor, Zed, OpenCode, etc.)
at the output of `llmops endpoint <model>`:

- **Base URL:** `http://<bind-ip>:<port>/v1` (or `:8090/v1` via the router)
- **Model:** the `alias` from `models.toml`
- **API key:** any non-empty string (e.g. `local`)

## Tests

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

Live endpoint smoke and structured-output tests (require a running container):

```bash
python3 tests/smoke_exec.py
python3 tests/agent_decision_schema.py
```

## Documentation

- [`docs/cli.md`](docs/cli.md) — full CLI reference and host setup
- [`docs/architecture.md`](docs/architecture.md) — two-tier routing, llama.cpp vs. vLLM, structured-output envelope, and VRAM budgeting
- [`CHEATSHEET.md`](CHEATSHEET.md) — day-to-day commands, speculative decoding, benchmarks, and troubleshooting

## License

[MIT](LICENSE)
