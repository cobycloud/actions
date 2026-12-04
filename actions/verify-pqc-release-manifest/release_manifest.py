from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

FORMAT = "cobycloud.release-manifest.v1"


def manifest_bytes(artifact: Path, *, project: str, release: str) -> bytes:
    if not project.strip() or not release.strip():
        raise ValueError("project and release are required")
    with artifact.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    manifest = {
        "format": FORMAT,
        "project": project,
        "release": release,
        "artifact": {"name": artifact.name, "sha256": digest},
    }
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()


def require_mldsa65_key(key: Path, *, public: bool) -> None:
    arguments = ["openssl", "pkey", "-in", str(key), "-text_pub", "-noout"]
    if public:
        arguments.append("-pubin")
    result = subprocess.run(arguments, check=True, capture_output=True, text=True)
    if result.stdout.splitlines()[:1] != ["ML-DSA-65 Public-Key:"]:
        raise ValueError("an ML-DSA-65 key is required")


def sign(manifest: Path, signature: Path, key: Path, expected: bytes) -> None:
    require_mldsa65_key(key, public=False)
    with tempfile.TemporaryDirectory() as directory:
        unsigned = Path(directory) / "manifest.json"
        detached = Path(directory) / "manifest.sig"
        unsigned.write_bytes(expected)
        subprocess.run(
            [
                "openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(key),
                "-in", str(unsigned), "-out", str(detached),
            ],
            check=True,
        )
        manifest.write_bytes(expected)
        signature.write_bytes(detached.read_bytes())


def verify(manifest: Path, signature: Path, key: Path, expected: bytes) -> None:
    require_mldsa65_key(key, public=True)
    if manifest.read_bytes() != expected:
        raise ValueError("manifest does not describe the expected artifact, project and release")
    with tempfile.TemporaryDirectory() as directory:
        checked_manifest = Path(directory) / "manifest.json"
        checked_manifest.write_bytes(expected)
        subprocess.run(
            [
                "openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", str(key),
                "-in", str(checked_manifest), "-sigfile", str(signature),
            ],
            check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Sign or verify a detached ML-DSA-65 release manifest.")
    parser.add_argument("operation", choices=("sign", "verify"))
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--signature", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    try:
        expected = manifest_bytes(args.artifact, project=args.project, release=args.release)
        if args.operation == "sign":
            if len({path.resolve() for path in (args.artifact, args.manifest, args.signature, args.key)}) != 4:
                raise ValueError("artifact, manifest, signature and signing key must use separate paths")
            sign(args.manifest, args.signature, args.key, expected)
        else:
            verify(args.manifest, args.signature, args.key, expected)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Release manifest {args.operation} failed: {exc}\n")


if __name__ == "__main__":
    main()
