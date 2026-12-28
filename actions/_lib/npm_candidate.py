"""Bind one tested npm tarball to its source, index and SSOT approval."""

import json
import os
import re
import sys
import tarfile
from pathlib import Path

from monorepo_governance import component_rows, json_file, run
from uv_distributions import digest, promotion_scope, verify_boundaries


def candidate(bundle, package_id, source):
    manifest = json_file(bundle / "npm.json")
    if manifest["source"] != source:
        raise ValueError("Stale npm candidate")
    (row,) = [
        p
        for p in component_rows(Path.cwd())
        if p["id"] == package_id and p["ecosystem"] == "npm"
    ]
    (entry,) = [p for p in manifest["packages"] if p["id"] == package_id]
    if not re.fullmatch(r"[\w.-]+\.tgz", entry["file"], re.ASCII):
        raise ValueError("Invalid tarball name")
    archive = bundle / entry["file"]
    if archive.is_symlink() or digest(archive) != entry["sha256"]:
        raise ValueError("Candidate digest differs")
    native = json_file(Path(row["path"]) / "package.json")
    with tarfile.open(archive) as tar:
        (metadata,) = [
            f for f in tar if f.name == "package/package.json" and f.isfile()
        ]
        packed = json.load(tar.extractfile(metadata))
    for key in ("name", "version"):
        if packed[key] != native[key] or packed[key] != entry[key]:
            raise ValueError("Packed identity differs")
    if row["name"] != entry["name"] or not re.fullmatch(
        r"@[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*", row["name"]
    ):
        raise ValueError("Expected indexed scoped npm package")
    if not re.fullmatch(r"\d+\.\d+\.\d+", entry["version"]):
        raise ValueError("The latest channel requires a stable version")
    return entry


def authorize(bundle, release_id, entry):
    approval, boundaries = promotion_scope(release_id, {"registry.npmjs.org"})
    expected = {
        "name": entry["name"],
        "version": entry["version"],
        "files": {entry["file"]: entry["sha256"]},
    }
    if approval["distributions"] != [expected] or approval.get("tag") != "latest":
        raise ValueError("Expected exactly the tested npm artifact and channel")
    verify_boundaries(bundle, boundaries)
    run(
        "uv",
        "run",
        "--locked",
        "ssot",
        "release",
        "publish",
        ".",
        "--release-id",
        release_id,
    )
    run("uv", "run", "--locked", "ssot", "validate", ".")


if __name__ == "__main__":
    bundle = Path(sys.argv[1])
    entry = candidate(bundle, os.environ["PACKAGE_ID"], os.environ["GITHUB_SHA"])
    if os.environ["PUBLISH"] == "true":
        authorize(bundle, os.environ["RELEASE_ID"], entry)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        for key in ("file", "name", "version", "sha256"):
            print(f"{key}={entry[key]}", file=stream)
