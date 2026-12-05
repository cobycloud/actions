# Qualifying and publishing a uv workspace

Call `reusable-uv-workspace-distributions.yml` with the shared Actions commit pinned. The root test group must lock the published `license-gate` package from PyPI. When License Gate itself is a workspace member, the isolated tests install its candidate wheel. Each buildable member needs package-owned tests and readme-standards configuration. All members, including members outside a release, take the workspace and installed-artifact checks.

## README gate

Pin `readme-standards==0.2.0` in the root `governance` group and commit `uv.lock`.
The README gate runs with that locked group on Python 3.12. It requires
`workspace-guide-v1` in the root manifest and `package-guide-v1` in every
member manifest, including facades. It checks each README independently of its
configured role after deriving the expected paths from locked uv membership.

The reusable workflow runs the `uv-workspace-readmes` composite. A repository
with custom CI can call the same composite after checkout and uv setup using
`cobycloud/actions/actions/uv-workspace-readmes@<full-commit-sha>`.

## Release qualification

For a release, attach a passing JSON evidence record to the SSOT release before certification and promotion. Include exactly one `publication` object across the release's attached evidence files. Use a qualified plan's actual SHA-256 digests. The following abbreviated example illustrates selecting only the core distribution.

```json
{
  "publication": {
    "release_id": "rel:0.1.0",
    "boundary_ids": ["bnd:default"],
    "registry": "pypi.org",
    "distributions": [{
      "name": "example-core",
      "version": "0.1.0",
      "files": {
        "example_core-0.1.0-py3-none-any.whl": "<qualified wheel SHA-256>",
        "example_core-0.1.0.tar.gz": "<qualified sdist SHA-256>"
      }
    }]
  }
}
```

Pass the promoted release ID to qualification. The shared helper checks the frozen promotion snapshot and evidence hashes, reruns boundary-linked tests, and writes the exact publication selection into the candidate bundle. Use the same Actions revision for the publisher. The publisher verifies the source revision, destination, selected member versions and file hashes. It checks already-published prerequisites outside the selection by digest and uploads approved members in dependency order. Previous bundles without explicit publication evidence need fresh qualification.

When PyPI projects have separate Trusted Publishing environments, pass the
normalized project to `release-check --project` and to the publish composite's
`project` input. Both gates require the project to be in the promoted scope.
The publisher requires each earlier approved project in the candidate order
and each direct workspace prerequisite to be available with the verified
hashes before it uploads the requested project.
