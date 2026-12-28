import hashlib
import importlib.util
import json
import os
import subprocess
import unittest

from uv_consumer_fixture import configure_guide, qualify_publication
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "actions/_lib/uv_distributions.py"
SPEC = importlib.util.spec_from_file_location("uv_distributions", SCRIPT)
workspace = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(workspace)


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def package(name, dependency=None):
    module = name.replace("-", "_")
    layer = "010-core" if name.endswith("-core") else "070-facade"
    directory = Path("pkgs") / layer / name
    dependency_name = dependency.replace("-", "_") if dependency else ""
    requirements = json.dumps([f"{dependency}==0.1.0"] if dependency else [])
    manifest = f"""
[project]
name = "{name}"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
description = "Qualification consumer for the shared uv workflow"
license = "MIT"
readme = "README.md"
dependencies = {requirements}

[build-system]
requires = ["hatchling>=1.27"]
build-backend = "hatchling.build"
"""
    if dependency:
        manifest += f"\n[tool.uv.sources]\n{dependency} = {{ workspace = true }}\n"
    body = f"from {dependency_name} import value\n" if dependency else "value = 42\n"
    write(directory / "pyproject.toml", manifest)
    write(directory / "src" / module / "__init__.py", body)
    write(
        directory / "tests/test_public_api.py",
        f"from {module} import value\n\ndef test_public_api():\n    assert value == 42\n",
    )


