from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Target:
    repository: str
    commit: str
    owner: str
    public_host: str
    project: str
    service: str
    container: str


def read_target() -> Target:
    containers = json.loads(os.environ["CONTAINERS"])
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], str):
        raise ValueError("sealed promotion requires exactly one app container")
    target = Target(
        os.environ["GITHUB_REPOSITORY"],
        os.environ["GITHUB_SHA"],
        os.environ["OWNER"],
        os.environ["PUBLIC_HOST"],
        os.environ["COMPOSE_PROJECT"],
        os.environ["PUBLIC_SERVICE"],
        containers[0],
    )
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value) for value in (
        target.owner, target.project, target.service, target.container
    )):
        raise ValueError("invalid sealed promotion target")
    return target


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_plan(path: Path, target: Target) -> dict[str, Any]:
    plan = json.loads(path.read_text(encoding="utf-8"))
    metadata, spec = plan["metadata"], plan["spec"]
    if (
        metadata["repository"] != target.repository
        or metadata["environment"] != "production"
        or spec["source"]["commit"] != target.commit
    ):
        raise ValueError("plan does not bind to the target repository, environment and commit")
    expires_at = metadata["expiresAt"]
    if expires_at is not None and datetime.fromisoformat(
        expires_at.replace("Z", "+00:00")
    ) <= datetime.now(timezone.utc):
        raise ValueError("plan has expired")
    if spec["conflicts"] or spec["dns"]["conflicts"] or spec["dns"]["operations"]:
        raise ValueError("sealed Compose promotion requires no route conflicts or DNS changes")

    expected = {
        ("certificate", f"cert.{target.owner}"),
        ("proxy_host", f"proxy.{target.owner}"),
    }
    operations = spec["operations"]
    if len(operations) != len(expected) or {
        (operation["kind"], operation["resource_id"]) for operation in operations
    } != expected:
        raise ValueError("sealed plan does not contain the exact target resources")
    for operation in operations:
        desired = operation["desired"]
        if (
            operation["action"] != "noop"
            or operation["owner"] != target.owner
            or desired["domain_names"] != [target.public_host]
            or (operation["kind"] == "proxy_host" and desired["forward_host"] != target.container)
        ):
            raise ValueError("sealed Compose promotion requires target certificate and proxy no-ops")
    return spec


def inspect_rollback_image(target: Target) -> dict[str, str]:
    template = (
        '{"name":{{json .Name}},"image_id":{{json .Image}},'
        '"reference":{{json .Config.Image}},"running":{{json .State.Running}},'
        '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
        '"service":{{json (index .Config.Labels "com.docker.compose.service")}}}'
    )
    container = json.loads(subprocess.check_output(
        ["docker", "inspect", "--type", "container", "--format", template, target.container],
        text=True,
    ))
    image_id = container["image_id"]
    if (
        container["name"] != f"/{target.container}"
        or container["project"] != target.project
        or container["service"] != target.service
        or not container["running"]
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id)
        or not container["reference"]
    ):
        raise ValueError("live container does not match the requested rollback target")
    local_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image_id],
        text=True,
    ).strip()
    if local_id != image_id:
        raise ValueError("rollback image is unavailable locally")
    return {"image_id": image_id, "reference": container["reference"]}


def capture(plan_path: Path, receipt_path: Path, target: Target) -> str:
    read_plan(plan_path, target)
    receipt = {
        "version": 1,
        "environment": "production",
        "target": asdict(target),
        "plan_sha256": digest(plan_path),
        "rollback": inspect_rollback_image(target),
    }
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return digest(receipt_path)


def verify(
    plan_path: Path, receipt_path: Path, live_plan_path: Path, seal: str, target: Target
) -> dict[str, str]:
    if not re.fullmatch(r"[a-f0-9]{64}", seal) or digest(receipt_path) != seal:
        raise ValueError("reviewed promotion receipt checksum mismatch")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if (
        receipt["version"] != 1
        or receipt["environment"] != "production"
        or receipt["target"] != asdict(target)
        or receipt["plan_sha256"] != digest(plan_path)
    ):
        raise ValueError("reviewed receipt does not bind to the selected target and exact plan")
    reviewed = read_plan(plan_path, target)
    if read_plan(live_plan_path, target) != reviewed:
        raise ValueError("live route plan drifted after review")
    current_image = inspect_rollback_image(target)
    if current_image != receipt["rollback"]:
        raise ValueError("live rollback image drifted after review")
    return current_image


def main() -> None:
    target = read_target()
    folder = Path("deployment-evidence")
    plan = folder / "wyrmctl-plan.json"
    receipt = folder / "promotion.json"
    if os.environ["OPERATION"] == "capture":
        seal = capture(plan, receipt, target)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(f"Reviewed promotion seal for {target.owner}: \x60{seal}\x60", file=summary)
        return
    if os.environ["OPERATION"] != "verify":
        raise ValueError("unknown reviewed promotion operation")
    rollback = verify(plan, receipt, folder / "live-plan.json", os.environ["REVIEWED_SEAL"], target)
    run_id = os.environ["GITHUB_RUN_ID"]
    if not run_id.isdecimal():
        raise ValueError("invalid workflow run ID")
    retained = f"vm104-rollback/{target.project}:{run_id}"
    subprocess.run(["docker", "image", "tag", rollback["image_id"], retained], check=True)
    with (folder / "retained-rollback.json").open("w", encoding="utf-8") as output:
        json.dump({**rollback, "retained_tag": retained}, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
