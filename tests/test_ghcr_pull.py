"""Verify that the shared pull action never reuses host registry credentials."""

import os
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import patch


ACTION = Path(__file__).resolve().parents[1] / "actions" / "ghcr-pull" / "pull.py"
PULL_ACTION = runpy.run_path(str(ACTION))
IMAGE = "ghcr.io/example/web@sha256:" + "a" * 64


class GhcrPullTest(unittest.TestCase):
    def test_only_digest_pinned_ghcr_images_are_accepted(self):
        parse = PULL_ACTION["image_references"]
        self.assertEqual(parse(f'["{IMAGE}","{IMAGE}"]'), [IMAGE])
        for invalid in ('["ghcr.io/example/web:latest"]', '["docker.io/example/web"]', "[]"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse(invalid)

    def test_failed_pull_removes_job_local_config(self):
        configs = []

        def docker(command, **kwargs):
            config = Path(kwargs["env"]["DOCKER_CONFIG"])
            configs.append(config)
            self.assertNotEqual(config, Path("host-docker-config"))
            self.assertNotIn("GHCR_PULL_TOKEN", kwargs["env"])
            if command[1] == "login":
                self.assertEqual(kwargs["input"], "fixture-token\n")
                self.assertIn('"ghcr.io":{}', (config / "config.json").read_text())
            else:
                self.assertNotIn("input", kwargs)
                raise subprocess.CalledProcessError(1, command)

        with (
            patch.dict(os.environ, {"DOCKER_CONFIG": "host-docker-config", "GHCR_PULL_TOKEN": "fixture-token"}),
            patch("subprocess.run", side_effect=docker),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            PULL_ACTION["pull"]([IMAGE], "fixture-actor", "fixture-token")
        self.assertEqual(len(configs), 2)
        self.assertEqual(configs[0], configs[1])
        self.assertFalse(configs[0].exists())
