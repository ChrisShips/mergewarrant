"""Download the pinned scanner binaries and refuse anything whose hash differs."""

from __future__ import annotations

import hashlib
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

GITLEAKS = "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_{arch}.tar.gz"
OSV = "https://github.com/google/osv-scanner/releases/download/v2.8.1/osv-scanner_linux_{arch}"
SHA256 = {
    "gitleaks": {
        "amd64": "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
        "arm64": "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
    },
    "osv-scanner": {
        "amd64": "57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f",
        "arm64": "883a9bd165b837e92a745ec87d7a307d663420009f553d1a78415a399a7d63fc",
    },
}


def fetch(url: str, expected: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URLs
        payload = response.read()
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        raise SystemExit(f"checksum mismatch for {url}: {actual}")
    return payload


def install(name: str, payload: bytes) -> None:
    target = Path("/usr/local/bin") / name
    target.write_bytes(payload)
    target.chmod(0o755)


def main(arch: str) -> None:
    if arch not in ("amd64", "arm64"):
        raise SystemExit(f"unsupported architecture: {arch!r} (expected amd64 or arm64)")
    archive = fetch(
        GITLEAKS.format(arch="x64" if arch == "amd64" else arch), SHA256["gitleaks"][arch]
    )
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = tar.extractfile("gitleaks")
        if member is None:
            raise SystemExit("gitleaks archive has no gitleaks binary")
        install("gitleaks", member.read())
    install("osv-scanner", fetch(OSV.format(arch=arch), SHA256["osv-scanner"][arch]))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
