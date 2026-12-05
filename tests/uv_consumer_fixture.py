"""Two-member consumer qualification using the published governance tools."""

import hashlib
import json
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.request import urlopen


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


class Registry(BaseHTTPRequestHandler):
    """Loopback-only upload, JSON readback and simple-index endpoints for real uv clients."""

    def do_POST(self):
        content = self.rfile.read(int(self.headers["Content-Length"]))
        mime = BytesParser(policy=default).parsebytes(
            b"Content-Type: "
            + self.headers["Content-Type"].encode()
            + b"\r\n\r\n"
            + content
        )
        (file,) = [part for part in mime.iter_parts() if part.get_filename()]
        filename = file.get_filename()
        assert filename.startswith("qualification_core-")
        self.server.files[filename] = file.get_payload(decode=True)
        self.send_response(200)
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        files = self.server.files
        if self.path.startswith("/files/") and self.path[7:] in files:
            data = files[self.path[7:]]
            mime = "application/octet-stream"
        elif self.path.rstrip("/") == "/simple/qualification-core":
            mime = "text/html"
            data = "".join(
                f'<a href="/files/{name}">{name}</a>\n' for name in files
            ).encode()
        elif self.path.startswith("/pypi/qualification-core/") and files:
            mime = "application/json"
            data = json.dumps(
                {
                    "urls": [
                        {
                            "filename": name,
                            "digests": {"sha256": hashlib.sha256(raw).hexdigest()},
                            "yanked": False,
                        }
                        for name, raw in files.items()
                    ]
                }
            ).encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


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

    with ThreadingHTTPServer(("127.0.0.1", 0), Registry) as server:
        server.files = {}
        endpoint = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        # Only substitute transport endpoints and loopback credentials. Exercise real
        # uv publish, HTTP receipt hashes, and the clean registry-only wheel install.
        def local_run(*args, **kwargs):
            args = [
                arg.replace("https://test.pypi.org/", endpoint + "/") for arg in args
            ]
            if args[:2] == ["uv", "publish"]:
                args[args.index("--trusted-publishing") + 1] = "never"
                args.extend(["--username", "fixture", "--password", "fixture"])
            return run(*args, **kwargs)

        def local_open(url, **kwargs):
            return urlopen(
                url.replace("https://test.pypi.org/", endpoint + "/"), **kwargs
            )

        try:
            with (
                patch.object(workspace, "run", side_effect=local_run),
                patch.object(workspace, "urlopen", side_effect=local_open),
            ):
                workspace.deliver(bundle, source, "test.pypi.org", "3.12")
        finally:
            server.shutdown()
            thread.join()
        assert set(server.files) == set(target["files"])
        receipt = json.loads((bundle / "delivery.json").read_text())
        assert [row["name"] for row in receipt["members"]] == [target["name"]]
        print(
            "Qualified two workspace members; registry received only",
            sorted(server.files),
        )
