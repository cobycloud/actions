"""Plan, build, verify, and deliver pure-Python uv workspace distributions."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
import xml.etree.ElementTree as ET
from email.parser import BytesParser
from graphlib import TopologicalSorter
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

DEFAULT_README_STANDARDS_VERSION = "0.2.0"


def run(*command, cwd=None, capture=False, env=None):
    print("+", *command, file=sys.stderr, flush=True)
    return subprocess.run(
        command, cwd=cwd, env=env, check=True, text=True, capture_output=capture
    ).stdout


def document(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def workspace_metadata():
    return json.loads(
        run(
            "uv",
            "workspace",
            "metadata",
            "--locked",
            "--preview-features",
            "workspace-metadata",
            capture=True,
        )
    )


def discover():
    metadata = workspace_metadata()
    root = Path.cwd()
    members = {}
    identities = {}
    for row in metadata["members"]:
        path = Path(row["path"]).resolve()
        relative = path.relative_to(root)
        manifest = document(path / "pyproject.toml")
        project = manifest["project"]
        name = canonicalize_name(project["name"], validate=True)
        locked = metadata["resolution"][row["id"]]
        if name != row["name"] or name in members:
            raise ValueError(f"Invalid or duplicate workspace member {row}")
        if (
            "build-system" not in manifest
            or manifest.get("tool", {}).get("uv", {}).get("package") is False
        ):
            if relative == Path("."):
                continue
            raise ValueError(f"{relative} must declare a build system")
        config = manifest.get("tool", {}).get("cobycloud", {}).get("distribution", {})
        publish = config.get("pypi", True)
        if not isinstance(publish, bool):
            raise ValueError(f"{name}: pypi must be a boolean")
        members[name] = {
            "name": name,
            "path": relative.as_posix(),
            "version": locked["version"],
            "requires_python": project.get("requires-python", ""),
            "pypi": publish,
        }
        identities[row["id"]] = name
    if not members:
        raise ValueError("Expected at least one buildable workspace member")
    for package_id, name in identities.items():
        edges = metadata["resolution"][package_id].get("dependencies", [])
        members[name]["dependencies"] = sorted(
            {identities[edge["id"]] for edge in edges if edge["id"] in identities}
        )
    graph = {name: row["dependencies"] for name, row in sorted(members.items())}
    ordered = [members[name] for name in TopologicalSorter(graph).static_order()]
    return ordered


def check_readme_version(manifest):
    # Only a direct, exact governance pin opts into brand palettes.
    governance = manifest.get("dependency-groups", {}).get("governance", [])
    expected = DEFAULT_README_STANDARDS_VERSION
    if "readme-standards==0.3.0" in governance:
        expected = "0.3.0"
    try:
        installed = version("readme-standards")
    except PackageNotFoundError:
        installed = "absent"
    if installed != expected:
        raise ValueError(
            f"The locked governance environment must install readme-standards=="
            f"{expected}; found {installed}"
        )


def check_readmes():
    root = Path.cwd().resolve()
    check_readme_version(document(root / "pyproject.toml"))
    member_paths = {
        Path(row["path"]).resolve().relative_to(root)
        for row in workspace_metadata()["members"]
    }
    expected = {Path("."): "workspace-guide-v1"}
    expected.update(
        (path, "package-guide-v1") for path in sorted(member_paths) if path != Path(".")
    )
    for path, policy in expected.items():
        manifest_path = path / "pyproject.toml"
        settings = document(manifest_path).get("tool", {}).get("readme_standards")
        actual = settings.get("policy") if isinstance(settings, dict) else None
        if actual != policy:
            raise ValueError(
                f"{manifest_path.as_posix()}: expected [tool.readme_standards].policy = "
                f'"{policy}"; found {actual!r}'
            )
    for path in expected:
        run(
            sys.executable,
            "-m",
            "readme_standards.cli",
            "check",
            "--root",
            path.as_posix(),
        )
    print(f"Verified workspace and {len(expected) - 1} member README(s).")


def index_check(members, refresh=False):
    path = Path("index.toml")
    index = document(path)
    if index.get("schema_version") == "2.0.0":
        if refresh:
            raise ValueError("Reconcile v2 layout declarations explicitly before qualification")
        index = json.loads(run("index-toml", "--file", str(path), "resolve", capture=True))
    layers = {layer["id"] for layer in index["layers"]}
    rows = [row for row in index.get("packages", []) if row.get("ecosystem") == "pypi"]
    expected = {(row["name"], row["path"]) for row in members}
    current = {(canonicalize_name(row["name"]), row["path"]) for row in rows}
    if len(current) != len(rows):
        raise ValueError("Duplicate Python index row")
    if refresh:
        for name, member_path in sorted(expected - current):
            layer = Path(member_path).parent.name
            if layer not in layers:
                raise ValueError(f"{member_path}: declare layer {layer} in index.toml")
            order = (
                max(
                    (
                        row["order"]
                        for row in index.get("packages", [])
                        if row["layer"] == layer
                    ),
                    default=-1,
                )
                + 1
            )
            data = {
                "layer": layer,
                "order": order,
                "path": member_path,
                "ecosystem": "pypi",
                "name": name,
            }
            run(
                "index-toml",
                "--file",
                str(path),
                "package",
                "add",
                name,
                json.dumps(data),
            )
            index["packages"] = [*index.get("packages", []), data]
        run(
            "index-toml",
            "--file",
            str(path),
            "sync",
            "--workspace-root",
            ".",
            "--adapter",
            "python",
            "--write",
        )
        return index_check(members)
    if expected != current:
        raise ValueError(
            f"Python index membership drift. Missing {sorted(expected - current)}; stale {sorted(current - expected)}"
        )
    run("index-toml", "--file", str(path), "validate")
    run(
        "index-toml",
        "--file",
        str(path),
        "check",
        "--workspace-root",
        ".",
        "--adapter",
        "python",
    )


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifacts(package_dir, member):
    (wheel,) = package_dir.glob("*.whl")
    (sdist,) = package_dir.glob("*.tar.gz")
    name, version, _, tags = parse_wheel_filename(wheel.name)
    if name != member["name"] or version != Version(member["version"]):
        raise ValueError(f"Wheel identity disagrees with the lock: {wheel}")
    if any(tag.abi != "none" or tag.platform != "any" for tag in tags):
        raise ValueError(f"{wheel}: this workflow builds universal Python wheels")
    with ZipFile(wheel) as archive:
        (info,) = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        wheel_info = BytesParser().parsebytes(archive.read(info))
    with tarfile.open(sdist) as archive:
        (info,) = [
            entry
            for entry in archive
            if entry.name.count("/") == 1 and entry.name.endswith("/PKG-INFO")
        ]
        sdist_info = BytesParser().parse(archive.extractfile(info))
    for metadata in (wheel_info, sdist_info):
        if (
            canonicalize_name(metadata["Name"]) != name
            or Version(metadata["Version"]) != version
            or SpecifierSet(metadata.get("Requires-Python", ""))
            != SpecifierSet(member["requires_python"])
        ):
            raise ValueError(
                f"Distribution metadata disagrees with the plan: {package_dir}"
            )
    return wheel, sdist


def build(destination):
    members = discover()
    destination.mkdir(parents=True, exist_ok=False)
    for member in members:
        package_dir = destination / member["name"]
        run(
            "uv",
            "build",
            "--package",
            member["name"],
            "--no-sources",
            "--out-dir",
            str(package_dir),
        )
        wheel, sdist = artifacts(package_dir, member)
        run(
            "readme-standards", "check", "--root", member["path"], "--wheel", str(wheel)
        )
        member["files"] = {file.name: digest(file) for file in (wheel, sdist)}
    write_json(
        destination / "plan.json",
        {
            "schema": 1,
            "source": run("git", "rev-parse", "HEAD", capture=True).strip(),
            "members": members,
        },
    )


def load_bundle(bundle, source):
    plan = json.loads((bundle / "plan.json").read_text(encoding="utf-8"))
    if plan["schema"] != 1 or plan["source"] != source or not plan["members"]:
        raise ValueError(
            "Unexpected distribution plan schema, source revision, or empty plan"
        )
    seen = set()
    for member in plan["members"]:
        name = member["name"]
        if canonicalize_name(name, validate=True) != name or name in seen:
            raise ValueError(f"Invalid or repeated member: {name}")
        if not set(member["dependencies"]).issubset(seen):
            raise ValueError(f"Invalid dependency order for {name}")
        package_dir = bundle / name
        files = artifacts(package_dir, member)
        if member["files"] != {file.name: digest(file) for file in files}:
            raise ValueError(f"Artifact hash mismatch for {name}")
        seen.add(name)
    return plan["members"]


def test_requirements(manifest):
    groups = manifest.get("dependency-groups", {})

    def expand(group, parents):
        if group in parents:
            raise ValueError(f"Cyclic test group: {group}")
        for entry in groups[group]:
            if isinstance(entry, str):
                yield entry
            else:
                yield from expand(entry["include-group"], parents | {group})

    return list(expand("test", set())) if "test" in groups else []


def interpreter(venv):
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def check_install(python, member, cwd):
    check = """
