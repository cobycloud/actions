# Pull pinned GHCR images

Use this action from the job that owns the deployment, rehearsal, or rollback.
Grant that repository Actions Read on each private image package. The job
uses its built-in token with `packages: read`.

```yaml
permissions:
  contents: read
  packages: read

steps:
  - name: Pull the reviewed images
    uses: cobycloud/actions/actions/ghcr-pull@<reviewed-commit>
    with:
      images: ${{ steps.release.outputs.images-json }}
```

Pass a nonempty JSON array of digest-pinned `ghcr.io` references from the
reviewed release lock. The runner needs Bash, Python 3, and Docker. Docker
receives credentials on stdin and uses a temporary configuration that the
action removes when it exits. Subsequent Compose steps should use the verified
local images without pulling again.
