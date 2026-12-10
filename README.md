# Qwen4 NVFP4 on a Runpod RTX 5090

Serve the pinned satellitedown Qwen4-35B-A3B NVFP4 Abliterated v3 checkpoint with qwengine on one Secure Cloud GPU Pod. OpenCode uses the streaming OpenAI Chat Completions API through an SSH tunnel. The first deployment downloads and verifies roughly 47 GB of weights and draft files onto a reusable network volume. Subsequent starts reuse those files.

## Experimental vLLM vision runtime

The `experiment/vllm-vision` branch serves the same pinned NVFP4 checkpoint with vLLM. It links the verified model shards already on the mounted volume, downloads the pinned processor and tokenizer metadata, and keeps the existing SSH and inference credentials. The initial profile uses 8,192 context tokens, one active sequence, up to two images per prompt, and eager execution. Video input is disabled for this test.

1. Keep the existing `.env` and the original qwengine digest in `RUNPOD_IMAGE`.
2. Get the image digest from the **Build vLLM vision image** action and run `python vision.py switch ghcr.io/ls-ads/runpod-qwen4-35b-a3b-nvfp4-abliterated@sha256:<digest>`. This updates the current Pod and interrupts service while the container changes. The GPU and attached model volume are reused.
3. Reopen `python pod.py tunnel`. In a second terminal, run `python pod.py wait --timeout 1800` and `python vision.py smoke`. The smoke test checks authenticated text, one small image, one larger image, two images, and the configured image-count limit using generated color swatches.
4. Launch the image-enabled profile with `python vision.py opencode` from the directory containing the files you want OpenCode to see. Use `python vision.py restore` to restore the original image, then reopen the SSH tunnel.

