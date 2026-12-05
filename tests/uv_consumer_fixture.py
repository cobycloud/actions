"""Two-member consumer qualification using the published governance tools."""

import sys
import json
from pathlib import Path


def configure_guide(path, name, test=None):
    manifest = path / "pyproject.toml"
    repo = "https://github.com/cobycloud/actions"
    (path / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (path / "brands.toml").write_text(
        f'[brands.fixture]\nname="Fixture"\nhomepage="{repo}"\nlogo_url="{repo}/logo.png"\nlogo_alt="Fixture"\n'
    )
    config = f"""
[tool.readme_standards]
brand = "fixture"
brand_catalog = "brands.toml"
repository = "{repo}"
ref = "master"
package_path = "{path.as_posix()}"
license_file = "LICENSE"
"""
    if test is None:
        config += f'policy = "workspace-guide-v1"\ntitle = "{name}"\n'
    else:
        (path / "example.py").write_text('print("qualification")\n')
        (path / "expected.txt").write_text("qualification\n")
        config += f"""policy = "package-guide-v1"
layer = "qualification"
lifecycle = "experimental"
[tool.readme_standards.distributions.pypi]
name = "{name}"
published = false
"""
        for example in ("quick_start", "usage"):
            config += f'\n[tool.readme_standards.examples.{example}]\nsource="example.py"\nexpected_stdout="expected.txt"\ntest="{test}"\n'
    for status in ("readme", "tests", "certification", "governance", "evidence"):
        label = "not certified" if status == "certification" else "fixture"
        config += f'\n[tool.readme_standards.statuses.{status}]\nlabel="{label}"\nurl="{repo}"\n'
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write(config)
    (path / "README.md").touch()
    # Render with the same published tool the subsequent CLI checks use.
    from readme_standards.config import load_package
    from readme_standards.render import repair

    package = load_package(path)
    content = repair("", package)
    for section in package.policy.sections:
        content = content.replace(
            f"<!-- AUTHOR REQUIRED: {section.title}; supply package-specific guidance. -->",
            f"The {name} consumer exercises {section.title.lower()} during distribution qualification.",
        )
    package.readme.write_text(content, encoding="utf-8")


def qualify_publication(workspace, invoke, bundle, members, tasks):
    run = workspace.run

    def ssot(*args):
        import subprocess

        try:
            return json.loads(
                run(
                    "uv",
                    "run",
                    "--locked",
                    "--all-packages",
                    "ssot",
                    *args,
                    capture=True,
                )
            )
        except subprocess.CalledProcessError as error:
            raise AssertionError(error.stdout or error.stderr) from error

    ssot("init", ".", "--repo-id", "repo:qualification", "--version", "0.1.0")
    spec = ssot(
        "spec",
        "create",
        ".",
        "--title",
        "Consumer governance",
        "--slug",
        "consumer-governance",
        "--body",
        "Exercise both native suites.",
    )["document"]["id"]
    feature = "feat:consumer"
    ssot(
        "feature",
        "create",
        ".",
        "--id",
        feature,
        "--title",
        "Consumer",
        "--claim-tier",
        "T1",
        "--target-lifecycle-stage",
        "active",
        "--horizon",
        "current",
        "--lifecycle-stage",
        "active",
        "--implementation-status",
        "implemented",
        "--spec-ids",
        spec,
    )
    registry = Path(".ssot/registry.json")
    state = json.loads(registry.read_text())
    for test, member in zip(state["tests"], members, strict=True):
        path = member["path"] + "/tests/test_public_api.py"
        execution = {
            **test["execution"],
            "argv": ["uv", "run", "--locked", "--all-packages", "pytest", "-q", path],
        }
        ssot(
            "test",
            "update",
            ".",
            "--id",
            test["id"],
            "--test-path",
            path,
            "--execution-json",
            json.dumps(execution),
        )
    ssot(
        "release",
        "add-claim",
        ".",
        "--id",
        "rel:0.1.0",
        "--claim-ids",
        *[c["id"] for c in state["claims"]],
    )
    ssot(
        "release",
        "add-evidence",
        ".",
        "--id",
        "rel:0.1.0",
        "--evidence-ids",
        *[e["id"] for e in state["evidence"]],
    )
    ssot(
        "boundary", "add-feature", ".", "--id", "bnd:default", "--feature-ids", feature
    )
    ssot("boundary", "freeze", ".", "--boundary-id", "bnd:default")
    report = Path(".ssot/evidence/qualification.json")
    ssot("validate", ".")
    ssot("spec", "run-tests", ".", "--id", spec, "--evidence-output", str(report))
    workspace.verify_ssot_report(report)
    proof = json.loads(report.read_text())
    release = "rel:0.1.0"
    target = {key: members[0][key] for key in ("name", "version", "files")}
    proof["publication"] = {
        "release_id": release,
        "boundary_ids": ["bnd:default"],
        "registry": "test.pypi.org",
        "distributions": [target],
    }
    report.write_bytes(
        json.dumps(
            proof, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    )
    for test in state["tests"]:
        ssot("test", "update", ".", "--id", test["id"], "--status", "passing")
    for row in state["evidence"]:
        ssot(
            "evidence",
            "update",
            ".",
            "--id",
            row["id"],
            "--status",
            "passed",
            "--evidence-path",
            report.as_posix(),
        )

    ssot("registry", "sync-statuses", ".")
    ssot("release", "certify", ".", "--release-id", release)
    ssot("release", "promote", ".", "--release-id", release)
    run("git", "add", ".ssot")
    run(
        "git",
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "Promote qualified core artifacts",
    )
    bundle = tasks / "promoted-bundle"
    invoke("build", str(bundle))
    assert json.loads((bundle / "plan.json").read_text())["members"] == members
    invoke("release-check", str(bundle), release)
    source = json.loads((bundle / "plan.json").read_text())["source"]

    run(
        sys.executable,
        str(Path(workspace.__file__).with_name("uv_rehearsal.py")),
        "deliver",
        str(bundle),
        source,
    )
