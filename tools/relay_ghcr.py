"""Publish Relay from the pinned reusable workflow, without a Docker daemon."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tempfile
from urllib.request import Request, urlopen


REPOSITORY = "groupsum/envelope-relay"
SOURCE = f"https://github.com/{REPOSITORY}"
PUBLISHER = "https://github.com/cobycloud/actions/.github/workflows/reusable-ghcr-publish.yml"
PREFIX = f"ghcr.io/{REPOSITORY}-"
DIGEST = r"sha256:[0-9a-f]{64}"
SLSA = "https://slsa.dev/provenance/v0.2"
SPDX = "https://spdx.dev/Document"
ROOT = ".github/workflows/release-images.yml"
BUILDER = ".github/workflows/trusted-relay.yml"
# These are the reviewed workflow bytes with only the two publisher pins
# and three builder pins replaced by 40 ASCII a characters, respectively.
# Keep the manifest workflow's independent, immutable pin in the root hash.
# Build and sign are separate jobs on distinct ephemeral runners in group 13.
BUILDER_HASH = "de6c90e19f7b23eda6dacbe32266419be67a503a34a7ba7af2f145801fd0f285"
ROOT_HASH = "91a29e51191dc7c4c97e9e0c1bdcce5c243c9905610309c6a717611767970545"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def build_options(image, dockerfile, arg, tag, sha):
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid source commit")
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+((a|b|rc)[0-9]+|-[0-9A-Za-z.-]+)?", tag)
            and len(tag) <= 129, "Invalid release tag")
    inputs = {
        PREFIX + "api": ("pkgs/relay-api/Dockerfile", ""),
        PREFIX + "postfix": ("pkgs/relay-api/Dockerfile.postfix",
                             re.escape(f"RELAY_API_IMAGE={PREFIX}api@") + DIGEST),
        PREFIX + "uix": ("pkgs/relay-uix/Dockerfile", re.escape(f"RELAY_IMAGE_VERSION={tag}")),
    }
    require(image in inputs and dockerfile == inputs[image][0] and re.fullmatch(inputs[image][1], arg),
            "Unexpected image, Dockerfile or build argument")
    version = tag[1:]
    tags = [version]
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        tags += [version.rsplit(".", 1)[0], version.split(".")[0], "latest"]
    return [
        "--platform", "linux/amd64", "--file", dockerfile,
        "--label", f"org.opencontainers.image.source={SOURCE}",
        "--label", f"org.opencontainers.image.revision={sha}",
        "--label", f"org.opencontainers.image.version={version}",
        *(["--build-arg", arg] if arg else []),
        *(item for name in tags for item in ("--tag", f"{image}:{name}")),
        "--provenance=mode=max,version=v0.2", "--sbom=true", "--push",
    ]


def github(path, token):
    request = Request(f"https://api.github.com/{path}", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
    })
    with urlopen(request, timeout=25) as response:
        return json.load(response)


def verify_workflow(path, commit, pin, count, fingerprint, token):
    response = github(f"repos/{REPOSITORY}/contents/{path}?ref={commit}", token)
    raw = base64.b64decode(response["content"])
    require(re.fullmatch(r"[0-9a-f]{40}", pin) and raw.count(pin.encode()) == count,
            "Workflow is missing exact release pins")
    normalized = raw.replace(pin.encode(), b"a" * 40)
    require(hashlib.sha256(normalized).hexdigest() == fingerprint, "Unreviewed release workflow")


def verify_attempt(component, sha, publisher, tag, token):
    """Bind the needs.build edge to reviewed workflow bytes and this GitHub attempt."""
    run_id, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    base = f"repos/{REPOSITORY}/actions/runs/{run_id}"
    run = github(base, token)
    require(run["id"] == run_id and run["run_attempt"] == attempt and run["event"] == "push"
            and run["head_sha"] == sha and run["head_branch"] == tag and run["path"] == ROOT
            and run["repository"]["id"] == 1446920242 and run["repository"]["private"]
            and os.environ["GITHUB_WORKFLOW_REF"] == f"{REPOSITORY}/{ROOT}@refs/tags/{tag}",
            "Unexpected private release run")
    workflows = run["referenced_workflows"]
    prefix = f"{REPOSITORY}/{BUILDER}@"
    build, = [w for w in workflows if w["path"].startswith(prefix)]
    require(build["path"] == prefix + build["sha"], "Builder must be pinned by SHA")
    identity = f"{PUBLISHER.removeprefix('https://github.com/')}@{publisher}"
    require(any(w["path"] == identity and w["sha"] == publisher for w in workflows),
            "Unexpected signer pin")
    verify_workflow(ROOT, sha, build["sha"], 3, ROOT_HASH, token)
    verify_workflow(BUILDER, build["sha"], publisher, 2, BUILDER_HASH, token)

    # Require the matching successful private job, not a same-named step
    # or a user-supplied artifact. Allow briefly for jobs API propagation.
    signer = int(os.environ["SIGNER_CHECK"])
    for index in range(7):
        jobs = github(f"{base}/attempts/{attempt}/jobs?per_page=100", token)["jobs"]
        builds = [j for j in jobs if j["name"] == f"{component} / build"]
        signs = [j for j in jobs if j["name"] == f"{component} / sign / trusted"]
        if len(builds) == len(signs) == 1 and builds[0]["status"] == "completed":
            before, current = builds[0], signs[0]
            require(before["head_sha"] == current["head_sha"] == sha
                    and before["runner_group_id"] == 13 and before["conclusion"] == "success"
                    and current["runner_group_id"] == 13
                    and before["runner_id"] and current["runner_id"]
                    and before["runner_id"] != current["runner_id"]
                    and current["check_run_url"].endswith(f"/check-runs/{signer}"),
                    "Unexpected build or signer job")
            return
        if index < 6:
            time.sleep(5)
    raise ValueError("Missing builder or signer in this run attempt")


def check_package(image, token):
    package = image.split("/")[-1]
    info = github(f"orgs/groupsum/packages/container/{package}", token)
    require(info["visibility"] == "private" and info["name"] == package, "Expected private package")


def check_predicate(predicate, sha):
    require(predicate["buildType"] == "https://mobyproject.org/buildkit@v1", "Expected BuildKit")
    args = predicate["invocation"]["parameters"]["args"]
    require(args.get("label:org.opencontainers.image.source") == SOURCE
            and args.get("label:org.opencontainers.image.revision") == sha,
            "Provenance source or revision mismatch")


def check_subject(statement, digest):
    require(any(item["digest"].get("sha256") == digest.split(":")[1] for item in statement["subject"]),
            "Attestation subject mismatch")


def pulled_predicate(layout, digest, sha):
    """Read the actual attestation layers bound to the one runnable manifest."""
    def read(ref):
        require(re.fullmatch(DIGEST, ref), "Malformed OCI digest")
        data = (layout / "blobs" / "sha256" / ref[7:]).read_bytes()
        require(hashlib.sha256(data).hexdigest() == ref[7:], "OCI digest mismatch")
        return json.loads(data)

    entries = read(digest)["manifests"]
    image, = [e for e in entries if e["platform"]["os"] == "linux"
              and e["platform"]["architecture"] == "amd64"]
    require(len(entries) == 2, "Expected one image and its attestations")
    attest, = [e for e in entries if e != image]
    annotations = attest["annotations"]
    require(annotations["vnd.docker.reference.type"] == "attestation-manifest"
            and annotations["vnd.docker.reference.digest"] == image["digest"],
            "Unbound attestation manifest")
    config = read(read(image["digest"])["config"]["digest"])
    labels = config["config"]["Labels"]
    require(labels["org.opencontainers.image.source"] == SOURCE
            and labels["org.opencontainers.image.revision"] == sha,
            "Unexpected published image labels")
    predicates = {}
    for layer in read(attest["digest"])["layers"]:
        if layer["mediaType"] != "application/vnd.in-toto+json":
            continue
        statement = read(layer["digest"])
        check_subject(statement, image["digest"])
        kind = statement["predicateType"]
        require(kind not in predicates, "Duplicate attestation")
        predicates[kind] = statement["predicate"]
    require(predicates.get(SPDX, {}).get("spdxVersion", "").startswith("SPDX-"), "Missing SBOM")
    require(SLSA in predicates, "Missing SLSA v0.2 provenance")
    check_predicate(predicates[SLSA], sha)
    return predicates[SLSA]


def readback(ref, authfile, layout):
    anonymous = subprocess.run(["skopeo", "inspect", "--no-creds", "--raw", f"docker://{ref}"],
                               text=True, capture_output=True)
    require(anonymous.returncode != 0 and re.search(
        r"\b(unauthorized|denied|authentication required|401|403)\b", anonymous.stderr, re.I),
        "Anonymous read did not return an authentication denial")
    subprocess.run(["skopeo", "copy", "--all", "--preserve-digests", "--src-authfile", str(authfile),
                    f"docker://{ref}", f"oci:{layout}:release"], check=True)


def sign(ref, publisher_sha, sha, predicate_file):
    identity = ["--certificate-identity", f"{PUBLISHER}@{publisher_sha}",
                "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"]
    subprocess.run(["cosign", "sign", "--yes", ref], check=True)
    subprocess.run(["cosign", "attest", "--yes", "--type", "slsaprovenance",
                    "--predicate", str(predicate_file), ref], check=True)
    subprocess.run(["cosign", "verify", *identity, ref], check=True, stdout=subprocess.DEVNULL)
    verified = subprocess.check_output(["cosign", "verify-attestation", "--type", "slsaprovenance",
                                        *identity, ref], text=True)
    require(verified.strip(), "No verified provenance")
    for row in verified.splitlines():
        if row.strip():
            statement = json.loads(base64.b64decode(json.loads(row)["payload"], validate=True))
            require(statement["predicateType"] == SLSA, "Unexpected signed provenance schema")
            check_subject(statement, ref.split("@")[1])
            check_predicate(statement["predicate"], sha)


def check_version(image, tag, digest, authfile):
    manifest = subprocess.check_output(["skopeo", "inspect", "--raw", "--authfile", str(authfile),
                                        f"docker://{image}:{tag[1:]}"])
    require("sha256:" + hashlib.sha256(manifest).hexdigest() == digest, "Version digest mismatch")


def main(mode):
    require(mode in ("build", "sign"), "Expected build or sign")
    image, sha = os.environ["IMAGE"], os.environ["GITHUB_SHA"]
    tag = os.environ["GITHUB_REF_NAME"]
    options = build_options(image, os.environ["DOCKERFILE"], os.environ["BUILD_ARG"], tag, sha)
    token = os.environ.pop("GH_TOKEN")
    if mode == "sign":
        publisher = os.environ["PUBLISHER_SHA"]
        digest = os.environ["TRUSTED_DIGEST"]
        require(re.fullmatch(DIGEST, digest), "Missing trusted digest")
        verify_attempt(image.removeprefix(PREFIX), sha, publisher, tag, token)
    else:
        require(not os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"), "Build must not receive OIDC")
    comparison = github(f"repos/{REPOSITORY}/compare/{sha}...master", token)
    require(comparison["merge_base_commit"]["sha"] == sha, "Tag is outside reviewed master history")
    check_package(image, token)

    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as directory:
        tmp = Path(directory)
        config = tmp / "docker"
        config.mkdir(mode=0o700)
        plugins = Path(os.environ.get("DOCKER_CONFIG", Path.home() / ".docker")) / "cli-plugins"
        if plugins.is_dir():
            (config / "cli-plugins").symlink_to(plugins, target_is_directory=True)
        os.environ["DOCKER_CONFIG"] = str(config)
        subprocess.run(["docker", "login", "ghcr.io", "--username", os.environ["GITHUB_ACTOR"],
                        "--password-stdin"], input=token, text=True, check=True)
        if mode == "build":
            metadata = tmp / "metadata.json"
            # --push selects the isolated native BuildKit lease. Credentials
            # and the trusted publisher checkout stay outside the context.
            subprocess.run(["docker", "buildx", "build", *options, "--metadata-file", str(metadata), "."],
                           check=True, cwd="relay", env=dict(os.environ, BUILDX_METADATA_PROVENANCE="max"))
            digest = json.loads(metadata.read_bytes())["containerimage.digest"]
            require(re.fullmatch(DIGEST, digest), "Missing immutable BuildKit digest")
            check_package(image, token)
        ref = f"{image}@{digest}"
        layout = tmp / "oci"
        check_version(image, tag, digest, config / "config.json")
        readback(ref, config / "config.json", layout)
        predicate = pulled_predicate(layout, digest, sha)
        if mode == "sign":
            path = tmp / "predicate.json"
            path.write_text(json.dumps(predicate), encoding="utf-8")
            sign(ref, publisher, sha, path)
        print(f"Verified private {mode} for {ref}")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"digest={digest}", file=output)


if __name__ == "__main__":
    main(*sys.argv[1:])
