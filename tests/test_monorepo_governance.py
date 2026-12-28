import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "actions/_lib"))
import monorepo_governance as governance
import ruff_inventory


class MonorepoGovernanceTests(unittest.TestCase):
    def test_workflow_mirror_requires_own_repo_and_both_immutable_pins(self):
        catalog, mirror = "a" * 40, "b" * 40
        config = dict(repository="org/app", actions_ref=catalog, workflow_mirror_ref=mirror)
        caller = (
            f"  uses: org/app/.github/workflows/reusable-monorepo-ci.yml@{mirror}\n"
            f"    actions-revision: {catalog}"
        )

        def check(source, profile):
            governance.verify_caller("ci.yml", source, "monorepo-ci", profile)

        with patch.dict("os.environ", GITHUB_REPOSITORY="org/app"):
            check(caller, config)
            for bad in (
                caller.replace("org/app", "other/app"),
                caller.replace(mirror, "master"),
                caller.replace(catalog, mirror),
                caller.replace(mirror, catalog),
                caller + "\n  steps:",
            ):
                with self.assertRaises(ValueError):
                    check(bad, config)
            with self.assertRaises(ValueError):
                check(caller, {"actions_ref": catalog})
            upstream = caller.replace("org/app", "cobycloud/actions").replace(mirror, catalog)
            check(upstream, {"actions_ref": catalog})
        with patch.dict("os.environ", GITHUB_REPOSITORY="other/app"):
            with self.assertRaises(ValueError):
                check(caller, config)

    def test_linked_selection_skips_only_unlinked_or_non_executable_records(self):
        linked = {"feature_ids": ["feat:a"], "id": "test:a"}
        run = {"argv": ["pytest"]}
        rows = [
            linked,
            dict(linked, execution=None),
            dict(linked, execution={}),
            dict(linked, execution=run),
            {"execution": run},
        ]
        self.assertEqual(governance.linked_ids(rows), ["test:a"])
        with self.assertRaises(TypeError):
            governance.linked_ids([dict(linked, execution=[])])

    def test_inventory_requires_both_reviewed_digest_and_exact_findings(self):
        data = b'{"source.py": {"ANN001 f missing": 1}}'
        digest = hashlib.sha256(data).hexdigest()
        with patch.object(ruff_inventory, "inventory", return_value=json.loads(data)):
            ruff_inventory.verify(data, digest)
            with self.assertRaises(ValueError):
                ruff_inventory.verify(data + b" ", digest)
        for changed in ({}, {"source.py": {"ANN001 g missing": 1}}):
            with (
                patch.object(ruff_inventory, "inventory", return_value=changed),
                self.assertRaises(ValueError),
            ):
                ruff_inventory.verify(data, digest)

    def test_runner_scope_and_default_gates(self):
        for name, count in (("monorepo-ci", 4), ("ssot-governance", 1)):
            path = Path(__file__).resolve().parents[1] / ".github/workflows"
            workflow = (path / f"reusable-{name}.yml").read_text()
            for guard in (
                "inputs.shortlived && github.event.repository.private",
                "github.event.pull_request.head.repo.full_name == github.repository",
                '"ubuntu-24.04"',
            ):
                self.assertEqual(workflow.count(guard), count)
            if name == "monorepo-ci":
                self.assertEqual(
                    workflow.count("if: always() && inputs.test-fixtures"), 2
                )
                self.assertIn("ruff check tests pkgs", workflow)
                self.assertIn("ty check tests pkgs", workflow)
                self.assertIn("needs: [policy, workspace, ssot]", workflow)
                self.assertIn("matrix.gate == 'linked' && inputs.linked-workers || 0", workflow)
                self.assertIn("inputs.test-fixtures && 60 || (matrix.gate == 'linked' && inputs.linked-workers && 45) || 20", workflow)

    def test_linked_report_requires_each_case_to_pass_once(self):
        report = {
            "resolved_tests": [{"id": "tst:layout"}],
            "cases": [{"test_id": "tst:layout", "outcome": "passed"}],
        }
        governance.verify_report(report, requested=["tst:layout"])
        with self.assertRaises(ValueError):
            governance.verify_report(report, requested=["tst:layout", "tst:omitted"])
        for cases in (
            [],
            [{"test_id": "tst:layout", "outcome": "skipped"}],
            report["cases"] * 2,
        ):
            with self.subTest(cases=cases), self.assertRaises(ValueError):
                governance.verify_report({**report, "cases": cases})

    def test_release_record_requires_frozen_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = root / ".ssot/registry.json"
            registry.parent.mkdir()
            release = {
                "id": "rel:example",
                "status": "candidate",
                "boundary_ids": ["bnd:example"],
            }
            boundary = {"id": "bnd:example", "frozen": False}
            registry.write_text(
                json.dumps({"releases": [release], "boundaries": [boundary]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "frozen"):
                governance.release_record(root, "rel:example", {"candidate"})
            boundary["frozen"] = True
            registry.write_text(
                json.dumps({"releases": [release], "boundaries": [boundary]}),
                encoding="utf-8",
            )
            self.assertEqual(
                governance.release_record(root, "rel:example", {"candidate"}),
                (release, ["bnd:example"]),
            )
            with self.assertRaisesRegex(ValueError, "promoted"):
                governance.release_record(root, "rel:example", {"promoted"})

    def test_coverage_requires_a_report_even_when_pytest_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pkgs/070-facade/package/src").mkdir(parents=True)
            with patch.object(governance, "run") as run:
                with self.assertRaisesRegex(ValueError, "without XML"):
                    governance.coverage(
                        root,
                        [{"ecosystem": "pypi", "path": "pkgs/070-facade/package"}],
                        0,
                        root,
                    )
            self.assertIn("--cov-branch", run.call_args.args)
            self.assertNotIn("--cov-fail-under=0", run.call_args.args)

    def test_release_preparation_uses_only_the_reviewed_frozen_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            scope = root / ".ssot/evidence/prepare.json"
            scope.parent.mkdir(parents=True)
            registry = {
                "releases": [
                    {
                        "id": "rel:demo",
                        "status": "candidate",
                        "version": "1.1.0",
                        "boundary_ids": ["bnd:demo"],
                        "evidence_ids": ["evd:scope"],
                    }
                ],
                "boundaries": [{"id": "bnd:demo", "frozen": True}],
                "evidence": [
                    {
                        "id": "evd:scope",
                        "kind": "release-preparation",
                        "status": "collected",
                        "path": ".ssot/evidence/prepare.json",
                    }
                ],
            }
            (root / ".ssot/registry.json").write_text(
                json.dumps(registry), encoding="utf-8"
            )
            selection = {
                "release_id": "rel:demo",
                "boundary_ids": ["bnd:demo"],
                "package_id": "demo",
            }
            scope.write_text(json.dumps(selection), encoding="utf-8")
            member = root / "pkgs/070-facade/demo"
            member.mkdir(parents=True)
            (member / "pyproject.toml").write_text(
                '[project]\nname = "demo"\nversion = "1.0.0"\n', encoding="utf-8"
            )
            rows = [{"id": "demo", "ecosystem": "pypi", "path": "pkgs/070-facade/demo"}]
            with (
                patch.dict("os.environ", {"GITHUB_SHA": "a" * 40}),
                patch.object(governance, "run", return_value=""),
            ):
                governance.prepare(root, rows, "rel:demo", root)
                plan = json.loads(
                    (root / "release-plan.json").read_text(encoding="utf-8")
                )
                self.assertEqual(
                    (plan["tag"], plan["boundaries"]), ("demo/v1.1.0", ["bnd:demo"])
                )
                scope.write_text(
                    json.dumps({**selection, "boundary_ids": ["bnd:other"]}),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "scope differs"):
                    governance.prepare(root, rows, "rel:demo", root)

    def test_base_obligations_cannot_disable_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            event = Path(directory) / "pull-request.json"
            event.write_text(
                json.dumps({"pull_request": {"base": {"sha": "a" * 40}}}),
                encoding="utf-8",
            )
            with patch.dict(
                "os.environ",
                {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event)},
            ):
                with patch.object(
                    governance,
                    "run",
                    side_effect=[None, ".github/monorepo.toml\n", "coverage = true\n"],
                ):
                    with self.assertRaisesRegex(ValueError, "still requires coverage"):
                        governance.preserve_base_obligations({"coverage": False}, set())

    def test_publisher_does_not_install_and_verifier_does_not_upload(self):
        import uv_distributions

        member = {
            "name": "demo",
            "version": "1.0",
            "pypi": True,
            "dependencies": [],
            "files": {"demo-1.0.tar.gz": "a" * 64},
        }
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory)
            (bundle / "publication.json").write_text(
                json.dumps(
                    {
                        "source": "source",
                        "registry": "test.pypi.org",
                        "distributions": [member],
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(uv_distributions, "load_bundle", return_value=[member]):
                with patch.object(uv_distributions, "run") as run:
                    with patch.object(
                        uv_distributions,
                        "registry_files",
                        side_effect=[{}, member["files"]],
                    ):
                        uv_distributions.deliver(
                            bundle, "source", "test.pypi.org", "3.12", phase="upload"
                        )
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(run.call_args.args[:2], ("uv", "publish"))
                    run.reset_mock()
                    with patch.object(
                        uv_distributions, "registry_files", return_value={}
                    ):
                        with self.assertRaisesRegex(ValueError, "does not yet contain"):
                            uv_distributions.deliver(
                                bundle,
                                "source",
                                "test.pypi.org",
                                "3.12",
                                phase="verify",
                            )
                    run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
