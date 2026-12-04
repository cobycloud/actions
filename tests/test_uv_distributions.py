import hashlib
import importlib.util
import json
import os
import subprocess
import unittest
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
version = "0.0.0"
requires-python = ">=3.12,<3.13"

[tool.uv]
package = false

[tool.uv.workspace]
members = ["pkgs/*/*"]

[dependency-groups]
test = ["pytest==9.2.0"]
dev = [{include-group = "test"}, "index.toml==0.3.2"]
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

        def invoke(*args, check=True):
            result = subprocess.run(
                [
                    "uv",
                    "run",
                    "--locked",
                    "--all-packages",
                    "python",
                    str(SCRIPT),
                    *args,
                ],
                check=check,
            )
            return result.returncode

        workspace.run("uv", "lock")
        invoke("index", "--refresh")
        invoke("workspace")

        package("qualification-core")
        package("qualification-facade", "qualification-core")
        workspace.run("uv", "lock")
        self.assertNotEqual(invoke("index", check=False), 0)
        invoke("index", "--refresh")
        invoke("workspace")

        # The consumer separately qualifies the README gate against real wheel metadata.
        # This generated fixture exercises the workspace, build, and installed artifact paths.
        executable = workspace.interpreter(Path(".venv").resolve())
        command = """
import importlib.util
from pathlib import Path
import sys
from unittest.mock import patch
spec = importlib.util.spec_from_file_location("pipeline", sys.argv[1])
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)
run = pipeline.run
def without_readme(*args, **kwargs):
    if args[0] != "readme-standards":
        return run(*args, **kwargs)
with patch.object(pipeline, "run", side_effect=without_readme):
    pipeline.build(Path(sys.argv[2]))
"""
        bundle = tasks / "bundle"
        workspace.run(str(executable), "-c", command, str(SCRIPT), str(bundle))
        members = json.loads((bundle / "plan.json").read_text(encoding="utf-8"))[
            "members"
        ]
        self.assertEqual(
            [member["name"] for member in members],
            ["qualification-core", "qualification-facade"],
        )
        self.assertEqual(members[1]["dependencies"], ["qualification-core"])
        invoke("isolated", str(bundle), "--python", "3.12")

        # Even when editable tests pass, shipping a damaged wheel must fail the install gate.
        wheel = next((bundle / "qualification-core").glob("*.whl"))
        wheel.write_bytes(wheel.read_bytes() + b"tampered")
        self.assertNotEqual(
            invoke("isolated", str(bundle), "--python", "3.12", check=False), 0
        )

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
