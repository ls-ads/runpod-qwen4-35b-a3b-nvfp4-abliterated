# Qwen4 NVFP4 on a Runpod RTX 5090

Serve the pinned satellitedown Qwen4-35B-A3B NVFP4 Abliterated v3 checkpoint with qwengine on one Secure Cloud GPU Pod. OpenCode uses the streaming OpenAI Chat Completions API through an SSH tunnel. The first deployment downloads and verifies roughly 47 GB of weights and draft files onto a reusable network volume. Subsequent starts reuse those files.

## Set up and deploy

1. Install Python 3.10+, OpenSSH, Git, and OpenCode locally. Add your **public** SSH key under Runpod account credentials. Copy `.env.example` to `.env` (`Copy-Item .env.example .env` in PowerShell). Fill in `RUNPOD_API_KEY`, `RUNPOD_DATACENTER`, and a fresh `QW_API_KEY`. Keep the private SSH key in your SSH directory and set its path in `.env`. The public checkpoint and drafter normally need no Hugging Face token. [Runpod credentials](https://docs.runpod.io/get-started/credentials.md)
2. Use the GHCR image digest already set in `.env.example`. The **Build inference image** workflow compiles qwengine for Blackwell ahead of time and publishes the image. When upgrading, copy the new digest from the workflow summary into `RUNPOD_IMAGE`. Set `RUNPOD_REGISTRY_ID` if you use a private registry image. [Image builds](https://github.com/ls-ads/runpod-qwen4-35b-a3b-nvfp4-abliterated/actions/workflows/image.yml)
3. Run `python pod.py volume-create` once, or inspect existing volumes with `python pod.py volumes`. Set `RUNPOD_VOLUME_ID` to the chosen volume ID. The Pod and volume must be in the same data center. Start at the default 75 GB Standard tier. [Runpod network volumes](https://docs.runpod.io/storage/network-volumes)
4. Run `python pod.py deploy` to allocate a **billable** Pod. Use `python pod.py status` to monitor provisioning. Run `python pod.py tunnel` once direct SSH becomes available, and leave it open. It obtains the Pod's current SSH host key through the authenticated Runpod control plane and requires that key during SSH. [Runpod direct SSH](https://docs.runpod.io/pods/configuration/use-ssh.md) · [Runpod Pod exec](https://docs.runpod.io/api-reference-v2/pods/run-a-command-in-a-pod.md)
5. In another terminal, run `python pod.py wait --timeout 1800` and then `python pod.py smoke`. The smoke test checks auth rejection, model discovery, streamed text, and a structured tool call using synthetic data.
6. Launch OpenCode in the local directory containing the documents you want it to read, using `python /path/to/this/repo/pod.py opencode`. The launcher sets this Runpod model as the default and small model, disables sharing, and denies shell, edits, web fetch, and web search in its profile. Start in a clean workspace without third-party OpenCode plugins or MCP integrations, and verify the active model with a synthetic document before using private files. [OpenCode custom providers](https://opencode.ai/docs/providers/) · [OpenCode configuration](https://opencode.ai/docs/config/)

Only SSH is published. The API binds to loopback on both ends and also requires its own bearer token. Files stay in your local workspace, while any text OpenCode includes in a request is processed in plaintext by your Pod. OpenCode can retain local session history. Treat your Runpod account, Pod, and laptop as trusted, keep prompts out of troubleshooting logs, and keep documents outside the public repository. The network volume is for public model artifacts. The Hugging Face token, if set, is used by the downloader and removed from the inference process environment.

## Operate the Pod

| Command | What it does |
| --- | --- |
| `python pod.py status` | Shows deployment state and image without printing the Pod environment |
| `python pod.py diagnose` | Reports GPU, driver, VRAM, host RAM, and volume space |
| `python pod.py stop` | Releases compute while keeping the volume |
| `python pod.py start` | Reuses the existing Pod if its GPU becomes available |
| `python pod.py restart` | Restarts the container, keeping the model volume |
| `python pod.py terminate --yes` | Deletes the Pod and leaves the independent volume for redeployment |

After a start or restart, reopen the tunnel and run `wait`. Changes to the image or engine settings in `.env` apply on the next deploy. If start fails because the original GPU is unavailable, terminate that Pod and deploy using the same volume. Check the Runpod console before retrying an ambiguous create failure so you avoid paying for a duplicate. `RUNPOD_STOP_AT` optionally supplies an absolute shutdown deadline on create/start/restart. Refresh it before reusing it. Stopped or deleted Pods can leave an independently billed volume. Delete the volume in the console when finished with its cache. [Runpod lifecycle](https://docs.runpod.io/pods/pod-lifecycle.md) · [GPU availability after stop](https://docs.runpod.io/pods/troubleshooting/zero-gpus)

## Why this deployment

- **Performance.** qwengine reads the native NVFP4 weights on Blackwell, serves streaming and tool calls, and can use the pinned DFlash2 drafter. On a 32 GB GPU it maps the large per-layer embedding table from storage. Runpod advertises about 35 GB system RAM for a 5090 configuration, close to qwengine's 32 GB minimum and below its 64 GB recommendation. Verify actual memory with `diagnose`. Begin at 32K context, FP8 KV (`k8v8`), and 4,096-token prefill chunks. The engine queues concurrent requests behind one active request, so measure queueing before increasing offered load. [qwengine requirements and runtime](https://github.com/satellitedown/qwengine/tree/c1a62a3a3608133bd67b91aabde4379273b08288) · [Runpod GPU inventory](https://www.runpod.io/gpu-models)
- **Cold starts.** The compiled engine ships without weights. Model and draft files are pinned and verified on the first download. Warm starts check the verified cache marker and file sizes instead of rehashing every shard. Test Standard storage first and consider High Performance Storage in a supported location if cold or long-prompt runs indicate I/O pressure. Secure Cloud volume placement constrains which GPUs are available. [Runpod high-performance storage](https://docs.runpod.io/storage/high-performance-storage)
- **Managed Hugging Face cache.** Runpod Cached Models stages Hub artifacts on Serverless hosts when available. Runpod reports that cache downloads are unbilled, and availability is best effort. FlashBoot is also a Serverless mechanism. This repo uses a Pod for SSH-only access and the specific qwengine runtime. A separate Serverless experiment makes sense for sporadic workloads when its endpoint and access model meet your privacy needs. Measure full request delay and cold-start success before switching, and confirm the exact checkpoint revision and DFlash2 availability. [Runpod Cached Models](https://docs.runpod.io/serverless/endpoints/model-caching) · [Runpod cold-start benchmarking](https://www.runpod.io/blog/benchmark-serverless-endpoint-choose-gpu)

## Benchmark

Run GuideLLM 0.9.0 on Linux, macOS, or WSL. Its uvloop dependency prevents a native Windows install. On WSL, run the SSH tunnel and the benchmark in the same WSL environment and use a WSL-readable SSH private key with appropriate permissions. Install once using `python -m venv .venv` and `.venv/bin/pip install -r requirements-benchmark.txt`. Keep the OpenCode session idle during a benchmark. [GuideLLM benchmarking](https://vllm-project.github.io/guidellm/0.9.0/getting-started/benchmark/)

| Command | Load |
| --- | --- |
| `.venv/bin/python benchmark.py short` | 256 input / 128 output budget, one stream |
| `.venv/bin/python benchmark.py coding` | 4,096 input / 256 output budget, one stream |
| `.venv/bin/python benchmark.py document` | 16,384 input / 256 output budget, one stream |
| `.venv/bin/python benchmark.py concurrency` | 4,096 input / 256 output budget at 1, 2, 4, and 8 streams |

Each strategy defaults to 90 seconds. Inputs are synthetic with seed 42 and use the checkpoint's verified tokenizer. Output lengths are budgets and can end earlier at EOS. Save the JSON, CSV, and metadata files under the ignored `benchmarks/` directory. Repeat each workload three times under the same conditions. Use `--reasoning low` for a separate production-like comparison. Benchmark completion is separate from model quality. Use `smoke` and a small set of public or synthetic tasks to track tool-call correctness and answer quality.

- Record p50/p95 time to first token (TTFT), inter-token latency, end-to-end latency, achieved request rate, output tokens/sec, actual token counts, and failed requests. Rising TTFT with longer input points toward prefill or embedding-table I/O. Rising p95 TTFT under more streams with flat throughput points toward queueing. Compare default speculative decoding with `QW_SPEC=mtp` while holding settings and workloads constant.
- For startup, time one clean volume fill separately from at least three cached restarts and three new Pods on the same populated volume. Record the Pod state-change time, cache hit/fill duration and engine start and ready timestamps from logs, and time to successful `wait`. The CLI time includes opening the local tunnel, so reconnect promptly and consistently or use console timestamps for stage comparisons. Keep image digest, storage tier, data center, host RAM, driver, and engine settings with the results.
- Estimate compute cost using the actual Pod hourly rate × billable seconds ÷ 3,600. For sustained traffic, cost per million output tokens is hourly rate × 1,000,000 ÷ (3,600 × achieved output tokens/sec). Add storage and idle charges from Runpod billing. The break-even idle gap before stopping is roughly the next billed startup duration when the GPU rate is the same. Track time to usable service separately because capacity wait affects responsiveness.
