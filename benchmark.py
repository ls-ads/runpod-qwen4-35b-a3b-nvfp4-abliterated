"""Run repeatable GuideLLM workloads over the private SSH tunnel."""
import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.request import urlopen

from pod import MODEL, ROOT, config, endpoint, port, required

MODEL_REPO = "satellitedown/Qwen4-35B-A3B-NVFP4-Abliterated"
REVISION = "e0eb70d36f6607602cb8c8c709c8edb9ef282dc3"
TOKENIZER = {
    "chat_template.jinja": "33d8fe1cbc49b3320af4afe54b00b9cb14dbf26745e2284fa601bbf46eb958e0",
    "tokenizer.json": "acfb8b5f1aefe5b6705cb33f4bd82e0525efcd6c26658f26a15397696983262e",
    "tokenizer_config.json": "316eca8075beddb07a7b31357de252d0a208b9e550d44ec723459e46c8dafda9",
}
PROFILES = {
    "short": (256, 128, "synchronous"),
    "coding": (4096, 256, "synchronous"),
    "document": (16384, 256, "synchronous"),
    "concurrency": (4096, 256, '{"kind":"concurrent","streams":[1,2,4,8]}'),
}


def prepare_tokenizer():
    directory = ROOT / ".runpod" / "tokenizer" / REVISION / MODEL
    directory.mkdir(parents=True, exist_ok=True)
    for name, digest in TOKENIZER.items():
        target = directory / name
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
            continue
        address = f"https://huggingface.co/{MODEL_REPO}/resolve/{REVISION}/tokenizer-compat/{name}"
        with urlopen(address, timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError(f"Pinned tokenizer checksum failed for {name}")
        target.write_bytes(data)
    return directory.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("--seconds", type=int, default=90)
    parser.add_argument("--input-tokens", type=int, help="Override the profile's synthetic input length")
    parser.add_argument("--reasoning", choices=("off", "low", "high"), default="off")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    try:
        if version("guidellm") != "0.9.0":
            raise PackageNotFoundError("guidellm==0.9.0")
    except PackageNotFoundError:
        raise RuntimeError("Install GuideLLM 0.9.0 with requirements-benchmark.txt") from None
    settings = config()
    key = required(settings, "QW_API_KEY")
    input_tokens, output_tokens, profile = PROFILES[args.profile]
    if args.input_tokens is not None:
        input_tokens = args.input_tokens
    if input_tokens < 1:
        parser.error("--input-tokens must be positive")
    with endpoint(settings, "/v1/models") as response:
        models = json.load(response)["data"]
    model = next((entry for entry in models if entry["id"] == MODEL), None)
    if model is None:
        raise RuntimeError(f"The endpoint does not serve {MODEL}")
    vllm = model.get("owned_by") == "vllm"
    runtime = "vllm" if vllm else "qwengine"
    context = model.get("max_model_len") or int(settings.get("QW_CONTEXT", "32768"))
    if input_tokens + output_tokens + 512 > context:
        raise ValueError(f"This workload exceeds the {context}-token context budget. "
                         "Set a smaller --input-tokens value.")
    sampling = {"temperature": 0, "reasoning_effort": args.reasoning}
    if vllm and args.reasoning == "off":
        sampling = {"temperature": 0, "chat_template_kwargs": {
            "reasoning_effort": "off", "enable_thinking": False,
        }}

    with endpoint(settings, "/v1/chat/completions", {
        "model": MODEL, "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 32, **sampling,
    }) as response:
        response.read()

    tokenizer_parent = prepare_tokenizer()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = ROOT / "benchmarks" / f"{stamp}-{args.profile}"
    output.mkdir(parents=True)
    (output / "metadata.json").write_text(json.dumps({
        "guide_llm": "0.9.0", "checkpoint": MODEL_REPO, "model_revision": REVISION,
        "profile": args.profile, "seconds_per_strategy": args.seconds, "seed": 42,
        "input_tokens": input_tokens, "output_token_budget": output_tokens,
        "reasoning_effort": args.reasoning, "runtime": runtime, "context_limit": context,
        "configured_deployment": {name: settings.get(name) for name in
                                  ("RUNPOD_IMAGE", "QW_CONTEXT", "QW_KV",
                                   "QW_PREFILL_CHUNK", "QW_SPEC", "RUNPOD_VOLUME_TYPE")},
    }, indent=2) + "\n", encoding="utf-8")

    with tempfile.TemporaryDirectory() as temp:
        key_path = Path(temp) / "api_key"
        key_path.write_text(key, encoding="ascii")
        backend = {
            "kind": "openai_http", "target": f"http://127.0.0.1:{port(settings)}",
            "model": MODEL, "request_format": "/v1/chat/completions",
            "api_key_file": str(key_path), "timeout": 300,
            "extras": {"body": {**sampling, "ignore_eos": False}},
        }
        env = dict(os.environ, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
                   HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        result = subprocess.run([
            str(Path(sys.executable).with_name("guidellm")), "run",
            "--backend", json.dumps(backend),
            "--data", f"kind=synthetic_text,prompt_tokens={input_tokens},output_tokens={output_tokens}",
            "--profile", profile if profile.startswith("{") else f"kind={profile}",
            "--constraint", f"kind=max_duration,seconds={args.seconds}",
            "--seed", "kind=static,value=42",
            "--output", json.dumps({"kind": "json", "path": str(output / "benchmarks.json")}),
            "--output", json.dumps({"kind": "csv", "path": str(output / "benchmarks.csv")}),
        ], cwd=tokenizer_parent, env=env, check=False)
    print(f"Reports: {output}")
    return result.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(str(error))
