import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "actions/verify-pqc-release-manifest/release_manifest.py"


def test_consumer_requires_the_expected_signed_release(tmp_path):
    executable = shutil.which("openssl")
    if executable is None:
        pytest.skip("OpenSSL is unavailable")
    algorithms = subprocess.check_output([executable, "list", "-signature-algorithms"], text=True)
    if "ML-DSA-65" not in algorithms:
        pytest.skip("OpenSSL ML-DSA-65 is unavailable")

    artifact = tmp_path / "release.tar"
    manifest = tmp_path / "manifest.json"
    signature = tmp_path / "manifest.sig"
    secret = tmp_path / "signing.pem"
    trusted = tmp_path / "trusted.pem"
    wrong = tmp_path / "untrusted.pem"
    artifact.write_bytes(b"candidate artifact")

    def create_key(public_key):
        subprocess.run(
            [executable, "genpkey", "-algorithm", "ML-DSA-65", "-out", str(secret)],
            check=True,
        )
        subprocess.run(
            [executable, "pkey", "-in", str(secret), "-pubout", "-out", str(public_key)],
            check=True,
        )

    create_key(wrong)
    create_key(trusted)

    def invoke(operation, key, release="audit-1"):
        return subprocess.run(
            [
                sys.executable, str(SCRIPT), operation,
                "--artifact", str(artifact), "--manifest", str(manifest),
                "--signature", str(signature), "--project", "cobycloud/actions",
                "--release", release, "--key", str(key),
            ],
            capture_output=True,
        )

    assert invoke("sign", secret).returncode == 0
    assert invoke("verify", trusted).returncode == 0
    assert invoke("verify", wrong).returncode != 0
    assert invoke("verify", trusted, "an-unexpected-release").returncode != 0

    original_signature = signature.read_bytes()
    signature.unlink()
    assert invoke("verify", trusted).returncode != 0
    signature.write_bytes(original_signature)
    artifact.write_bytes(b"modified after signing")
    assert invoke("verify", trusted).returncode != 0
