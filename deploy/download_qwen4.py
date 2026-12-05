#!/usr/bin/env python3
"""Download a pinned GGUF snapshot with curl, interface binding and SHA256 checks."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

REPO = "ggml-org/Qwen4-35B-A3B-GGUF"
FILES = [
    f"Qwen4-35B-A3B-Q4_K_M-{i:05}-of-00003.gguf" for i in range(1, 4)
] + ["mmproj-Qwen4-35B-A3B-Q8_0.gguf"]


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(16 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def curl_base(interface):
    return [
        "curl", "--fail", "--location", "--noproxy", "*",
        "--interface", interface, "--connect-timeout", "15",
    ]


def download_command(args, partial, url):
    if args.connections == 1:
        return curl_base(args.interface) + [
            "--show-error", "--continue-at", "-", "--retry", "2", "--retry-delay", "3",
            "--speed-limit", "262144", "--speed-time", "90", "--output", str(partial), url,
        ]
    return [
        "aria2c", f"--interface={args.interface}", "--all-proxy=", "--http-proxy=", "--https-proxy=",
        f"--dir={partial.parent}", f"--out={partial.name}",
        "--continue=true", "--auto-file-renaming=false", "--allow-overwrite=false",
        "--file-allocation=none", f"--split={args.connections}",
        f"--max-connection-per-server={args.connections}", "--min-split-size=16M",
        "--connect-timeout=15", "--timeout=60", "--max-tries=3", "--retry-wait=3",
        "--lowest-speed-limit=256K", "--check-certificate=true",
        "--summary-interval=10", "--console-log-level=notice", "--download-result=hide", url,
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--interface", required=True, help="Server download interface")
    parser.add_argument("--revision", help="Optional full HF commit SHA; pinned on first run")
    parser.add_argument("--endpoint", action="append", help="Ordered HTTPS endpoints")
    parser.add_argument("--connections", type=int, default=1, choices=range(1, 17),
                        metavar="1..16", help="Use aria2c for parallel ranges when greater than 1")
    args = parser.parse_args()
    endpoints = args.endpoint or ["https://huggingface.co", "https://hf-mirror.com"]
    endpoints = [value.rstrip("/") for value in endpoints]
    if any(not value.startswith("https://") for value in endpoints):
        parser.error("endpoints must use HTTPS")
    if args.revision and not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("revision must be a full 40-character HF commit SHA")
    if not shutil.which("curl"):
        parser.error("curl is required")
    if args.connections > 1 and not shutil.which("aria2c"):
        parser.error("aria2c is required for --connections greater than 1")
    args.output.mkdir(parents=True, exist_ok=True)
    manifest_path = args.output / "download-manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        if manifest["repo"] != REPO or (args.revision and args.revision != manifest["revision"]):
            parser.error("existing manifest belongs to another snapshot; use a new directory")
    else:
        info = None
        with tempfile.TemporaryDirectory(prefix="qwen4-metadata-") as tmp:
            metadata = Path(tmp) / "metadata.json"
            for endpoint in endpoints:
                url = f"{endpoint}/api/models/{REPO}/revision/{args.revision or 'main'}?blobs=true"
                result = subprocess.run(curl_base(args.interface) + [
                    "--silent", "--show-error", "--max-time", "60", "--output", str(metadata), url,
                ])
                if result.returncode == 0:
                    info = json.loads(metadata.read_text())
                    break
        if info is None:
            raise SystemExit("All metadata endpoints failed; keep the network unchanged and inspect connectivity")
        revision = info["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise SystemExit("Invalid HF revision")
        siblings = {item["rfilename"]: item for item in info["siblings"]}
        manifest = {"repo": REPO, "revision": revision, "files": []}
        for name in FILES:
            item = siblings[name]
            lfs = item["lfs"]
            digest = lfs["sha256"]
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise SystemExit(f"Missing SHA256: {name}")
            manifest["files"].append({"name": name, "size": lfs["size"], "sha256": digest})
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    if [item["name"] for item in manifest["files"]] != FILES:
        raise SystemExit("Unexpected file list in manifest")
    required = sum(item["size"] for item in manifest["files"] if not (args.output / item["name"]).exists())
    if shutil.disk_usage(args.output).free < required + 10 * 1024**3:
        raise SystemExit("Not enough free disk space (requires model size plus 10 GiB headroom)")
    print(f"Pinned {REPO}@{manifest['revision']} on interface {args.interface}", flush=True)
    for item in manifest["files"]:
        target = args.output / item["name"]
        if target.exists():
            if target.stat().st_size != item["size"] or sha256(target) != item["sha256"]:
                raise SystemExit(f"Existing file failed verification; preserve and inspect it: {target}")
            print(f"Verified existing {target.name}", flush=True)
            continue
        partial = target.with_suffix(target.suffix + ".part")
        aria_control = partial.with_name(partial.name + ".aria2")
        if aria_control.exists() and args.connections == 1:
            raise SystemExit(f"Parallel partial requires --connections > 1; preserve control file: {aria_control}")
        if partial.exists() and partial.stat().st_size == item["size"] and not aria_control.exists():
            if sha256(partial) != item["sha256"]:
                raise SystemExit(f"Completed partial failed SHA256; preserved for inspection: {partial}")
            partial.replace(target)
            print(f"Verified completed partial {target.name}", flush=True)
            continue
        for endpoint in endpoints:
            print(f"Downloading {target.name} through {endpoint}", flush=True)
            url = f"{endpoint}/{REPO}/resolve/{manifest['revision']}/{target.name}"
            result = subprocess.run(download_command(args, partial, url))
            if result.returncode == 0:
                if partial.stat().st_size != item["size"] or sha256(partial) != item["sha256"]:
                    raise SystemExit(f"Downloaded file failed SHA256; preserved for inspection: {partial}")
                partial.replace(target)
                print(f"Verified {target.name}", flush=True)
                break
        else:
            raise SystemExit(f"Download failed; rerun to resume {partial}")
    print("All files verified. No model process was started.", flush=True)


if __name__ == "__main__":
    main()
