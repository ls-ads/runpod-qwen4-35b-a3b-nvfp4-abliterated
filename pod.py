"""Manage one Runpod Pod and its private OpenAI-compatible endpoint."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener, urlopen

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".runpod" / "pod.json"
API = "https://api.runpod.io/v2"
MODEL = "qwen4-35b-a3b"
VLLM_IMAGE = ("ghcr.io/ls-ads/runpod-qwen4-35b-a3b-nvfp4-abliterated@"
              "sha256:73bf5e873bea1e50f6cef2199c8963c6cc284c978325b0128478d7f1010fa02d")
LOCAL_HTTP = build_opener(ProxyHandler({}))


def config():
    values = {}
    if (ROOT / ".env").is_file():
        for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key.strip()):
                raise ValueError("Expected NAME=value in .env")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key.strip()] = value
    return values | dict(os.environ)


def required(settings, name):
    value = settings.get(name)
    if not value:
        raise ValueError(f"Set {name} in .env")
    return value


def request(url, key, body=None, *, opener=urlopen, timeout=30, method=None):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    return opener(Request(url, data=data, headers=headers, method=method), timeout=timeout)


def api(settings, path, body=None, *, method=None):
    try:
        with request(API + path, required(settings, "RUNPOD_API_KEY"), body, method=method) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except HTTPError as error:
        try:
            problem = json.loads(error.read())
            code = problem.get("code") or problem.get("title") or "request rejected"
        except (ValueError, AttributeError):
            code = "request rejected"
        # API responses may echo request values, including environment variables.
        if not re.fullmatch(r"[A-Za-z0-9 ._-]{1,100}", str(code)):
            code = "request rejected"
        raise RuntimeError(f"Runpod HTTP {error.code} ({code})") from None


def state():
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}


def save(pod_id, requested_at):
    STATE.parent.mkdir(exist_ok=True)
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"id": pod_id, "requested_at": requested_at}), encoding="utf-8")
    temporary.replace(STATE)


def pod_id(settings):
    pod = settings.get("RUNPOD_POD_ID") or state().get("id")
    if not pod:
        raise ValueError("Deploy first or set RUNPOD_POD_ID")
    if not re.fullmatch(r"[a-zA-Z0-9-]+", pod):
        raise ValueError("Invalid pod ID")
    return pod


def pod_summary(pod):
    summary = {key: pod.get(key) for key in ("id", "name", "status", "dataCenterId", "image")}
    summary["costPerHr"] = pod.get("cost")
    return summary


def pod_env(settings):
    key = required(settings, "QW_API_KEY")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", key):
        raise ValueError("QW_API_KEY must be a URL-safe token of at least 32 characters")
    env = {
        "QW_API_KEY": key,
        "QW_CONTEXT": settings.get("QW_CONTEXT", "32768"),
        "QW_KV": settings.get("QW_KV", "k8v8"),
        "QW_PREFILL_CHUNK": settings.get("QW_PREFILL_CHUNK", "4096"),
        "QW_SPEC": settings.get("QW_SPEC", "auto"),
        "QW_THINKING": settings.get("QW_THINKING", "on"),
    }
    context, chunk = int(env["QW_CONTEXT"]), int(env["QW_PREFILL_CHUNK"])
    if not 8192 <= context <= 262144 or not 8 <= chunk <= context or chunk % 8:
        raise ValueError("Use context 8192–262144 and a prefill chunk divisible by 8")
    for name, allowed in {
        "QW_KV": {"k8v8", "k8v4", "k4v4", "bf16"},
        "QW_SPEC": {"auto", "mtp", "dflash", "lookup", "none"},
        "QW_THINKING": {"on", "off"},
    }.items():
        if env[name] not in allowed:
            raise ValueError(f"Invalid {name}")
    if settings.get("HF_TOKEN"):
        env["HF_TOKEN"] = settings["HF_TOKEN"]
    return env


def runtime_image(settings, runtime):
    if runtime == "vllm":
        return settings.get("RUNPOD_VLLM_IMAGE") or VLLM_IMAGE
    return required(settings, "RUNPOD_IMAGE")


def deploy(settings, runtime="qwengine"):
    if settings.get("RUNPOD_POD_ID") or state().get("id"):
        raise ValueError("A pod is already configured. Use status/start or terminate it before deploying")
    payload = {
        "name": "qwen4-5090",
        "cloud": "SECURE",
        "image": runtime_image(settings, runtime),
        "gpu": {
            "id": "NVIDIA GeForce RTX 5090",
            "count": 1,
            "minRamPerGpu": int(settings.get("RUNPOD_MIN_RAM_GB", "32")),
            "minCudaVersion": "13.0",
        },
        "dataCenterIds": [required(settings, "RUNPOD_DATACENTER")],
        "disk": 15,
        "mounts": {"network": [
            {"volumeId": required(settings, "RUNPOD_VOLUME_ID"), "path": "/runpod-volume"}
        ]},
        "ports": ["22/tcp"],
        "startSsh": True,
        "env": pod_env(settings),
    }
    if settings.get("RUNPOD_REGISTRY_ID"):
        payload["registry"] = settings["RUNPOD_REGISTRY_ID"]
    if settings.get("RUNPOD_STOP_AT"):
        payload["stopAt"] = settings["RUNPOD_STOP_AT"]
    started = time.time()
    pod = api(settings, "/pods", payload)
    save(pod["id"], started)
    print(json.dumps(pod_summary(pod), indent=2))


def switch_image(settings, image):
    if not re.fullmatch(r"[a-z0-9./_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("Supply a container image pinned to a sha256 digest")
    current = pod_id(settings)
    path = "/pods/" + quote(current, safe="")
    previous = api(settings, path)
    if previous["image"] == image:
        print("The Pod already uses that image.")
        return
    if previous["status"] != "RUNNING":
        raise RuntimeError("Start the configured Pod before switching its image")
    volume = required(settings, "RUNPOD_VOLUME_ID")
    if not any(m["volumeId"] == volume and m["path"] == "/runpod-volume"
               for m in previous["mounts"]["network"]):
        raise RuntimeError("The configured model volume is missing from the Pod")
    print(f"Previous image: {previous['image']}", flush=True)
    requested = time.time()
    updated = api(settings, path, {"image": image}, method="PATCH")
    if updated["image"] != image:
        raise RuntimeError("The Pod did not return the requested image")
    save(current, requested)
    print(json.dumps(pod_summary(updated), indent=2))


def exec_pod(settings, path, command):
    result = api(settings, path + "/exec", {"command": command})
    if result.get("exitCode") != 0 or result.get("timedOut") or result.get("truncated"):
        raise RuntimeError("Pod command failed. Check the Pod console and startup logs.")
    return result["stdout"].strip()


def port(settings):
    value = int(settings.get("LOCAL_PORT", "8004"))
    if not 1024 <= value <= 65535:
        raise ValueError("LOCAL_PORT must be 1024–65535")
    return value


def tunnel(settings, path):
    pod = api(settings, path)
    direct = (pod.get("ssh") or {}).get("direct")
    if not direct:
        raise RuntimeError("Direct SSH is unavailable. Wait for the Pod to start or check its TCP mapping.")
    public_key = exec_pod(settings, path, ["cat", "/etc/ssh/ssh_host_ed25519_key.pub"])
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]+)?", public_key):
        raise RuntimeError("Pod did not return an Ed25519 SSH host key")
    alias = f"runpod-{pod['id']}"
    known = STATE.parent / "known_hosts"
    known.parent.mkdir(exist_ok=True)
    # Pin the key obtained through the authenticated Runpod control plane.
    known = known.with_name(alias + "_known_hosts")
    known.write_text(f"{alias} {' '.join(public_key.split()[:2])}\n", encoding="ascii")
    local = port(settings)
    command = [
        "ssh", "-N", "-L", f"127.0.0.1:{local}:127.0.0.1:8004",
        "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
        "-o", "StrictHostKeyChecking=yes", "-o", f"HostKeyAlias={alias}",
        "-o", f'UserKnownHostsFile="{known.as_posix()}"', "-o", "IdentitiesOnly=yes",
        "-i", str(Path(settings.get("SSH_KEY_PATH", "~/.ssh/id_ed25519")).expanduser()),
        "-p", str(direct["port"]), f"{direct['username']}@{direct['host']}",
    ]
    print(f"Forwarding http://127.0.0.1:{local}/v1 while SSH is open.", flush=True)
    return subprocess.run(command, check=False).returncode


def endpoint(settings, path, body=None, *, key=True, timeout=30):
    return request(f"http://127.0.0.1:{port(settings)}{path}",
                   required(settings, "QW_API_KEY") if key else None,
                   body, opener=LOCAL_HTTP.open, timeout=timeout)


def wait_ready(settings, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with endpoint(settings, "/v1/models", timeout=3) as response:
                ids = [model["id"] for model in json.load(response)["data"]]
            if MODEL not in ids:
                raise RuntimeError(f"The tunnel does not serve {MODEL}")
            saved = state()
            requested = saved.get("requested_at")
            if requested and saved.get("id") == pod_id(settings):
                print(f"Ready; {time.time() - requested:.1f}s since last lifecycle request (includes tunnel setup).")
            else:
                print("Ready.")
            return
        except HTTPError as error:
            if error.code not in {502, 503, 504}:
                raise
        except (URLError, TimeoutError, ConnectionError):
            pass
        time.sleep(1)
    raise RuntimeError("Timed out waiting for the endpoint. Check tunnel and Pod logs.")


def smoke(settings):
    with endpoint(settings, "/v1/models") as response:
        if MODEL not in [entry["id"] for entry in json.load(response)["data"]]:
            raise RuntimeError("Model ID missing from /v1/models")
    body = {
        "model": MODEL, "stream": True, "stream_options": {"include_usage": True},
        "messages": [{"role": "user", "content": "Reply with the word READY."}],
        "temperature": 0, "max_tokens": 32, "reasoning_effort": "off",
    }
    try:
        with endpoint(settings, "/v1/chat/completions", body, key=False):
            raise RuntimeError("Inference endpoint accepts unauthenticated requests")
    except HTTPError as error:
        if error.code not in {401, 403}:
            raise
    start = time.monotonic()
    first = None
    done = False
    with endpoint(settings, "/v1/chat/completions", body) as response:
        for line in response:
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                done = True
                break
            for choice in json.loads(payload).get("choices", []):
                if choice.get("delta", {}).get("content") and first is None:
                    first = time.monotonic() - start
    if first is None or not done:
        raise RuntimeError("Expected a complete stream with visible content")
    body.update(stream=False, max_tokens=256, messages=[
        {"role": "user", "content": "Call record_status with the status ready."}
    ], tool_choice="auto", tools=[{"type": "function", "function": {
        "name": "record_status", "description": "Record a synthetic test status",
        "parameters": {"type": "object", "properties": {"status": {"type": "string"}},
                       "required": ["status"]},
    }}])
    body.pop("stream_options")
    with endpoint(settings, "/v1/chat/completions", body) as response:
        calls = json.load(response)["choices"][0]["message"].get("tool_calls") or []
    if not any(call["function"]["name"] == "record_status"
               and json.loads(call["function"]["arguments"]).get("status", "").lower() == "ready"
               for call in calls):
        raise RuntimeError("Expected a structured tool call with status=ready")
    print(f"Auth, model discovery, streaming and tool calling passed. Smoke TTFT {first:.3f}s.")


def opencode(settings, arguments, *, vision=False):
    key = required(settings, "QW_API_KEY")
    context = int(settings.get("QW_CONTEXT", "32768"))
    profile = {
        "$schema": "https://opencode.ai/config.json",
        "enabled_providers": ["runpod-qwen"],
        "model": f"runpod-qwen/{MODEL}",
        "small_model": f"runpod-qwen/{MODEL}",
        "share": "disabled",
        "autoupdate": False,
        "permission": {"bash": "deny", "edit": "deny", "webfetch": "deny", "websearch": "deny"},
        "provider": {"runpod-qwen": {
            "npm": "@ai-sdk/openai-compatible", "name": "Private Runpod",
            "options": {"baseURL": f"http://127.0.0.1:{port(settings)}/v1",
                        "apiKey": "{env:QW_API_KEY}"},
            "models": {MODEL: {"name": "Qwen4 35B A3B",
                               "attachment": vision,
                               "modalities": {"input": ["text", "image"] if vision else ["text"],
                                              "output": ["text"]},
                               "limit": {"context": context, "output": 4096}}},
        }},
    }
    # Prevent CLI defaults from selecting a remote fallback provider.
    env = dict(os.environ, QW_API_KEY=key, OPENCODE_CONFIG_CONTENT=json.dumps(profile),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    for secret in ("RUNPOD_API_KEY", "HF_TOKEN"):
        env.pop(secret, None)
    command = ["opencode", *arguments]
    if os.name == "nt":
        # npm's .cmd wrapper needs cmd.exe, so use the native executable if available.
        from shutil import which
        executable = which("opencode.exe") or which("opencode")
        if not executable or not executable.lower().endswith(".exe"):
            raise RuntimeError("Install the native OpenCode executable on PATH or run this command in WSL")
        command[0] = executable
    return subprocess.run(command, env=env, check=False).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("volumes", "volume-create", "status", "start", "stop",
                 "restart", "diagnose", "tunnel", "smoke"):
        commands.add_parser(name)
    commands.add_parser("terminate").add_argument("--yes", action="store_true", required=True)
    commands.add_parser("wait").add_argument("--timeout", type=int, default=300)
    runtimes = ("qwengine", "vllm")
    commands.add_parser("deploy").add_argument("--runtime", choices=runtimes, default="qwengine")
    commands.add_parser("switch").add_argument("runtime", choices=runtimes)
    launch = commands.add_parser("opencode")
    launch.add_argument("--runtime", choices=runtimes, default="qwengine")
    launch.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    settings = config()
    command = args.command
    if command == "deploy":
        deploy(settings, args.runtime)
    elif command == "switch":
        switch_image(settings, runtime_image(settings, args.runtime))
    elif command == "volumes":
        print(json.dumps(api(settings, "/network-volumes"), indent=2))
    elif command == "volume-create":
        body = {
            "name": "qwen4-model-cache",
            "dataCenter": required(settings, "RUNPOD_DATACENTER"),
            "size": int(settings.get("RUNPOD_VOLUME_GB", "75")),
            "type": settings.get("RUNPOD_VOLUME_TYPE", "STANDARD"),
        }
        print(json.dumps(api(settings, "/network-volumes", body), indent=2))
    elif command == "wait":
        wait_ready(settings, args.timeout)
    elif command == "smoke":
        smoke(settings)
    elif command == "opencode":
        if args.runtime == "vllm":
            settings["QW_CONTEXT"] = settings.get("VLLM_CONTEXT", "8192")
        return opencode(settings, args.args, vision=args.runtime == "vllm")
    else:
        current = pod_id(settings)
        path = "/pods/" + quote(current, safe="")
        if command == "status":
            print(json.dumps(pod_summary(api(settings, path)), indent=2))
        elif command == "tunnel":
            return tunnel(settings, path)
        elif command == "diagnose":
            print(exec_pod(settings, path, ["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.used,utilization.gpu", "--format=csv"]))
            print(exec_pod(settings, path, ["free", "-m"]))
            print(exec_pod(settings, path, ["df", "-h", "/runpod-volume"]))
        else:
            started = time.time()
            body = {"action": command}
            if command in {"start", "restart"} and settings.get("RUNPOD_STOP_AT"):
                body["stopAt"] = settings["RUNPOD_STOP_AT"]
            result = api(settings, path + "/action", body)
            if command == "terminate" and state().get("id") == current:
                STATE.unlink(missing_ok=True)
            elif command in {"start", "restart"}:
                save(current, started)
            print(json.dumps(pod_summary(result), indent=2) if "id" in result else command)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        sys.exit(str(error))
