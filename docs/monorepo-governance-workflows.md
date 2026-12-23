# Monorepo governance workflows

Pin each caller to a reviewed full commit SHA of this repository. Pass that SHA as `actions-revision` so the job checks out the matching helpers. The consumer owns events and branch protections. The shared workflows run on hosted Ubuntu runners.

| Workflow | Behavior |
| --- | --- |
| `reusable-monorepo-ci.yml` | Checks layout, base-branch obligations, native membership and dependencies, README policy, typing, native tests, and isolated distribution checks. SSOT validation and linked tests run independently. The aggregate requires each lane to succeed. |
| `reusable-ssot-governance.yml` | Validates the registry and previews status and workspace catalog changes. An optional `boundary-id` produces a freeze patch for review. |
| `reusable-python-branch-coverage.yml` | Measures branch coverage across indexed Python source directories using the locked pytest-cov dependency. The optional `minimum` defaults to zero and HTML/XML reports upload even on a threshold failure. |
| `reusable-monorepo-release-prepare.yml` | Plans one indexed Python version from frozen SSOT scope, applies the version bump, and refreshes the uv lock. It uploads a review patch. Enable `open-pr` and grant `contents: write` and `pull-requests: write` to open a draft PR. |
| `reusable-monorepo-release.yml` | Runs CI and qualifies the exact wheel and sdist bytes selected by promoted SSOT evidence. Enable `publish-pypi` to deliver through the configured protected `publisher-environment` with `id-token: write`. It verifies registry readback and clean installs in a separate job and produces an SSOT closure patch for review. |

The CI profile runs the full applicable workspace. Use a private named pnpm root with an exact `packageManager` version, a root Vitest command, and numbered members for each native ecosystem. Python distribution CI uses the locked Python 3.12 test environment. Coverage currently runs at workspace scope on Python 3.12. Configure `pytest-cov` in the locked test dependency group before enabling coverage.

SSOT maintenance and releases run from protected-branch manual dispatches. Preparation uses a collected or passing `release-preparation` evidence record attached to the SSOT release. Its file records `release_id`, the exact frozen `boundary_ids`, and the one indexed `package_id` whose manifest to bump. The new version comes from the release record. Promotion then uses the existing [scoped release qualification](../.github/workflows/reusable-uv-scoped-release.yml) contract for package identities, hashes, and destination.

The delivery lane supports PyPI and TestPyPI for a promoted root release. Configure Trusted Publishing and protected environments before enabling delivery. The upload job uses only the qualified bundle and does not run the consumer’s package code. Composed workspace delivery requiring signed receipts, non-Python registry publication, and automatic landing of the SSOT closure patch require their own qualification.

## Optional migration inputs

Both CI and SSOT preview default to Ubuntu 24.04 on GitHub. Set `shortlived: true`
only for private repositories admitted to the isolated Linux X64 runner group.
Fork PRs, public repositories and other event types retain the hosted runner.
Keep group access restricted to trusted repositories.

CI supports two independent opt-ins.

* `test-fixtures: true` calls `bash .github/scripts/test-fixtures.sh start`
  before native pytest and before linked SSOT execution, in separate jobs.
  Export job variables through GITHUB_ENV and implement idempotent `stop` cleanup
  even after partial setup. The SSOT job gets 60 minutes with fixtures enabled.
* `ruff-baseline-sha256` pins the exact bytes of a reviewed
  `tests/governance/ruff-baseline.json`. Use only for inherited diagnostics.
  Full Ruff output must match counts by relative path, rule, qualified scope and
  message. Remove resolved entries and review the new digest in the same PR.
  Leave the input empty for clean repositories. Type checks always run on the
  normal success path.

Linked selection ignores absent and null execution metadata. A root registry
still needs executable coverage and every selected case must pass.
