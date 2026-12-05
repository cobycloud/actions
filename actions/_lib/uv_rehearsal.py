"""Credential-free rehearsal against a private, ephemeral registry."""

import hashlib
import json
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.request import urlopen


import sys
import uv_distributions as workspace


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
        if filename not in self.server.expected:
            self.send_error(403)
            return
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
        elif self.path.rstrip("/") == f"/simple/{self.server.name}":
            mime = "text/html"
            data = "".join(
                f'<a href="/files/{name}">{name}</a>\n' for name in files
            ).encode()
        elif self.path.startswith(f"/pypi/{self.server.name}/") and files:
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
        elif (
            self.path.startswith("/simple/")
            and self.path.strip("/").split("/")[-1] not in self.server.members
        ):
            self.send_response(302)
            self.send_header("Location", "https://pypi.org" + self.path)
            self.end_headers()
            return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


def promote(bundle):
    """Create a test-only release in the runner checkout using its frozen boundary."""
    intent = json.loads(Path(".ssot/rehearsal.json").read_text())
    state = json.loads(Path(".ssot/registry.json").read_text())
    (previous,) = [r for r in state["releases"] if r["id"] == intent["base_release"]]
    (boundary,) = previous["boundary_ids"]
    release = "rel:rehearsal"
    evidence = "evd:rehearsal"
    report = Path(".ssot/evidence/rehearsal.json")
    members = workspace.load_bundle(
        bundle, workspace.run("git", "rev-parse", "HEAD", capture=True).strip()
    )
    (member,) = [
        m
        for m in members
        if m["name"] == intent["name"] and m["version"] == intent["version"]
    ]

    def ssot(*args):
        workspace.run("uv", "run", "--locked", "--all-packages", "ssot", *args)

    ssot(
        "boundary", "run-tests", ".", "--id", boundary, "--evidence-output", str(report)
    )
    workspace.verify_ssot_report(report)
    proof = json.loads(report.read_text())
    proof["publication"] = {
        "release_id": release,
        "boundary_ids": [boundary],
        "registry": "test.pypi.org",
        "distributions": [{k: member[k] for k in ("name", "version", "files")}],
    }
    report.write_bytes(
        json.dumps(
            proof, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
    )
    ssot(
        "evidence",
        "create",
        ".",
        "--id",
        evidence,
        "--title",
        "Loopback rehearsal",
        "--kind",
        "pytest",
        "--tier",
        "T1",
        "--status",
        "passed",
        "--evidence-path",
        report.as_posix(),
        "--claim-ids",
        *previous["claim_ids"],
        "--test-ids",
        *proof["resolved_test_ids"],
    )
    ssot(
        "release",
        "create",
        ".",
        "--id",
        release,
        "--version",
        member["version"],
        "--boundary-id",
        boundary,
        "--claim-ids",
        *previous["claim_ids"],
        "--evidence-ids",
        evidence,
    )
    ssot("release", "certify", ".", "--release-id", release)
    ssot("release", "promote", ".", "--release-id", release)
    workspace.verify_release(bundle, release)
    (bundle / "rehearsal-proof.json").write_bytes(report.read_bytes())
    (snapshot,) = [
        path
        for path in Path(".ssot/releases").glob("*/release.snapshot.json")
        if json.loads(path.read_text(encoding="utf-8"))["release"]["id"] == release
    ]
    (bundle / "promotion.snapshot.json").write_bytes(snapshot.read_bytes())


def rehearse(bundle, source, project=None):
    run = workspace.run
    approval = json.loads((bundle / "publication.json").read_text())
    (target,) = approval["distributions"]
    with ThreadingHTTPServer(("127.0.0.1", 0), Registry) as server:
        server.files = {}
        server.expected = target["files"]
        server.name = target["name"]
        server.members = {row["name"] for row in workspace.load_bundle(bundle, source)}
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
                path = bundle / "publication.json"
                original = path.read_bytes()
                try:
                    path.unlink()
                    try:
                        workspace.deliver(bundle, source, "test.pypi.org", "3.12")
                    except FileNotFoundError:
                        pass
                    else:
                        raise AssertionError("Missing approval accepted")
                    altered = json.loads(original)
                    altered["distributions"][0]["files"] = {}
                    workspace.write_json(path, altered)
                    try:
                        workspace.deliver(bundle, source, "test.pypi.org", "3.12")
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Changed approval accepted")
                    assert not server.files
                    print("Missing and altered approvals blocked before upload")
                finally:
                    path.write_bytes(original)
                for unapproved in server.members - {target["name"]}:
                    try:
                        workspace.deliver(
                            bundle, source, "test.pypi.org", "3.12", unapproved
                        )
                    except ValueError as error:
                        if "outside approved" not in str(error):
                            raise
                    else:
                        raise AssertionError(f"Accepted unapproved {unapproved}")
                assert not server.files
                workspace.deliver(bundle, source, "test.pypi.org", "3.12", project)
        finally:
            server.shutdown()
            thread.join()
        assert set(server.files) == set(target["files"])
        receipt = json.loads((bundle / "delivery.json").read_text())
        assert [row["name"] for row in receipt["members"]] == [target["name"]]
        print(
            "Registry received only",
            sorted(server.files),
        )


if __name__ == "__main__":
    if sys.argv[1] == "promote":
        promote(Path(sys.argv[2]))
    else:
        rehearse(
            Path(sys.argv[2]), sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None
        )
