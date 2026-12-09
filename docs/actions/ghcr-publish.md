# GHCR Publish

Reusable workflow: `cobycloud/actions/.github/workflows/reusable-ghcr-publish.yml@master`

Publishes a release-tagged, multi-platform OCI image to GHCR with normalized SemVer aliases, BuildKit SBOM and maximal provenance, keyless Cosign signing, GitHub artifact attestation, anonymous pull verification, signature verification, and provenance verification.

## Caller contract

The caller must run its repository-specific tests and vulnerability gates before invoking this workflow. Publish from a protected `vMAJOR.MINOR.PATCH` or prerelease tag, or dispatch from the default branch with the reviewed commit SHA in `revision`. Revision publication sets only the `revision-<sha>` tag and keeps the release aliases unchanged.

```yaml
permissions:
  contents: read

jobs:
  gates:
    # Repository-specific tests and vulnerability scans.
    runs-on: ubuntu-latest
    steps:
      - run: echo validate

  publish:
    needs: gates
    permissions:
      contents: read
      packages: write
      id-token: write
      attestations: write
      artifact-metadata: write
    uses: cobycloud/actions/.github/workflows/reusable-ghcr-publish.yml@master
    with:
      image: ghcr.io/example/example
      package-api-path: /orgs/example/packages/container/example
      certificate-identity-regexp: ^https://github.com/example/example/.github/workflows/container.yml@refs/tags/v.*$
      build-args: |
        OCI_REVISION=${{ github.sha }}
        OCI_VERSION=${{ github.ref_name }}
        OCI_SOURCE=https://github.com/${{ github.repository }}
```

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `image` | required | Fully qualified GHCR image name. |
| `visibility` | `public` | Expected package visibility. `private` requires private package metadata, anonymous authentication denial, and a successful authenticated immutable pull. |
| `certificate-identity-regexp` | required | Expected keyless-signing identity for the caller workflow. |
| `runner` | `ubuntu-latest` | GitHub runner label. |
| `context` | `.` | Docker build context. |
| `dockerfile` | `Dockerfile` | Dockerfile path. |
| `platforms` | `linux/amd64,linux/arm64` | Target platform list. |
| `build-args` | empty | Newline-separated build arguments. |
| `tag-regex` | strict SemVer release tag | Allowed release-tag expression. |
| `package-api-path` | empty | Optional GitHub API path for package access preflight. |
| `revision` | empty | Exact default-branch commit for manual revision-only publication. |

The workflow intentionally contains no package deletion or pruning behavior.

Private mode signs the actual BuildKit provenance predicate into GHCR and
verifies that signed attestation there. It does not require the paid private
GitHub hosted-attestation feature. Public mode retains GitHub attestations.
