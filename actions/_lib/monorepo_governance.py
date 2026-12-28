"""Shared, read-only governance checks and release-candidate planning."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory


ADAPTERS = {"pypi": "python", "npm": "pnpm", "cargo": "cargo"}
MANIFESTS = {"pypi": "pyproject.toml", "npm": "package.json", "cargo": "Cargo.toml"}
UV = ("uv", "run", "--locked", "--all-packages")


def run(*args, cwd=None, capture=False):
    tool = shutil.which(args[0])
    if tool is None:
        raise ValueError(f"Required tool is unavailable: {args[0]}")
    return subprocess.run(
        (tool, *args[1:]), cwd=cwd, text=True, capture_output=capture, check=True
    ).stdout


def toml(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_report(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def inside(root, relative):
    value = Path(relative)
    if value.is_absolute() or ".." in value.parts:
        raise ValueError(f"Invalid workspace path: {relative}")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or path != root / value:
        raise ValueError(f"Workspace path resolves through an alias: {relative}")
    return path


def component_rows(root):
    rows = toml(root / "index.toml")["packages"]
    for row in rows:
        if row["ecosystem"] not in MANIFESTS:
            raise ValueError(f"No governed adapter for {row['id']}: {row['ecosystem']}")
        if not re.fullmatch(r"pkgs/\d{3}-[\w-]+/[\w.-]+", row["path"], re.ASCII):
            raise ValueError(f"Expected a numbered package path: {row['path']}")
        if Path(row["path"]).parent.name != row["layer"]:
            raise ValueError(f"Index layer and package path disagree: {row['id']}")
        inside(root, row["path"])
    return rows


def profile(root):
    value = toml(root / ".github/monorepo.toml")
    if value.get("schema_version") != 1:
        raise ValueError("Unsupported monorepo profile schema")
    if value.get("ssot_profile") not in {"root", "workspace"}:
        raise ValueError("Select a root or workspace SSOT profile")
    if any(
        type(value.get(key, False)) is not bool
        for key in ("release", "coverage", "notice", "merge_queue")
    ):
        raise ValueError("Expected boolean profile capabilities")
    ecosystems = value.get("ecosystems", [])
    if not isinstance(ecosystems, list) or any(
        item not in MANIFESTS for item in ecosystems
    ):
        raise ValueError("Invalid profile ecosystems")
    return value


def ecosystems_for(root, config, rows):
    ecosystems = set(config.get("ecosystems", [])) | {row["ecosystem"] for row in rows}
    for ecosystem, manifest in MANIFESTS.items():
        if any((root / "pkgs").glob(f"*/*/{manifest}")):
            ecosystems.add(ecosystem)
    if (root / "package.json").is_file() or (root / "pnpm-workspace.yaml").is_file():
        ecosystems.add("npm")
    if (root / "Cargo.toml").is_file():
        ecosystems.add("cargo")
    return ecosystems


def preserve_base_obligations(checked_config, ecosystems):
    event_name = os.getenv("GITHUB_EVENT_NAME")
    if event_name not in {"pull_request", "merge_group"}:
        return
    event = json_file(Path(os.environ["GITHUB_EVENT_PATH"]))
    base = (
        event["pull_request"]["base"]["sha"]
        if event_name == "pull_request"
        else event["merge_group"]["base_sha"]
    )
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ValueError("Invalid protected base revision")
    run("git", "cat-file", "-e", f"{base}^{{commit}}")
    paths = run(
        "git",
        "ls-tree",
        "--name-only",
        base,
        "--",
        ".github/monorepo.toml",
        capture=True,
    ).splitlines()
    if not paths:
        return
    prior = tomllib.loads(
        run("git", "show", f"{base}:.github/monorepo.toml", capture=True)
    )
    for flag in ("coverage", "release", "notice", "merge_queue"):
        if prior.get(flag) and not checked_config.get(flag):
            raise ValueError(f"The protected base still requires {flag}")
    if (
        prior.get("ssot_profile") == "workspace"
        and checked_config.get("ssot_profile") != "workspace"
    ):
        raise ValueError("The protected base still requires the SSOT workspace profile")
    if (
        "index.toml"
        in run(
            "git", "ls-tree", "--name-only", base, "--", "index.toml", capture=True
        ).splitlines()
    ):
        base_index = tomllib.loads(
            run("git", "show", f"{base}:index.toml", capture=True)
        )
        ecosystems.update(row["ecosystem"] for row in base_index["packages"])
    ecosystems.update(prior.get("ecosystems", []))


def require_file(root, relative):
    target = inside(root, relative)
    if not target.is_file() or not target.stat().st_size:
        raise ValueError(f"Missing required file: {relative}")
    return target


def required_workflows(config):
    routes = {"ci": "monorepo-ci", "ssot-governance": "ssot-governance"}
    if config.get("coverage"):
        routes["branch-coverage"] = "python-branch-coverage"
    if config.get("release"):
        routes.update(
            {
                "release-prepare": "monorepo-release-prepare",
                "release": "monorepo-release",
            }
        )
    return routes


def layout(root, config, rows, ecosystems):
    for name in (
        "README.md",
        "LICENSE",
        "pyproject.toml",
        "uv.lock",
        ".github/CODEOWNERS",
        ".ssot/registry.json",
        "docs/brands.toml",
    ):
        require_file(root, name)
    if config.get("notice"):
        require_file(root, "NOTICE")
    for directory in (
        "pkgs",
        "tests/governance",
        "tests/conformance",
        "tests/integration",
        ".ssot/evidence",
        ".ssot/specs",
    ):
        if not inside(root, directory).is_dir():
            raise ValueError(f"Missing required directory: {directory}")
    if config["ssot_profile"] == "workspace":
        require_file(root, ".ssot/workspace.json")
    root_manifest = toml(root / "pyproject.toml")
    if root_manifest.get("tool", {}).get("uv", {}).get("package") is not False:
        raise ValueError("The root must be a virtual uv project")
    if (
        not {"dev", "governance", "test", "lint"}
        <= root_manifest.get("dependency-groups", {}).keys()
    ):
        raise ValueError("Missing common uv development groups")
    if "npm" in ecosystems:
        npm = json_file(require_file(root, "package.json"))
        require_file(root, "pnpm-workspace.yaml")
        require_file(root, "pnpm-lock.yaml")
        if npm.get("private") is not True or not re.fullmatch(
            r"pnpm@\d+\.\d+\.\d+", npm.get("packageManager", "")
        ):
            raise ValueError("The npm tooling root must be private and pin pnpm")
    if "cargo" in ecosystems:
        for filename in ("Cargo.toml", "Cargo.lock"):
            require_file(root, filename)
    for row in rows:
        for filename in (MANIFESTS[row["ecosystem"]], "README.md", "LICENSE"):
            require_file(root, f"{row['path']}/{filename}")
        if config.get("notice"):
            require_file(root, f"{row['path']}/NOTICE")
    for caller, shared in required_workflows(config).items():
        path = require_file(root, f".github/workflows/{caller}.yml")
        source = path.read_text(encoding="utf-8")
        verify_caller(path, source, shared, config)


def verify_caller(path, source, shared, config):
    """Check the workflow and helper independently for organization-local mirrors."""
    owner = "cobycloud/actions"
    revision = config.get("actions_ref")
    mirror = config.get("workflow_mirror_ref")
    if mirror is not None and shared in ("monorepo-ci", "ssot-governance"):
        owner = config.get("repository", "")
        if (
            not re.fullmatch(r"[\w.-]+/[\w.-]+", owner, re.ASCII)
            or owner != os.getenv("GITHUB_REPOSITORY", owner)
            or not re.fullmatch(r"[a-f0-9]{40}", mirror)
            or not re.fullmatch(r"[a-f0-9]{40}", revision or "")
        ):
            raise ValueError(f"{path}: invalid repository-local workflow pin")
    else:
        mirror = None
    reference = (
        rf"(?m)^\s+uses: {re.escape(owner)}/\.github/workflows/reusable-{shared}\.yml"
        r"@([0-9a-f]{40})[ \t]*$"
    )
    match = re.search(reference, source)
    if not match or re.search(r"(?m)^\s+steps:", source):
        raise ValueError(f"{path}: expected a pinned, thin reusable workflow caller")
    if (mirror or revision) and (mirror or revision) != match[1]:
        raise ValueError(f"{path}: caller pin differs from the profile")
    helper = revision if mirror else match[1]
    if not re.search(
        rf'(?m)^\s+actions-revision: ["\']?{helper}["\']?[ \t]*$', source
    ):
        raise ValueError(f"{path}: actions-revision differs from the catalog pin")


def reconcile(root, ecosystems):
    run("index-toml", "--file", "index.toml", "validate")
    for ecosystem in sorted(ecosystems):
        adapter = ADAPTERS[ecosystem]
        result = subprocess.run(
            [
                "index-toml",
                "--file",
                "index.toml",
                "check",
                "--workspace-root",
                ".",
                "--adapter",
                adapter,
                "--format",
                "json",
            ],
            text=True,
            capture_output=True,
        )
        if result.returncode not in (0, 1) or not result.stdout:
            raise ValueError(
                result.stderr or f"Index adapter {adapter} returned no report"
            )
        report = json.loads(result.stdout)
        differences = [
            item
            for item in report["differences"]
            if not (
                adapter == "pnpm"
                and item["code"] == "missing_index_record"
                and item["manifest"] == "package.json"
                and item["actual"] == "."
                and json_file(root / "package.json")["private"] is True
            )
        ]
        if differences or report["diagnostics"]:
            raise ValueError(
                f"{adapter} index reconciliation failed: {differences + report['diagnostics']}"
            )


def registries(root, config):
    if config["ssot_profile"] == "root":
        return {json_file(root / ".ssot/registry.json")["repo"]["id"]: root}
    workspace = json_file(root / ".ssot/workspace.json")
    members = workspace["registries"]
    if members.get(workspace["root_registry_id"]) != ".":
        raise ValueError("SSOT workspace must include its root registry")
    return {key: inside(root, value) for key, value in sorted(members.items())}


def verify_report(report, requested=None):
    expected = [row["id"] for row in report.get("resolved_tests", [])]
    if "resolved_test_ids" in report:
        expected = report["resolved_test_ids"]
    actual = [row["test_id"] for row in report["cases"] if row["outcome"] == "passed"]
    if (
        not expected
        or (requested is not None and sorted(requested) != sorted(expected))
        or len(expected) != len(set(expected))
        or len(actual) != len(report["cases"])
        or sorted(actual) != sorted(expected)
    ):
        raise ValueError("Expected one passing result for every SSOT-linked case")


def linked_ids(rows):
    ids = []
    for row in rows:
        execution = row.get("execution")
        if execution is None or not row.get("feature_ids"):
            continue
        if not isinstance(execution, dict):
            raise TypeError("Expected an execution object or null")
        if execution.get("argv"):
            ids.append(row["id"])
    return ids


def ssot_checks(root, config, reports, mode):
    members = registries(root, config)
    source = run("git", "rev-parse", "HEAD", capture=True).strip()
    if source != os.getenv("GITHUB_SHA", source):
        raise ValueError("Registry checkout differs from the workflow candidate")
    manifest = {"candidate_sha": source, "reports": []}
    for index, (registry_id, path) in enumerate(members.items()):
        print(f"{mode}: {registry_id}", flush=True)
        relative = str(path.relative_to(root))
        report = reports / f"{mode}-{index}.json"
        if mode == "validate":
            native = inside(path, ".ssot/reports/validation.report.json")
            original = native.read_bytes() if native.exists() else None
            try:
                native.unlink(missing_ok=True)
                run(*UV, "ssot", "validate", relative, "--write-report")
                if json_file(native).get("passed") is not True:
                    raise ValueError(f"Failed SSOT validation for {registry_id}")
                shutil.copyfile(native, report)
            finally:
                if original is None:
                    native.unlink(missing_ok=True)
                else:
                    native.write_bytes(original)
        elif mode == "preview":
            report.write_text(
                run(
                    *UV,
                    "ssot",
                    "registry",
                    "sync-statuses",
                    relative,
                    "--dry-run",
                    capture=True,
                ),
                encoding="utf-8",
            )
        else:
            data = json_file(path / ".ssot/registry.json")
            ids = linked_ids(data["tests"])
            if not ids and path != root:
                continue
            if not ids:
                raise ValueError(
                    "Root registry must register an executable governance case"
                )
            run(
                *UV,
                "ssot",
                "test",
                "run",
                relative,
                "--ids",
                *ids,
                "--evidence-output",
                str(report),
            )
            verify_report(json_file(report), requested=ids)
        manifest["reports"].append({
            "registry_id": registry_id, "path": relative, "file": report.name,
            "sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
        })
    write_report(reports / "manifest.json", manifest)


def coverage(root, rows, minimum, reports):
    if not 0 <= minimum <= 100:
        raise ValueError("Coverage minimum must be between 0 and 100")
    sources = []
    for row in rows:
        if row["ecosystem"] == "pypi":
            source = inside(root, f"{row['path']}/src")
            if not source.is_dir():
                raise ValueError(f"Missing Python coverage source: {source}")
            sources.append(source)
    if not sources:
        write_report(
            reports / "coverage-status.json",
            {"applicable": False, "reason": "No indexed Python runtime packages"},
        )
        return
    xml = reports / "coverage.xml"
    html = reports / "html"
    run(
        *UV,
        "pytest",
        "--import-mode=importlib",
        "--cov-branch",
        *(f"--cov={path}" for path in sources),
        "--cov-report=term-missing",
        f"--cov-report=xml:{xml}",
        f"--cov-report=html:{html}",
        *([f"--cov-fail-under={minimum}"] if minimum else []),
    )
    if not xml.is_file() or not (html / "index.html").is_file():
        raise ValueError("Coverage completed without XML and HTML reports")


def native_artifacts(root, rows, ecosystem, reports):
    packages = []
    for row in rows:
        if row["ecosystem"] != ecosystem:
            continue
        path = inside(root, row["path"])
        with TemporaryDirectory(prefix=f"monorepo-{ecosystem}-") as temporary:
            directory = Path(temporary)
            if ecosystem == "cargo":
                run(
                    "cargo",
                    "package",
                    "--locked",
                    "--package",
                    row["name"],
                    "--target-dir",
                    str(directory),
                )
                (archive,) = (directory / "package").glob("*.crate")
                installed = directory / "installed"
                with tarfile.open(archive) as artifact:
                    artifact.extractall(installed, filter="data")
                (manifest,) = installed.glob("*/Cargo.toml")
                run(
                    "cargo",
                    "test",
                    "--locked",
                    "--manifest-path",
                    str(manifest),
                    cwd=installed,
                )
                continue
            run("pnpm", "pack", "--pack-destination", str(directory), cwd=path)
            (tarball,) = directory.glob("*.tgz")
            write_report(
                directory / "package.json", {"private": True, "type": "module"}
            )
            run(
                "npm",
                "install",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                str(tarball),
                cwd=directory,
            )
            run(
                "node",
                "--input-type=module",
                "-e",
                "await import(process.argv[1])",
                row["name"],
                cwd=directory,
            )
            target = reports / tarball.name
            if target.exists():
                raise ValueError("Duplicate npm tarball")
            shutil.copyfile(tarball, target)
            packages.append({
                "id": row["id"], "name": row["name"],
                "version": json_file(path / "package.json")["version"],
                "file": target.name, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            })
    if ecosystem == "npm":
        if not packages:
            raise ValueError("No indexed npm packages tested")
        write_report(reports / "npm.json", {
            "source": run("git", "rev-parse", "HEAD", capture=True).strip(),
            "packages": packages,
        })


def release_record(root, release_id, status):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:._-]{0,127}", release_id):
        raise ValueError("Invalid SSOT release ID")
    data = json_file(root / ".ssot/registry.json")
    matches = [row for row in data["releases"] if row["id"] == release_id]
    if len(matches) != 1 or matches[0]["status"] not in status:
        raise ValueError(
            f"{release_id}: expected one release with status in {sorted(status)}"
        )
    release = matches[0]
    boundaries = set(release.get("boundary_ids") or [release["boundary_id"]])
    frozen = {row["id"] for row in data["boundaries"] if row["frozen"]}
    if not boundaries or not boundaries <= frozen:
        raise ValueError("Release scope must consist of frozen boundaries")
    return release, sorted(boundaries)


def prepare(root, rows, release_id, reports):
    from packaging.version import Version
    from packaging.utils import canonicalize_name

    release, boundaries = release_record(
        root, release_id, {"draft", "candidate", "certified"}
    )
    registry = json_file(root / ".ssot/registry.json")
    selections = []
    for evidence in registry["evidence"]:
        if (
            evidence["id"] not in release["evidence_ids"]
            or evidence["kind"] != "release-preparation"
        ):
            continue
        if evidence["status"] not in {"collected", "passed"}:
            raise ValueError(
                "Release preparation evidence must be reviewed and collected"
            )
        selections.append(json_file(require_file(root, evidence["path"])))
    if len(selections) != 1:
        raise ValueError("Expected one release-preparation evidence document")
    (selection,) = selections
    if selection["release_id"] != release_id or set(selection["boundary_ids"]) != set(
        boundaries
    ):
        raise ValueError("Preparation evidence scope differs from the frozen release")
    member = selection["package_id"]
    matches = [
        row for row in rows if row["id"] == member and row["ecosystem"] == "pypi"
    ]
    if len(matches) != 1:
        raise ValueError(
            "The initial release preparation lane requires one indexed Python package"
        )
    (row,) = matches
    filename = inside(root, f"{row['path']}/pyproject.toml")
    project = toml(filename)["project"]
    version = Version(release["version"])
    if version <= Version(project["version"]):
        raise ValueError("The reviewed SSOT release version must advance the package")
    tag = f"{canonicalize_name(project['name'])}/v{version}"
    if run("git", "tag", "--list", tag, capture=True).strip():
        raise ValueError(f"Release tag already exists: {tag}")
    write_report(
        reports / "release-plan.json",
        {
            "release_id": release_id,
            "boundaries": boundaries,
            "source": os.environ["GITHUB_SHA"],
            "package_id": member,
            "package": project["name"],
            "manifest": filename.relative_to(root).as_posix(),
            "version": str(version),
            "tag": tag,
            "destination": "pypi",
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "layout",
            "index",
            "validate",
            "linked",
            "preview",
            "coverage",
            "prepare",
            "npm-artifacts",
            "cargo-artifacts",
        ],
    )
    parser.add_argument("reports", type=Path)
    args = parser.parse_args()
    args.reports.mkdir(parents=True, exist_ok=True)
    root = Path.cwd().resolve()
    config = profile(root)
    rows = component_rows(root)
    ecosystems = ecosystems_for(root, config, rows)
    if args.command in {"layout", "index"}:
        preserve_base_obligations(config, ecosystems)
    if args.command == "layout":
        layout(root, config, rows, ecosystems)
        write_report(args.reports / "ecosystems.json", sorted(ecosystems))
        if output := os.getenv("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                for ecosystem in ADAPTERS:
                    stream.write(
                        f"{ecosystem}={str(ecosystem in ecosystems).lower()}\n"
                    )
    elif args.command == "index":
        reconcile(root, ecosystems)
    elif args.command == "coverage":
        coverage(root, rows, float(os.environ["COVERAGE_MINIMUM"]), args.reports)
    elif args.command == "prepare":
        prepare(root, rows, os.environ["RELEASE_ID"], args.reports)
    elif args.command.endswith("-artifacts"):
        native_artifacts(root, rows, args.command.removesuffix("-artifacts"), args.reports)
    else:
        ssot_checks(root, config, args.reports, args.command)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"monorepo governance: {error}")
