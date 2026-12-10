"""Switch the configured Pod to the experimental image and test visual input."""
import argparse
import base64
import json
import re
import struct
import sys
import time
from urllib.error import HTTPError
import zlib

import pod


def switch(settings, image):
    if not re.fullmatch(r"[a-z0-9./_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("Supply a container image pinned to a sha256 digest")
    current = pod.pod_id(settings)
    path = f"/pods/{current}"
    previous = pod.api(settings, path)
    if previous["image"] == image:
        print("The Pod already uses that image.")
        return
    if previous["status"] != "RUNNING":
        raise RuntimeError("Start the configured Pod before switching its image")
    volume = pod.required(settings, "RUNPOD_VOLUME_ID")
    if not any(m["volumeId"] == volume and m["path"] == "/runpod-volume"
               for m in previous["mounts"]["network"]):
        raise RuntimeError("The configured model volume is missing from the Pod")
    print(f"Previous image: {previous['image']}", flush=True)
    requested = time.time()
    updated = pod.api(settings, path, {"image": image}, method="PATCH")
    if updated["image"] != image:
        raise RuntimeError("The Pod did not return the requested image")
    pod.save(current, requested)
    print(json.dumps(pod.pod_summary(updated), indent=2))


def solid_png(rgb, size=64):
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))

    raw = (b"\x00" + bytes(rgb) * size) * size
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def image_part(rgb, size=64):
    payload = base64.b64encode(solid_png(rgb, size)).decode("ascii")
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + payload}}


def request_body(prompt, images=()):
    return {
        "model": pod.MODEL, "temperature": 0, "max_tokens": 24,
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"},
        "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, *images]}],
    }


def vision_smoke(settings):
    red, blue, green = image_part((255, 0, 0)), image_part((0, 0, 255)), image_part((0, 255, 0))
    tests = (
        ("text", request_body("Reply with just READY."), "READY"),
        ("small PNG", request_body("Name the dominant color. Reply with one color word.", [blue]), "BLUE"),
        ("larger PNG", request_body("Name the dominant color. Reply with one color word.",
                                   [image_part((255, 0, 0), 1024)]), "RED"),
        ("two PNGs", request_body("Name the colors in order. Reply with two words.", [green, red]),
         "GREEN RED"),
    )
    try:
        with pod.endpoint(settings, "/v1/chat/completions", tests[0][1], key=False):
            raise RuntimeError("The inference endpoint accepted an unauthenticated request")
    except HTTPError as error:
        if error.code not in {401, 403}:
            raise
    for name, body, expected in tests:
        started = time.monotonic()
        with pod.endpoint(settings, "/v1/chat/completions", body, timeout=120) as response:
            payload = json.load(response)
        answer = payload["choices"][0]["message"]["content"] or ""
        actual = " ".join(re.findall(r"[A-Z]+", answer.upper()))
        if actual != expected:
            raise RuntimeError(f"{name} expected {expected!r}, got {answer!r}")
        print(f"{name}: {answer.strip()} ({time.monotonic() - started:.2f}s)", flush=True)
    try:
        with pod.endpoint(settings, "/v1/chat/completions",
                          request_body("Name the colors.", [red, blue, green])):
            raise RuntimeError("The inference endpoint exceeded its two-image limit")
    except HTTPError as error:
        detail = json.loads(error.read())
        if error.code != 400 or not re.search(r"image", json.dumps(detail), re.I):
            raise
        print("Three PNGs: rejected by the two-image limit (HTTP 400).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("switch").add_argument("image")
    commands.add_parser("restore")
    commands.add_parser("smoke")
    commands.add_parser("opencode").add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    settings = pod.config()
    if args.command == "switch":
        switch(settings, args.image)
    elif args.command == "restore":
        switch(settings, pod.required(settings, "RUNPOD_IMAGE"))
    elif args.command == "smoke":
        vision_smoke(settings)
    else:
        settings["QW_CONTEXT"] = settings.get("VLLM_CONTEXT", "8192")
        return pod.opencode(settings, args.args, vision=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        sys.exit(str(error))