class WorkspaceQualification(unittest.TestCase):
    def test_v2_membership_uses_resolved_catalog_and_rejects_drift(self):
        member = {"name": "sample-pkg", "path": "pkgs/010-core/sample"}
        authored = {"schema_version": "2.0.0", "layers": [{"id": "010-core"}],
                    "packages": [{"id": "sample-pkg", "path": member["path"]}]}
        resolved = {**authored, "packages": [{**member, "name": "sample_pkg", "ecosystem": "pypi"}]}
        with patch.object(workspace, "document", return_value=authored), patch.object(
            workspace, "run", return_value=json.dumps(resolved)
        ) as run:
            workspace.index_check([member])
            self.assertEqual([call.args[3] for call in run.call_args_list], ["resolve", "validate", "check"])
            with self.assertRaisesRegex(ValueError, "membership drift"):
                workspace.index_check([{**member, "path": "other"}])
            with self.assertRaisesRegex(ValueError, "explicitly"):
                workspace.index_check([member], refresh=True)

    def test_one_then_two_members_and_installed_artifacts(self):
        previous = Path.cwd()
        with TemporaryDirectory() as checkout, TemporaryDirectory() as tasks:
            os.chdir(checkout)
            try:
                self.qualify(Path(tasks))
            finally:
                os.chdir(previous)

    def qualify(self, tasks):
        root = """
[project]
name = "fixture-workspace"
description = "Two-member governance qualification"
license = "MIT"
readme = "README.md"
version = "0.0.0"
requires-python = ">=3.12,<3.13"

[tool.uv]
package = false

[tool.uv.workspace]
members = ["pkgs/*/*"]

[tool.pytest.ini_options]
addopts = ["--pylicense-package=qualification-facade"]

[dependency-groups]
test = ["pytest==9.2.0", "license-gate==0.1.4"]
governance = ["index.toml==0.3.5", "readme-standards==0.2.0", "ssot-registry==0.3.0"]
dev = [{include-group = "test"}, {include-group = "governance"}]
"""
        write(Path("pyproject.toml"), root)
        write(
            Path("index.toml"),
            """
schema_version = "1.1.0"
packages = []
[[layers]]
id = "010-core"
order = 10
[[layers]]
id = "070-facade"
order = 70
""",
        )
        write(
            Path("tests/test_workspace.py"), "def test_workspace():\n    assert True\n"
        )
        package("qualification-facade")
        write(Path(".gitignore"), "__pycache__/\n.pytest_cache/\n.venv/\n")
        workspace.run("git", "init", "--quiet")
        workspace.run(
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            "Fixture",
        )

        def invoke(*args, check=True, diagnostic=None):
            groups = (
                ["--only-group", "governance"]
                if args[0] == "readmes"
                else ["--all-packages"]
            )
            result = subprocess.run(
                [
                    "uv",
                    "run",
                    "--locked",
                    *groups,
                    "python",
                    str(SCRIPT),
                    *args,
                ],
                check=check,
                text=True,
                capture_output=diagnostic is not None,
            )
            if diagnostic is not None:
                self.assertIn(diagnostic, result.stderr)
            return result.returncode

        configure_guide(Path("."), "fixture-workspace", "tests/test_workspace.py")
        configure_guide(
            Path("pkgs/070-facade/qualification-facade"),
            "qualification-facade",
            "tests/test_public_api.py",
        )
        workspace.run("uv", "lock")
        self.assertNotEqual(
            invoke("readmes", check=False, diagnostic='policy = "workspace-guide-v1"'),
            0,
        )
        write(Path("pyproject.toml"), root)
        configure_guide(Path("."), "Fixture Workspace")
        invoke("readmes")
        invoke("index", "--refresh")
        invoke("workspace")

        package("qualification-core")
        package("qualification-facade", "qualification-core")
        configure_guide(
            Path("pkgs/010-core/qualification-core"),
            "qualification-core",
            "tests/test_public_api.py",
        )
        workspace.run("uv", "lock")
        self.assertNotEqual(
            invoke(
                "readmes",
                check=False,
                diagnostic='pkgs/070-facade/qualification-facade/pyproject.toml: expected [tool.readme_standards].policy = "package-guide-v1"; found None',
            ),
            0,
        )
        configure_guide(
            Path("pkgs/070-facade/qualification-facade"),
            "qualification-facade",
            "tests/test_public_api.py",
        )
        member_manifest = Path("pkgs/070-facade/qualification-facade/pyproject.toml")
        original_manifest = member_manifest.read_text(encoding="utf-8")
        write(
            member_manifest,
            original_manifest.replace("package-guide-v1", "workspace-guide-v1"),
        )
        self.assertNotEqual(
            invoke(
                "readmes",
                check=False,
                diagnostic="policy = \"package-guide-v1\"; found 'workspace-guide-v1'",
            ),
            0,
        )
        write(member_manifest, original_manifest)
        self.assertNotEqual(
            invoke("readmes", check=False, diagnostic="generated.stale"), 0
        )
        workspace.run(
            "uv",
            "run",
            "--locked",
            "--only-group",
            "governance",
            "readme-standards",
            "render",
            "--root",
            ".",
            "--write",
        )
        self.assertNotEqual(invoke("index", check=False), 0)
        invoke("index", "--refresh")
        invoke("workspace")

        workspace.run(
            "git",
            "add",
            "pkgs",
            "tests/test_workspace.py",
            "pyproject.toml",
            "uv.lock",
            "index.toml",
            "README.md",
            "LICENSE",
            "brands.toml",
            "example.py",
            "expected.txt",
        )
        workspace.run(
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--quiet",
            "-m",
            "Two-package consumer",
        )
        invoke("readmes")
        bundle = tasks / "bundle"
        invoke("build", str(bundle))
        members = json.loads((bundle / "plan.json").read_text(encoding="utf-8"))[
            "members"
        ]
        self.assertEqual(
            [member["name"] for member in members],
            ["qualification-core", "qualification-facade"],
        )
        self.assertEqual(members[1]["dependencies"], ["qualification-core"])
        invoke("isolated", str(bundle), "--python", "3.12")
        report_path = bundle / "artifact-tests.json"
        report = json.loads(report_path.read_text())
        workspace.verify_coverage(bundle, bundle, report["source"])
        del report["passed"]["qualification-facade"]
        workspace.write_json(report_path, report)
        with self.assertRaisesRegex(ValueError, "qualification-facade"):
            workspace.verify_coverage(bundle, bundle, report["source"])

        # Verify that a source guide which diverges from the built wheel fails.
        guide = Path(members[0]["path"]) / "README.md"
        original = guide.read_bytes()
        guide.write_bytes(original + b"\\nConsumer metadata drift.\\n")
        result = subprocess.run(
            [
                "uv",
                "run",
                "--locked",
                "readme-standards",
                "check",
                "--root",
                members[0]["path"],
                "--wheel",
                str(next((bundle / members[0]["name"]).glob("*.whl"))),
            ]
        )
        self.assertNotEqual(result.returncode, 0)
        guide.write_bytes(original)

        qualify_publication(workspace, invoke, bundle, members, tasks)

        # Even when editable tests pass, shipping a damaged wheel must fail the install gate.
        wheel = next((bundle / "qualification-core").glob("*.whl"))
        wheel.write_bytes(wheel.read_bytes() + b"tampered")
        self.assertNotEqual(
            invoke("isolated", str(bundle), "--python", "3.12", check=False), 0
        )

    def test_reject_invalid_publication_scope(self):
        member = {
            "name": "core",
            "version": "1",
            "files": {"core.whl": "hash"},
            "pypi": True,
        }
        for invalid in (
            [],
            [member, member],
            [{**member, "name": "extra"}],
            [{**member, "version": "2"}],
            [{**member, "files": {}}],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                workspace.validate_selection([member], invalid)

    def test_readme_gate_rejects_an_unqualified_tool_version(self):
        with patch.object(workspace, "version", return_value="0.1.8"):
            with self.assertRaisesRegex(
                ValueError, "readme-standards==0.2.0; found 0.1.8"
            ):
                with patch.object(workspace, "document", return_value={}):
                    workspace.check_readmes()

    def test_palette_support_requires_a_matching_governance_pin(self):
        pinned = {"dependency-groups": {"governance": ["readme-standards==0.3.0"]}}
        with patch.object(workspace, "version", return_value="0.3.0"):
            workspace.check_readme_version(pinned)
            for deps in ([], ["readme-standards>=0.3.0"], ["readme-standards==0.2.0"]):
                with self.subTest(deps=deps), self.assertRaisesRegex(ValueError, "found 0.3.0"):
                    workspace.check_readme_version({"dependency-groups": {"governance": deps}})
        with patch.object(workspace, "version", return_value="0.2.0"):
            workspace.check_readme_version({})
            with self.assertRaisesRegex(ValueError, "readme-standards==0.3.0; found 0.2.0"):
                workspace.check_readme_version(pinned)
        with patch.object(workspace, "version", return_value="0.3.1"):
            with self.assertRaisesRegex(ValueError, "found 0.3.1"):
                workspace.check_readme_version(pinned)

    def test_publisher_reuses_verified_files_and_stops_on_conflict(self):
        members = [
            {
                "name": "core",
                "pypi": True,
                "version": "0.1",
                "dependencies": [],
                "files": {"core.whl": hashlib.sha256(b"core").hexdigest()},
            },
            {
                "name": "facade",
                "pypi": True,
                "version": "0.1",
                "dependencies": ["core"],
                "files": {"facade.whl": hashlib.sha256(b"facade").hexdigest()},
            },
        ]
        remote = {"core": {}, "facade": {}}
        uploads = []
        registry_reads = []

        def index(_registry, member):
            registry_reads.append(member["name"])
            return remote[member["name"]]

        def command(*args, **_kwargs):
            if args[:2] == ("uv", "publish"):
                file = Path(args[-1])
                name = file.parent.name
                uploads.append(name)
                remote[name][file.name] = members[["core", "facade"].index(name)][
                    "files"
                ][file.name]
            if (
                args[:3] == ("uv", "pip", "install")
                and args[-1] == "core==0.1"
                and uploads == ["core"]
            ):
                raise RuntimeError("interrupted after core upload")

        with (
            TemporaryDirectory() as directory,
            patch.object(workspace, "load_bundle", return_value=members),
            patch.object(workspace, "registry_files", side_effect=index),
            patch.object(workspace, "run", side_effect=command),
        ):
            bundle = Path(directory)
            workspace.write_json(
                bundle / "publication.json",
                {
                    "source": "fixture",
                    "registry": "test.pypi.org",
                    "distributions": members,
                },
            )
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                workspace.deliver(bundle, "fixture", "test.pypi.org", "3.12")
            self.assertEqual(uploads, ["core"])
            self.assertNotIn("facade", registry_reads)

            uploads.clear()
            workspace.deliver(bundle, "fixture", "test.pypi.org", "3.12")
            self.assertEqual(uploads, ["facade"])
            receipts = json.loads(
                (bundle / "delivery.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                [row["name"] for row in receipts["members"]], ["core", "facade"]
            )

            remote["core"]["core.whl"] = "wrong hash"
            with self.assertRaisesRegex(ValueError, "different bytes"):
                workspace.deliver(bundle, "fixture", "test.pypi.org", "3.12")


if __name__ == "__main__":
    unittest.main()
