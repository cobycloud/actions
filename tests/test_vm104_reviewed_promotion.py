import importlib.util
import json
import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / "actions/vm104-reviewed-compose-promotion/promotion.py"
SPEC = importlib.util.spec_from_file_location("compose_promotion", PATH)
promotion = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = promotion
SPEC.loader.exec_module(promotion)


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    target = promotion.Target("tigrbl/fleet", "a" * 40, "engine-demo", "demo.example.com",
                              "engine-demo", "app", "engine-demo")
    plan = {
        "metadata": {
            "repository": target.repository,
            "environment": "production",
            "expiresAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        },
        "spec": {
            "source": {"commit": target.commit},
            "inputs": {"liveStateFingerprint": "first-fingerprint"},
            "conflicts": [],
            "operations": [
                {
                    "kind": kind,
                    "resource_id": f"{prefix}.{target.owner}",
                    "action": "noop",
                    "owner": target.owner,
                    "desired": {
                        "domain_names": [target.public_host],
                        "forward_host": target.container,
                    },
                }
                for kind, prefix in [("certificate", "cert"), ("proxy_host", "proxy")]
            ],
            "dns": {"conflicts": [], "operations": [], "liveStateFingerprint": "dns-fingerprint"},
        },
    }
    original = tmp_path / "original.json"
    live = tmp_path / "live.json"
    receipt = tmp_path / "promotion.json"
    original.write_text(json.dumps(plan), encoding="utf-8")
    image = {"image_id": "sha256:" + "f" * 64, "reference": "fleet:prior"}
    monkeypatch.setattr(promotion, "inspect_rollback_image", lambda target: image)
    seal = promotion.capture(original, receipt, target)
    current = deepcopy(plan)
    current["metadata"]["id"] = "different-regeneration-id"
    current["metadata"]["expiresAt"] = None
    live.write_text(json.dumps(current), encoding="utf-8")
    return target, original, receipt, live, seal, image, current


def test_exact_reviewed_noop_accepts_fresh_evidence(candidate):
    target, original, receipt, live, seal, image, _ = candidate
    assert promotion.verify(original, receipt, live, seal, target) == image


@pytest.mark.parametrize("change", ["fingerprint", "dns", "proxy", "owner", "commit", "image", "seal", "plan"])
def test_promotion_rejects_stale_or_unreviewed_evidence(candidate, monkeypatch, change):
    target, original, receipt, live, seal, _, regenerated = candidate
    if change == "fingerprint":
        regenerated["spec"]["inputs"]["liveStateFingerprint"] = "changed"
    elif change == "dns":
        regenerated["spec"]["dns"]["liveStateFingerprint"] = "changed"
    elif change == "proxy":
        regenerated["spec"]["operations"][1]["action"] = "update"
    elif change == "owner":
        regenerated["spec"]["operations"][1]["owner"] = "other-owner"
    elif change == "commit":
        regenerated["spec"]["source"]["commit"] = "b" * 40
    elif change == "image":
        monkeypatch.setattr(promotion, "inspect_rollback_image", lambda target: {"image_id": "changed"})
    elif change == "seal":
        seal = "f" * 64
    elif change == "plan":
        original.write_text("{}")
    live.write_text(json.dumps(regenerated), encoding="utf-8")
    with pytest.raises(ValueError):
        promotion.verify(original, receipt, live, seal, target)