The live RTX 5090 test in `EUR-NO-1` passed authentication, text, a 64×64 PNG, a 1024×1024 PNG, and two PNGs. The third attachment returned HTTP 400 as configured. The built image used digest `sha256:73bf5e873bea1e50f6cef2199c8963c6cc284c978325b0128478d7f1010fa02d`. The first switch took about 13½ minutes from the image change to the readiness check, including the container pull, four weight shards, and GPU kernel compilation. This smoke test covers color recognition and API limits using synthetic inputs. [Image build](https://github.com/ls-ads/runpod-qwen4-35b-a3b-nvfp4-abliterated/actions/runs/48662672089) · [vLLM Qwen4 recipe](https://recipes.vllm.ai/Qwen/Qwen4-35B-A3B)

## Set up and deploy

These steps were tested from Windows PowerShell with Python 3.10+, Git, OpenSSH, and OpenCode. Run the commands from the repository folder. On Linux or macOS, use `cp` for the `.env` copy and `cat` to display the public key.

### 1. Clone and set up credentials

```powershell
git clone https://github.com/ls-ads/runpod-qwen4-35b-a3b-nvfp4-abliterated.git
cd runpod-qwen4-35b-a3b-nvfp4-abliterated
Copy-Item .env.example .env
```

If you already have a checkout, use its existing folder. Preserve an existing `.env`. Git ignores this file.

| Entry | Where it comes from | What it does |
| --- | --- | --- |
| `RUNPOD_API_KEY` | Runpod Console → Settings → API Keys | Manages the Pod and volume and lets the CLI retrieve the Pod’s SSH host key. |
| `SSH_KEY_PATH` | Path to the existing local OpenSSH private key. On Windows, `~/.ssh/id_ed25519` resolves to `C:\Users\<you>\.ssh\id_ed25519`. | Authenticates you to the Pod. Register the corresponding `.pub` key under Runpod Console → Settings → SSH Public Keys. |
| `QW_API_KEY` | A random token you generate locally | Authenticates requests to the model API. Both deploy and the OpenCode launcher read it from `.env`. |

Generate the inference token and paste the output after `QW_API_KEY=` in `.env`:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Use an existing SSH key pair, or generate a new pair with `ssh-keygen -t ed25519` if you need one. To see the public key and its fingerprint:

```powershell
Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub"
ssh-keygen -lf "$env:USERPROFILE\.ssh\id_ed25519.pub"
```

Compare the `ssh-ed25519` public-key line with the registered key in Runpod. If it already matches, skip registration. We reused an existing WSL key by copying the pair into Windows `.ssh`, restricting private-key access to the Windows user, and confirming the registered public key matched. You can also run the CLI from WSL and use the original WSL key. Leave `RUNPOD_IMAGE` set to the published digest. The public model and drafter can be downloaded with `HF_TOKEN` blank. [Runpod credentials](https://docs.runpod.io/get-started/credentials) · [Image builds](https://github.com/ls-ads/runpod-qwen4-35b-a3b-nvfp4-abliterated/actions/workflows/image.yml)

### 2. Pick a data center and create the cache volume

In Runpod’s **Deploy a Pod** form, choose **Secure Cloud → RTX 5090** and check the **Location / Data Center** selector. Put the exact location ID in `RUNPOD_DATACENTER`. We preferred the US and chose `EUR-NO-1` when it showed low stock. Global stock and location-level stock can differ, and both can change between checking and deploying. [Runpod GPU inventory](https://www.runpod.io/gpu-models)

```powershell
python pod.py volume-create
```

Copy the `id` inside `networkVolume` from the response into `RUNPOD_VOLUME_ID`. We used the default **75 GB Standard** volume. Use `python pod.py volumes` to find an existing ID and reuse it. The Pod and volume must be in the same data center, and the volume starts billing independently of GPU allocation. [Runpod network volumes](https://docs.runpod.io/storage/network-volumes)

### 3. Deploy and verify GPU allocation

```powershell
python pod.py deploy
python pod.py status
```

The CLI records the Pod ID in `.runpod/pod.json`. Our first attempts returned HTTP 400 when matching capacity disappeared. A later retry succeeded with the original volume. If creation reports an error, check the Runpod Pods page before retrying so you avoid duplicates. If a matching Pod already exists, set `RUNPOD_POD_ID` in `.env` and use `status` to verify it.

`RUNNING` means Runpod allocated compute. The model still needs to download and verify roughly 47 GB on the first boot, then load the weights. Watch the Pod’s console logs. `python pod.py diagnose` can also verify the GPU, driver, memory, and mounted storage once container commands are available.

### 4. Connect, wait, and test

In the first terminal, open the tunnel once direct SSH becomes available, and leave it running:

```powershell
python pod.py tunnel
```

The CLI obtains the current SSH address and host key through the authenticated Runpod API. If direct SSH is unavailable just after allocation, give the container time to start and rerun the tunnel command. [Runpod direct SSH](https://docs.runpod.io/pods/configuration/use-ssh.md)

In another terminal in the checkout:

```powershell
python pod.py wait --timeout 1800
python pod.py smoke
```

The smoke test checks inference authentication, model discovery, streamed text, and a structured tool call with synthetic input. All four checks passed on the first Secure Cloud 5090 deployment in `EUR-NO-1`. The first successful readiness check was about 4 minutes after the successful allocation request, including time to open the tunnel. Treat that as one observation. To use your documents, launch OpenCode **from the local directory containing them**, using the full path to the repo’s script:

```powershell
python C:\path\to\runpod-qwen4-35b-a3b-nvfp4-abliterated\pod.py opencode
```

The launcher selects the Runpod model, disables sharing, and denies shell, edits, web fetch, and web search in its profile. Use a workspace without third-party OpenCode plugins or MCP integrations, and start with a synthetic document. Image attachments have yet to be validated in this setup. [OpenCode custom providers](https://opencode.ai/docs/providers/) · [OpenCode configuration](https://opencode.ai/docs/config/)

### What SSH protects

```text
OpenCode -> HTTP on local 127.0.0.1:8004 -> encrypted SSH -> Pod-local HTTP -> qwengine
```

SSH checks the Pod’s host key and authenticates you with your registered SSH key. It forwards the response as chunks arrive, including Server-Sent Events. The API stays on loopback and also checks `QW_API_KEY`. OpenCode keeps the same local URL across Pod address changes. A dropped SSH connection interrupts any active stream. [OpenSSH local forwarding](https://man.openbsd.org/ssh#-L)

HTTPS also encrypts data in transit. Runpod’s public Pod proxy leaves application authentication to the app. SSH keeps the inference port unpublished and bypasses that proxy’s documented timeout. [Runpod port exposure](https://docs.runpod.io/pods/configuration/expose-ports)

Your files stay in your local workspace. Excerpts and attachments that OpenCode includes in a request are readable by the model server while it processes them. Use local inference for documents that must stay within hardware you control. OpenCode can retain local session history. Keep private files outside the public repo and use the network volume for model artifacts. [Runpod data security](https://docs.runpod.io/references/security-and-compliance)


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

### Recorded RTX 5090 baseline

Measured December 10, 2026, on one warm Secure Cloud RTX 5090 Pod in `EUR-NO-1`, using GuideLLM 0.9.0 in WSL over the SSH tunnel. The run used the image digest in `.env.example`, the pinned v3 checkpoint and DFlash2 drafter, and the default engine settings (32K context, `k8v8` KV, 4,096-token prefill chunks, automatic speculative decoding). Each test point ran once for 90 seconds with synthetic prompts, seed 42, temperature 0, and reasoning off.

| Workload | Streams | TTFT p50 | TTFT p95 | End-to-end p95 | Output tok/s | Completed / errors / incomplete |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Short (256 input / 128 output budget) | 1 | 180 ms | 213 ms | 0.56 s | 251 | 185 / 0 / 1 |
| Coding (4,096 / 256) | 1 | 539 ms | 757 ms | 1.33 s | 211 | 81 / 0 / 1 |
| Document (16,384 / 256) | 1 | 1.59 s | 1.65 s | 2.33 s | 101 | 43 / 0 / 1 |
| Concurrency sweep (4,096 / 256) | 1 | 526 ms | 555 ms | 1.21 s | 218 | 84 / 0 / 1 |
| Concurrency sweep (4,096 / 256) | 2 | 1.01 s | 1.18 s | 1.88 s | 302 | 115 / 0 / 2 |
| Concurrency sweep (4,096 / 256) | 4 | 2.58 s | 6.62 s | 7.03 s | 227 | 86 / 8 / 4 |
| Concurrency sweep (4,096 / 256) | 8 | 5.64 s | 6.30 s | 6.86 s | 304 | 116 / 0 / 8 |

TTFT is client-observed time to first token. Latency percentiles cover completed requests, and output throughput is aggregate across streams. Incomplete requests are reported separately from errors. The four-stream test logged seven disconnects and one HTTP 400. Their cause remains unverified. In this sweep, two streams raised throughput about 39% over one. Eight streams added about 1% throughput over two while raising median TTFT from 1.01 s to 5.64 s. Use repeated runs before drawing conclusions about reliability.
