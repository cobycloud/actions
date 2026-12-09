"""Pull private or public GHCR images with a job-local Docker configuration."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path


IMAGE_REFERENCE = re.compile(
    r"ghcr\.io/[a-z0-9]+(?:[._-]+[a-z0-9]+)*"
    r"(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)+@sha256:[0-9a-f]{64}"
)


def image_references(value: str) -> list[str]:
    """Validate the complete input before using the token or pulling images."""
    try:
        images = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError("images must be a JSON array of pinned GHCR references") from error
    if not isinstance(images, list) or not images or not all(
        isinstance(image, str) and IMAGE_REFERENCE.fullmatch(image) for image in images
    ):
        raise ValueError("each image must be a ghcr.io reference pinned by sha256")
    return list(dict.fromkeys(images))


def pull(images: list[str], actor: str, token: str) -> None:
    """Authenticate and verify the selected images without retaining credentials."""
    if not actor or not token:
        raise ValueError("GitHub Actions must provide an actor and a token with packages: read")

    with tempfile.TemporaryDirectory(prefix="ghcr-pull-", dir=os.environ.get("RUNNER_TEMP")) as config:
        # An explicit auth entry keeps Docker from selecting a host credential helper.
        (Path(config) / "config.json").write_text('{"auths":{"ghcr.io":{}}}', encoding="utf-8")
        environment = {key: value for key, value in os.environ.items() if key != "GHCR_PULL_TOKEN"}
        environment["DOCKER_CONFIG"] = config
        subprocess.run(
            ["docker", "login", "ghcr.io", "--username", actor, "--password-stdin"],
            env=environment,
            input=token + "\n",
            text=True,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        for image in images:
            subprocess.run(["docker", "pull", image], env=environment, check=True)
            subprocess.run(
                ["docker", "image", "inspect", image],
                env=environment,
                stdout=subprocess.DEVNULL,
                check=True,
            )


def main() -> None:
    """Read GitHub's workflow inputs and run the pull."""
    try:
        images = image_references(os.environ.get("GHCR_PULL_IMAGES", ""))
        pull(images, os.environ.get("GITHUB_ACTOR", ""), os.environ.get("GHCR_PULL_TOKEN", ""))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
