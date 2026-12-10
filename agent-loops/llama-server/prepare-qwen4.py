#!/usr/bin/env python3
"""Stage and verify the Studio's pinned text model and Metal runtime."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import tempfile

MODEL_REVISION = "3260a77d6f04ad2a5b227b1915b6a1d148140fad"
MODEL_URL = f"https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/resolve/{MODEL_REVISION}/UD-Q4_K_M"
MODEL_NAME = "Qwen4-35B-A3B-UD-Q4_K_M"
SHARDS = {
    f"{MODEL_NAME}-00001-of-00002.gguf": "d37d19099ff3c2eebc58c0bea9e0919fb4a1a4697d61e6081660762489b5f433",
    f"{MODEL_NAME}-00002-of-00002.gguf": "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
}
RUNTIME_BUILD = "b13146"
RUNTIME_COMMIT = "ade310008"
RUNTIME_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{RUNTIME_BUILD}/llama-{RUNTIME_BUILD}-bin-macos-arm64.tar.gz"
RUNTIME_SHA256 = "e00958feecabd205a904fe6a3bab7083ec39bd47ee2915cb926d810cda1f8c32"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, destination, expected):
    if destination.exists():
        if sha256(destination) != expected:
            raise RuntimeError(f"Checksum mismatch on installed file {destination}")
        return
    partial = destination.with_suffix(destination.suffix + ".partial")
    subprocess.run(["curl", "--fail", "--show-error", "--silent", "--location",
                    "--retry", "3", "--continue-at", "-", "--output", str(partial), url],
                   check=True)
    if sha256(partial) != expected:
        partial.unlink()
        raise RuntimeError(f"Checksum mismatch downloading {destination.name}")
    partial.replace(destination)


def stage_runtime(opt, install):
    if not install.exists():
        with tempfile.TemporaryDirectory(dir=opt) as temp:
            staging = Path(temp)
            archive = staging / "macos-arm64.tar.gz"
            download(RUNTIME_URL, archive, RUNTIME_SHA256)
            bin_dir = staging / "runtime" / "bin"
            bin_dir.mkdir(parents=True)
            subprocess.run(["tar", "-xzf", str(archive), "--strip-components", "1",
                            "-C", str(bin_dir)], check=True)
            check_runtime(bin_dir)
            bin_dir.parent.rename(install)
    else:
        check_runtime(install / "bin")


def check_runtime(bin_dir):
    result = subprocess.run([str(bin_dir / "llama-server"), "--version"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, check=True)
    if RUNTIME_COMMIT not in result.stdout:
        raise RuntimeError(f"Unexpected llama-server build in {bin_dir}")


def main():
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise SystemExit("Preparing this Metal runtime requires an Apple Silicon Mac.")
    opt = Path.home() / ".local" / "opt"
    opt.mkdir(parents=True, exist_ok=True)
    model_dir = Path(os.environ.get("LLAMA_SERVE_MODEL_DIR", Path.home() / "models"))
    model_dir = model_dir / "Qwen4-35B-A3B" / "UD-Q4_K_M"
    model_dir.mkdir(parents=True, exist_ok=True)
    install = opt / f"llama-qwen4-{RUNTIME_BUILD}"
    active = opt / "llama-qwen4"
    with (opt / ".prepare-qwen4.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(stage_runtime, opt, install)]
            futures.extend(pool.submit(download, f"{MODEL_URL}/{name}", model_dir / name, checksum)
                           for name, checksum in SHARDS.items())
            for future in futures:
                future.result()
        if active.resolve() != install:
            with tempfile.TemporaryDirectory(dir=opt) as temp:
                link = Path(temp) / "link"
                # The relative target resolves from opt after the atomic rename.
                link.symlink_to(install.name)
                link.replace(active)
    print(f"Verified {model_dir} and {active}/bin/llama-server ({RUNTIME_BUILD})")


if __name__ == "__main__":
    main()
