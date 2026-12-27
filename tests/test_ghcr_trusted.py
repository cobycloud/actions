"""Execute the trusted publisher with synthetic OCI records and no registry writes."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from tools import relay_ghcr as relay


WORKFLOW = (Path(__file__).resolve().parents[1] / ".github/workflows/reusable-ghcr-publish.yml").read_text()
NATIVE = WORKFLOW.split("\n  trusted:\n", 1)[1].split("\n  reject:", 1)[0]
SHA = "a" * 40
PIN = "b" * 40
IMAGE = relay.PREFIX + "api"
DOCKERFILE = "pkgs/relay-api/Dockerfile"
TAG = "v0.1.0-rc.71"


def provenance(sha=SHA):
    return {"buildType": "https://mobyproject.org/buildkit@v1",
            "invocation": {"parameters": {"args": {
                "label:org.opencontainers.image.source": relay.SOURCE,
                "label:org.opencontainers.image.revision": sha}}},
            "materials": [{"uri": "fixture"}]}


def fixture(layout, sha=SHA, sbom=True, subject=None):
    directory = layout / "blobs" / "sha256"
    directory.mkdir(parents=True)

    def blob(value):
        data = json.dumps(value).encode()
        key = hashlib.sha256(data).hexdigest()
        (directory / key).write_bytes(data)
        return "sha256:" + key

    config = blob({"config": {"Labels": {"org.opencontainers.image.source": relay.SOURCE,
                                         "org.opencontainers.image.revision": SHA}}})
    image = blob({"config": {"digest": config}})
    predicates = {relay.SLSA: provenance(sha)}
    if sbom:
        predicates[relay.SPDX] = {"spdxVersion": "SPDX-2.3"}
    layers = [{"mediaType": "application/vnd.in-toto+json",
               "digest": blob({"predicateType": kind, "predicate": predicate,
                               "subject": [{"digest": {"sha256": subject or image[7:]}}]})}
              for kind, predicate in predicates.items()]
    return blob({"manifests": [
        {"digest": image, "platform": {"os": "linux", "architecture": "amd64"}},
        {"digest": blob({"layers": layers}), "platform": {"os": "unknown", "architecture": "unknown"},
         "annotations": {"vnd.docker.reference.type": "attestation-manifest",
                         "vnd.docker.reference.digest": image}},
    ]})


class TrustedRelease(unittest.TestCase):
    def test_scheduling_is_restricted_before_allocation(self):
        guard = NATIVE.split("    runs-on:", 1)[0]
        for term in ("github.repository_id == '1446920242'", "github.repository == 'groupsum/envelope-relay'",
                     "github.event_name == 'push'", "github.event.repository.private",
                     "github.event.created", "!github.event.deleted", "!github.event.forced",
                     "startsWith(github.ref, 'refs/tags/v')", "github.workflow_ref == format(",
                     "inputs.runner != ''", "startsWith(inputs.trusted-digest, 'sha256:')", "inputs.visibility == 'private'",
                     "inputs.platforms == 'linux/amd64'", "!inputs.setup-qemu", "inputs.docker-api-version == ''"):
            self.assertIn(term, guard)
        legacy = WORKFLOW.split("\n  publish:\n")[1].split("    runs-on:", 1)[0]
        self.assertIn("github.repository_owner_id != '154551293'", legacy)
        labels = json.loads(legacy.split("fromJSON('")[1].split("')")[0])
        self.assertNotIn("shortlived", WORKFLOW)
        self.assertTrue(all(label.startswith("ubuntu-") for label in labels))
        self.assertIn("jobs.publish.outputs.digest || jobs.trusted.outputs.digest", WORKFLOW)
        self.assertEqual(WORKFLOW.count("runs-on: ${{ inputs.runner }}"), 2)
        self.assertIn("actions: read", NATIVE)
        self.assertIn("id-token: write", NATIVE)
        self.assertNotIn("attestations: write", NATIVE)
        self.assertNotIn("groupsum-trusted", WORKFLOW)
        self.assertIn("github.event.repository.private", legacy)
        self.assertIn("github.event_name == 'workflow_dispatch'", legacy)
        self.assertIn("publish-production-image.yml@refs/heads/master", legacy)
        self.assertIn("inputs.image == format('ghcr.io/{0}', github.repository)", legacy)
        self.assertIn("inputs.trusted-digest == ''", legacy)
        self.assertNotIn("path: relay", NATIVE)
        self.assertNotIn("setup-buildx-action", NATIVE)
        self.assertNotIn("inputs.certificate-identity-regexp", NATIVE)

    def test_publisher_identity_script(self):
        script = textwrap.dedent(NATIVE.split("        run: |\n", 1)[1].split("      - uses:", 1)[0])
        ref = relay.PUBLISHER.removeprefix("https://github.com/")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "outputs"
            for name in ("refs/heads/master", SHA, PIN):
                job = json.dumps({"workflow_sha": PIN, "workflow_ref": ref + "@" + name, "check_run_id": 42})
                with patch.dict(os.environ, JOB_CONTEXT=job, GITHUB_OUTPUT=str(output)):
                    if name == PIN:
                        exec(script, {})
                    else:
                        with self.assertRaises(SystemExit):
                            exec(script, {})
            self.assertEqual(output.read_text(), f"sha={PIN}\ncheck=42\n")

    def test_actual_build_shell_rejects_tag_or_checkout_drift(self):
        shell = textwrap.dedent(NATIVE.rsplit("        run: |\n", 1)[1])
        bash = shutil.which("bash") if os.name != "nt" else r"C:\Program Files\Git\bin\bash.exe"
        stubs = (
            'git() { if [[ "$2" == publisher ]]; then echo "$CHECKOUT"; else echo "$SOURCE"; fi; }\n'
            'python3() { [[ "$*" == "-I publisher/tools/relay_ghcr.py sign" ]]; }\n'
        )
        regex = WORKFLOW.split("      tag-regex:", 1)[1].split("default: ", 1)[1].splitlines()[0]
        env = dict(os.environ, GITHUB_SHA=SHA, PUBLISHER_SHA=PIN, TAG_REGEX=regex,
                   GITHUB_REF_NAME=TAG, CHECKOUT=PIN, SOURCE=SHA)
        for changes in ({}, {"GITHUB_REF_NAME": "master"}, {"CHECKOUT": SHA}):
            result = subprocess.run([bash, "-c", stubs + shell], env=env | changes)
            self.assertEqual(result.returncode == 0, not changes)

    def test_exact_images_and_arguments(self):
        for component, file, arg in (
            ("api", DOCKERFILE, ""),
            ("postfix", DOCKERFILE + ".postfix", f"RELAY_API_IMAGE={IMAGE}@sha256:" + "a" * 64),
            ("uix", "pkgs/relay-uix/Dockerfile", f"RELAY_IMAGE_VERSION={TAG}"),
        ):
            image = relay.PREFIX + component
            options = relay.build_options(image, file, arg, TAG, SHA)
            self.assertIn("--push", options)
            self.assertIn("--sbom=true", options)
            self.assertIn("--provenance=mode=max,version=v0.2", options)
            self.assertEqual(options.count("--tag"), 1)
            with self.assertRaises(ValueError):
                relay.build_options(image, file, arg + "\n--secret=id=test", TAG, SHA)
        stable = relay.build_options(IMAGE, DOCKERFILE, "", "v1.2.3", SHA)
        self.assertEqual(stable.count("--tag"), 4)
        self.assertIn(IMAGE + ":latest", stable)
        for image, file, arg in [(IMAGE, "../Dockerfile", ""), ("ghcr.io/other/repo", DOCKERFILE, ""),
                                 (relay.PREFIX + "postfix", DOCKERFILE + ".postfix", f"RELAY_API_IMAGE={IMAGE}:latest")]:
            with self.assertRaises(ValueError):
                relay.build_options(image, file, arg, TAG, SHA)

    def test_oci_uses_original_predicate_and_fails_closed(self):
        for overrides in ({}, {"sha": PIN}, {"sbom": False}, {"subject": "0" * 64}):
            with tempfile.TemporaryDirectory() as tmp:
                layout = Path(tmp)
                digest = fixture(layout, **overrides)
                if overrides:
                    with self.assertRaises(ValueError):
                        relay.pulled_predicate(layout, digest, SHA)
                else:
                    self.assertEqual(relay.pulled_predicate(layout, digest, SHA), provenance())
                    (layout / "blobs" / "sha256" / digest[7:]).write_bytes(b"{}")
                    with self.assertRaisesRegex(ValueError, "OCI digest mismatch"):
                        relay.pulled_predicate(layout, digest, SHA)

    def test_visibility_and_real_denial_required(self):
        with patch.object(relay, "github", return_value={"name": "envelope-relay-api", "visibility": "public"}):
            with self.assertRaises(ValueError):
                relay.check_package(IMAGE, "fixture")
        for code, error in [(0, ""), (1, "timeout"), (1, "unauthorized")]:
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, "", error)) as run:
                if error != "unauthorized":
                    with self.assertRaises(ValueError):
                        relay.readback(IMAGE, "config", "layout")
                else:
                    relay.readback(IMAGE, "config", "layout")
                    self.assertIn("--no-creds", run.call_args_list[0].args[0])
                    self.assertIn("--preserve-digests", run.call_args_list[1].args[0])
                    self.assertIn("--src-authfile", run.call_args_list[1].args[0])

    def test_signing_pins_workflow_and_verifies_registry_subject(self):
        digest = "sha256:" + "c" * 64
        for sha, subject in [(PIN, digest[7:]), (SHA, "0" * 64), (SHA, digest[7:])]:
            statement = {"predicateType": relay.SLSA, "predicate": provenance(sha),
                         "subject": [{"digest": {"sha256": subject}}]}
            envelope = json.dumps({"payload": base64.b64encode(json.dumps(statement).encode()).decode()})
            with patch("subprocess.run") as run, patch("subprocess.check_output", return_value=envelope) as verify:
                if sha != SHA or subject != digest[7:]:
                    with self.assertRaises(ValueError):
                        relay.sign(f"{IMAGE}@{digest}", PIN, SHA, "predicate.json")
                else:
                    relay.sign(f"{IMAGE}@{digest}", PIN, SHA, "predicate.json")
                    self.assertEqual([c.args[0][1] for c in run.call_args_list], ["sign", "attest", "verify"])
                    self.assertIn(f"{relay.PUBLISHER}@{PIN}", verify.call_args.args[0])
                    self.assertIn("--certificate-oidc-issuer", verify.call_args.args[0])

    def test_private_build_has_no_oidc_and_signer_cannot_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            layout = directory / "registry"
            digest = fixture(layout)
            output = directory / "outputs"
            env = dict(IMAGE=IMAGE, GITHUB_SHA=SHA, GH_TOKEN="fixture-token",
                       ACTIONS_ID_TOKEN_REQUEST_TOKEN="",
                       GITHUB_ACTOR="actor", DOCKER_CONFIG=tmp, RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(output),
                       GITHUB_REF_NAME=TAG, BUILD_ARG="", DOCKERFILE=DOCKERFILE)

            def command(args, **kwargs):
                self.assertNotIn("fixture-token", args)
                if args[:2] == ["docker", "login"]:
                    self.assertEqual(kwargs["input"], "fixture-token")
                    return
                self.assertEqual(args[:3], ["docker", "buildx", "build"])
                self.assertEqual(kwargs["cwd"], "relay")
                self.assertEqual(kwargs["env"]["BUILDX_METADATA_PROVENANCE"], "max")
                self.assertNotIn("GH_TOKEN", kwargs["env"])
                metadata = Path(args[args.index("--metadata-file") + 1])
                self.assertNotIn("relay", metadata.relative_to(directory).parts)
                metadata.write_text(json.dumps({"containerimage.digest": digest}))

            def verify(ref, publisher, rev, predicate):
                self.assertEqual((ref, publisher, rev), (f"{IMAGE}@{digest}", PIN, SHA))
                self.assertEqual(json.loads(predicate.read_text()), provenance())
                self.assertFalse(output.exists())

            def pull(ref, auth, target):
                self.assertEqual(ref, f"{IMAGE}@{digest}")
                shutil.copytree(layout, target)

            with patch("subprocess.run", side_effect=command) as run, \
                    patch.object(relay, "github", return_value={"merge_base_commit": {"sha": SHA}}), \
                    patch.object(relay, "check_package") as package, patch.object(relay, "readback", side_effect=pull), \
                    patch.object(relay, "check_version") as version, patch.object(relay, "verify_attempt") as binding, \
                    patch.object(relay, "sign", side_effect=verify) as sign:
                with patch.dict(os.environ, env | {"ACTIONS_ID_TOKEN_REQUEST_TOKEN": "forbidden"}):
                    with self.assertRaisesRegex(ValueError, "OIDC"):
                        relay.main("build")
                with patch.dict(os.environ, env):
                    relay.main("build")
                    sign.assert_not_called()
                    binding.assert_not_called()
                    self.assertEqual(package.call_count, 2)
                    self.assertEqual(output.read_text(), f"digest={digest}\n")
                    self.assertFalse(Path(os.environ["DOCKER_CONFIG"]).exists())
                output.unlink()
                with patch.dict(os.environ, env | {"PUBLISHER_SHA": PIN, "TRUSTED_DIGEST": digest}):
                    relay.main("sign")
                    sign.assert_called_once()
                    binding.assert_called_once_with("api", SHA, PIN, TAG, "fixture-token")
                    self.assertEqual(package.call_count, 3)
                    self.assertEqual(version.call_count, 2)
                    self.assertEqual(output.read_text(), f"digest={digest}\n")
                    self.assertFalse(Path(os.environ["DOCKER_CONFIG"]).exists())
                verbs = [c.args[0][1] for c in run.call_args_list]
                self.assertEqual(verbs, ["login", "buildx", "login"])

    def test_release_tag_must_resolve_to_the_same_digest(self):
        with patch("subprocess.check_output", return_value=b"index") as inspect:
            digest = "sha256:" + hashlib.sha256(b"index").hexdigest()
            relay.check_version(IMAGE, TAG, digest, "config")
            self.assertEqual(inspect.call_args.args[0][-1], f"docker://{IMAGE}:{TAG[1:]}")
            with self.assertRaisesRegex(ValueError, "Version digest mismatch"):
                relay.check_version(IMAGE, TAG, "sha256:" + "1" * 64, "config")

    def test_canonical_workflow_requires_all_pins_and_exact_bytes(self):
        template = ("head\n" + ("ref: " + "a" * 40 + "\n") * 2).encode()
        expected = hashlib.sha256(template).hexdigest()
        actual = template.replace(b"a" * 40, PIN.encode())
        for data in (actual, actual + b"extra", actual.replace(PIN.encode(), SHA.encode(), 1)):
            response = {"content": base64.b64encode(data).decode()}
            with patch.object(relay, "github", return_value=response):
                if data == actual:
                    relay.verify_workflow("file", SHA, PIN, 2, expected, "token")
                else:
                    with self.assertRaises(ValueError):
                        relay.verify_workflow("file", SHA, PIN, 2, expected, "token")

    def test_root_binds_three_builder_calls_and_an_independent_manifest(self):
        builder = b"trusted-relay.yml@" + PIN.encode() + b"\n"
        manifest = b"release-manifest.yml@" + b"e" * 40 + b"\n"
        root = builder * 3 + manifest
        expected = hashlib.sha256(root.replace(PIN.encode(), SHA.encode())).hexdigest()
        for raw in [root, root.replace(b"e" * 40, PIN.encode()), root.replace(b"e" * 40, b"d" * 40)]:
            with patch.object(relay, "github", return_value={"content": base64.b64encode(raw)}):
                if raw == root:
                    relay.verify_workflow(relay.ROOT, SHA, PIN, 3, expected, "token")
                else:
                    with self.assertRaises(ValueError):
                        relay.verify_workflow(relay.ROOT, SHA, PIN, 3, expected, "token")

    def test_bind_signing_to_approved_builder_and_current_attempt(self):
        builder = "c" * 40
        run = dict(id=12, head_sha=SHA, run_attempt=2, event="push", head_branch=TAG, path=relay.ROOT,
                   repository={"id": 1446920242, "private": True}, referenced_workflows=[
                       {"path": f"{relay.REPOSITORY}/{relay.BUILDER}@{builder}", "sha": builder},
                       {"path": relay.PUBLISHER.removeprefix("https://github.com/") + "@" + PIN, "sha": PIN},
                   ])
        before = dict(name="api / build", head_sha=SHA, status="completed", conclusion="success", runner_group_id=13, runner_id=11)
        current = dict(name="api / sign / trusted", head_sha=SHA, runner_group_id=13, runner_id=12, check_run_url="test/check-runs/27")
        env = dict(GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="2", SIGNER_CHECK="27",
                   GITHUB_WORKFLOW_REF=f"{relay.REPOSITORY}/{relay.ROOT}@refs/tags/{TAG}")
        for changes, build_changes, sign_changes in [
            ({}, {}, {}), ({"head_sha": PIN}, {}, {}), ({"run_attempt": 1}, {}, {}),
            ({"referenced_workflows": run["referenced_workflows"][:1]}, {}, {}),
            ({}, {"runner_group_id": 3}, {}), ({}, {"conclusion": "failure"}, {}),
            ({}, {}, {"check_run_url": "test/check-runs/22"}), ({}, {}, {"runner_group_id": 3}),
            ({}, {}, {"runner_id": 11}), ({}, {"runner_id": None}, {}), ({}, {}, {"runner_id": None}),
        ]:
            answers = [run | changes, {"jobs": []}, {"jobs": [before | build_changes, current | sign_changes]}]
            with patch.dict(os.environ, env), patch.object(relay, "github", side_effect=answers) as request, \
                    patch.object(relay, "verify_workflow") as verify, patch.object(relay.time, "sleep") as wait:
                if not changes and not build_changes and not sign_changes:
                    relay.verify_attempt("api", SHA, PIN, TAG, "token")
                    self.assertEqual(verify.call_count, 2)
                    self.assertIn("/attempts/2/jobs", request.call_args.args[0])
                    wait.assert_called_once()
                else:
                    with self.assertRaises(ValueError):
                        relay.verify_attempt("api", SHA, PIN, TAG, "token")