import importlib.metadata as md
from pathlib import Path
import sys
d = md.distribution(sys.argv[1])
assert Path(d.locate_file('')).resolve().is_relative_to(Path(sys.prefix).resolve())
assert d.version == sys.argv[2], (d.version, sys.argv[2])
assert '"editable": true' not in (d.read_text('direct_url.json') or '')
"""
    run(str(python), "-I", "-c", check, member["name"], member["version"], cwd=cwd)
    run("uv", "pip", "check", "--python", str(python), cwd=cwd)


def check_typed_consumer(member_root, artifact, venv, cell):
    consumer = member_root / "tests/typing/consumer.py"
    if not consumer.is_file():
        return
    if artifact.suffix == ".whl":
        markers = [p.relative_to(member_root / "src").as_posix()
                   for p in (member_root / "src").rglob("py.typed")]
        with ZipFile(artifact) as wheel:
            if not markers or not set(markers) <= set(wheel.namelist()):
                raise ValueError(f"{artifact.name}: missing py.typed")
    probe = cell / "consumer.py"
    shutil.copyfile(consumer, probe)
    run("ty", "check", "--python", str(venv), str(probe), cwd=cell)
    run(str(interpreter(venv)), "-I", str(probe), cwd=cell)


def isolated(bundle, python_version, license_plugin):
    root = Path.cwd()
    members = load_bundle(bundle, run("git", "rev-parse", "HEAD", capture=True).strip())
    wheels = {row["name"]: artifacts(bundle / row["name"], row)[0] for row in members}
    version = Version(
        run(
            "uv",
            "run",
            "--no-project",
            "--python",
            python_version,
            "python",
            "-c",
            "import platform; print(platform.python_version())",
            capture=True,
        ).strip()
    )
    if license_plugin != "license-gate":
        raise ValueError("The installed-artifact gate requires license-gate")
    tested = {}
    audits = {}
    with TemporaryDirectory(prefix="uv-distributions-") as directory:
        temporary = Path(directory).resolve()
        if temporary.is_relative_to(root):
            raise ValueError("Test directory must be outside the checkout")
        constraints = temporary / "constraints.txt"
        run(
            "uv",
            "export",
            "--locked",
            "--all-packages",
            "--no-emit-workspace",
            "--no-hashes",
            "--no-header",
            "--output-file",
            str(constraints),
            capture=True,
        )
        with constraints.open("a", encoding="utf-8") as stream:
            for name, wheel in wheels.items():
                stream.write(f"\n{name} @ {wheel.resolve().as_uri()}\n")
        locked_plugin_version = None
        if license_plugin not in wheels:
            versions = {
                row["version"]
                for row in document(root / "uv.lock")["package"]
                if row["name"] == license_plugin
                and row.get("source", {}).get("registry") == "https://pypi.org/simple"
            }
            if len(versions) != 1:
                raise ValueError(
                    "Lock exactly one published license-gate version in the root test group"
                )
            locked_plugin_version = versions.pop()
        root_requirements = test_requirements(document(root / "pyproject.toml"))
        for member in members:
            if not SpecifierSet(member["requires_python"]).contains(version):
                print(f"{member['name']}: Python {version} outside declared support")
                continue
            member_root = root / member["path"]
            requirements = [
                *root_requirements,
                *test_requirements(document(member_root / "pyproject.toml")),
            ]
            wheel, sdist = artifacts(bundle / member["name"], member)
            for index, artifact in enumerate((wheel, sdist)):
                cell = temporary / member["name"] / str(index)
                cell.mkdir(parents=True)
                shutil.copytree(member_root / "tests", cell / "tests")
                venv = cell / "venv"
                run("uv", "venv", "--python", python_version, str(venv), cwd=cell)
                python = interpreter(venv)
                plugin = []
                if member["name"] != license_plugin:
                    plugin.append(
                        str(wheels[license_plugin])
                        if license_plugin in wheels
                        else f"license-gate=={locked_plugin_version}"
                    )
                active_constraints = cell / "constraints.txt"
                active_constraints.write_text(
                    "".join(
                        line
                        for line in constraints.read_text(encoding="utf-8").splitlines(
                            keepends=True
                        )
                        if not line.startswith(f"{member['name']} @ ")
                    ),
                    encoding="utf-8",
                )
                run(
                    "uv",
                    "pip",
                    "install",
                    "--no-config",
                    "--python",
                    str(python),
                    "--constraint",
                    str(active_constraints),
                    str(artifact),
                    "pytest",
                    *requirements,
                    *plugin,
                    cwd=cell,
                )
                check_install(python, member, cell)
                check_typed_consumer(member_root, artifact, venv, cell)
                audit = [
                    f"--pylicense-package={member['name']}",
                    "--pylicense-mode=aggregate",
                ]
                run(
                    str(python),
                    "-I",
                    "-m",
                    "pytest",
                    "--import-mode=importlib",
                    "--junitxml=native.xml",
                    *audit,
                    "tests",
                    cwd=cell,
                )
                cases = ET.parse(cell / "native.xml").findall(".//testcase")
                passed = [case.attrib for case in cases if case.find("skipped") is None]
                license_cases = [
                    case
                    for case in passed
                    if case.get("classname", "").endswith(":license-aggregate")
                    or ":license-aggregate" in case["name"]
                ]
                if len(passed) == len(license_cases):
                    raise ValueError(f"{member['name']}: no native tests passed")
                if len(license_cases) != 1:
                    raise ValueError(
                        f"{member['name']}: expected exactly one passing license audit"
                    )
                audits.setdefault(member["name"], {})[artifact.name] = digest(artifact)
            tested[member["name"]] = member["files"]
    if not tested:
        raise ValueError(f"No members tested on Python {python_version}")
    write_json(
        bundle / "artifact-tests.json",
        {
            "source": run("git", "rev-parse", "HEAD", capture=True).strip(),
            "python": str(version),
            "passed": tested,
            "license_audits": audits,
        },
    )


def verify_coverage(bundle, reports, source):
    members = load_bundle(bundle, source)
    expected = {row["name"]: row["files"] for row in members}
    covered = set()
    for path in reports.rglob("artifact-tests.json"):
        report = json.loads(path.read_text(encoding="utf-8"))
        if report["source"] != source:
            raise ValueError("Stale artifact test report")
        for name, files in report["passed"].items():
            if name not in expected or files != expected[name]:
                raise ValueError(f"Incomplete or different tested artifacts: {name}")
            covered.add(name)
    if missing := expected.keys() - covered:
        raise ValueError(f"No passing wheel and sdist pair for {sorted(missing)}")
    print("Verified passing wheel and sdist pairs:", sorted(covered))


def registry_files(registry, member):
    url = f"https://{registry}/pypi/{member['name']}/{member['version']}/json"
    try:
        with urlopen(url, timeout=30) as response:
            result = json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise
    return {
        file["filename"]: file["digests"]["sha256"]
        for file in result["urls"]
        if not file["yanked"]
    }


def deliver(bundle, source, registry, python_version, project=None, phase="complete"):
    from time import sleep

    members = load_bundle(bundle, source)
    approval = json.loads((bundle / "publication.json").read_text(encoding="utf-8"))
    if approval["source"] != source or approval["registry"] != registry:
        raise ValueError("Publication approval differs from candidate or registry")
    eligible = validate_selection(members, approval["distributions"])
    if project:
        if project not in eligible:
            raise ValueError(f"Project outside approved publication scope: {project}")
        eligible = {project}
    if not eligible:
        raise ValueError("No PyPI-eligible distributions")
    for member in members:
        if member["name"] in eligible:
            for dependency in set(member["dependencies"]) - eligible:
                sibling = next(row for row in members if row["name"] == dependency)
                remote = registry_files(registry, sibling)
                if not all(remote.get(k) == v for k, v in sibling["files"].items()):
                    raise ValueError(
                        f"Unapproved prerequisite {dependency} must already be available with verified hashes"
                    )
    registry_index = f"https://{registry}/simple/"
    upload_url = (
        f"https://{registry if registry != 'pypi.org' else 'upload.pypi.org'}/legacy/"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("UV_", "PIP_"))
    }
    receipts = []
    for member in members:
        if member["name"] not in eligible:
            continue
        remote = registry_files(registry, member)
        for filename, expected in member["files"].items():
            if filename in remote and remote[filename] != expected:
                raise ValueError(f"Registry already has different bytes for {filename}")
        pending = [
            str(bundle / member["name"] / filename)
            for filename in member["files"]
            if filename not in remote
        ]
        if pending and phase == "verify":
            raise ValueError(
                f"Registry does not yet contain the approved files for {member['name']}"
            )
        if pending:
            run(
                "uv",
                "publish",
                "--no-config",
                "--trusted-publishing",
                "always",
                "--publish-url",
                upload_url,
                "--check-url",
                registry_index,
                *pending,
                env=env,
            )
        for attempt in range(6):
            remote = registry_files(registry, member)
            if all(
                remote.get(filename) == value
                for filename, value in member["files"].items()
            ):
                break
            if attempt < 5:
                sleep(5)
        else:
            raise ValueError(f"Registry readback differs for {member['name']}")
        if phase == "upload":
            continue
        with TemporaryDirectory(prefix="uv-registry-install-") as directory:
            cwd = Path(directory)
            venv = cwd / "venv"
            python = interpreter(venv)
            run("uv", "venv", "--python", python_version, str(venv), cwd=cwd, env=env)
            run(
                "uv",
                "pip",
                "install",
                "--no-config",
                "--no-cache",
                "--only-binary",
                ":all:",
                "--python",
                str(python),
                "--default-index",
                registry_index,
                f"{member['name']}=={member['version']}",
                cwd=cwd,
                env=env,
            )
            check_install(python, member, cwd)
        receipts.append({**member, "registry": registry, "registry_install": "passed"})
        write_json(bundle / "delivery.json", {"source": source, "members": receipts})


def verify_ssot_report(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    expected = set(report["resolved_test_ids"])
    cases = report["cases"]
    if (
        not expected
        or len(cases) != len(expected)
        or {case["test_id"] for case in cases} != expected
    ):
        raise ValueError("SSOT linked execution did not account for all selected tests")
    if any(case["outcome"] != "passed" for case in cases):
        raise ValueError("SSOT linked cases must pass")


def validate_selection(members, distributions):
    candidates = {row["name"]: row for row in members}
    selected = set()
    if not isinstance(distributions, list) or not distributions:
        raise ValueError("Empty publication scope")
    for target in distributions:
        name = target["name"]
        member = candidates.get(name)
        if not member or not member["pypi"] or name in selected:
            raise ValueError(f"Invalid publication target: {name}")
        if target["version"] != member["version"] or target["files"] != member["files"]:
            raise ValueError(f"Publication version or hashes differ for {name}")
        selected.add(name)
    return selected


def promotion_scope(release_id, registries):
    registry = json.loads(Path(".ssot/registry.json").read_text(encoding="utf-8"))
    (release,) = [row for row in registry["releases"] if row["id"] == release_id]
    if release["status"] != "promoted":
        raise ValueError(f"{release_id}: expected promoted SSOT release")
    snapshots = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in Path(".ssot/releases").glob("*/release.snapshot.json")
    ]
    (snapshot,) = [s for s in snapshots if s["release"]["id"] == release_id]
    boundaries = set(release["boundary_ids"])
    if (
        snapshot["release"] != release
        or not boundaries
        or boundaries != {b["id"] for b in snapshot["boundaries"] if b["frozen"]}
    ):
        raise ValueError("Expected a matching frozen promotion snapshot")
    approvals = []
    for evidence in snapshot["evidence"]:
        if (
            evidence["id"] not in release["evidence_ids"]
            or evidence["status"] != "passed"
        ):
            continue
        relative = evidence["path"]
        path = Path(relative).resolve()
        if (
            not path.is_relative_to(Path.cwd())
            or digest(path) != snapshot["file_hashes"][relative]
        ):
            raise ValueError(f"Promotion evidence hash differs: {relative}")
        if path.suffix != ".json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "publication" in data:
            approvals.append(data["publication"])
    if len(approvals) != 1:
        raise ValueError(
            "Expected exactly one explicit publication scope in promoted evidence"
        )
    (approval,) = approvals
    if (
        approval["release_id"] != release_id
        or set(approval["boundary_ids"]) != boundaries
        or approval["registry"] not in registries
    ):
        raise ValueError("Publication scope differs from release, boundary or registry")
    return approval, boundaries


def verify_boundaries(bundle, boundaries):
    for index, boundary in enumerate(sorted(boundaries)):
        report = bundle / f"boundary-tests-{index}.json"
        run(
            "uv",
            "run",
            "--locked",
            "--all-packages",
            "ssot",
            "boundary",
            "run-tests",
            ".",
            "--id",
            boundary,
            "--evidence-output",
            str(report),
        )
        verify_ssot_report(report)


def verify_release(bundle, release_id):
    members = load_bundle(bundle, run("git", "rev-parse", "HEAD", capture=True).strip())
    approval, boundaries = promotion_scope(release_id, {"pypi.org", "test.pypi.org"})
    validate_selection(members, approval["distributions"])
    verify_boundaries(bundle, boundaries)
    write_json(
        bundle / "publication.json",
        {**approval, "source": run("git", "rev-parse", "HEAD", capture=True).strip()},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    coverage = commands.add_parser("coverage")
    coverage.add_argument("bundle", type=Path)
    coverage.add_argument("reports", type=Path)
    coverage.add_argument("source")
    commands.add_parser("workspace")
    commands.add_parser("readmes")
    index = commands.add_parser("index")
    index.add_argument("--refresh", action="store_true")
    for name in ("build", "isolated", "publish"):
        command = commands.add_parser(name)
        command.add_argument("bundle", type=Path)
        if name != "build":
            command.add_argument("--python", required=True)
    commands.choices["isolated"].add_argument(
        "--license-plugin", default="license-gate"
    )
    commands.choices["publish"].add_argument("--project")
    commands.choices["publish"].add_argument(
        "--phase", choices=["complete", "upload", "verify"], default="complete"
    )
    commands.choices["publish"].add_argument("--source", required=True)
    commands.choices["publish"].add_argument(
        "--registry", choices=["pypi.org", "test.pypi.org"], default="pypi.org"
    )
    ssot = commands.add_parser("ssot-report")
    ssot.add_argument("report", type=Path)
    release = commands.add_parser("release-check")
    release.add_argument("bundle", type=Path)
    release.add_argument("release_id")
    args = parser.parse_args()
    if args.command == "coverage":
        verify_coverage(args.bundle, args.reports, args.source)
    elif args.command == "index":
        index_check(discover(), args.refresh)
    elif args.command == "readmes":
        check_readmes()
    elif args.command == "workspace":
        paths = list(
            dict.fromkeys(
                ["tests", *(str(Path(row["path"]) / "tests") for row in discover())]
            )
        )
        run(sys.executable, "-m", "pytest", "--import-mode=importlib", *paths)
    elif args.command == "build":
        build(args.bundle.resolve())
    elif args.command == "isolated":
        isolated(args.bundle.resolve(), args.python, args.license_plugin)
    elif args.command == "ssot-report":
        verify_ssot_report(args.report)
    elif args.command == "release-check":
        verify_release(args.bundle.resolve(), args.release_id)
    else:
        deliver(
            args.bundle.resolve(),
            args.source,
            args.registry,
            args.python,
            args.project,
            phase=args.phase,
        )


if __name__ == "__main__":
    main()
