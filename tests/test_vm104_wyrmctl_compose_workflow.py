import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/reusable-vm104-wyrmctl-compose-deploy.yml"


def test_apply_limits_wait_and_compose_before_cleanup() -> None:
    apply = WORKFLOW.read_text(encoding="utf-8").split("\n  apply:\n", 1)[1]
    assert apply.startswith("    timeout-minutes: 30\n")
    lease = apply.split("Acquire VM104 mutation lease\n")[1].split("      - name:", 1)[0]
    assert 'timeout-seconds: "300"' in lease
    assert "timeout-minutes: 6" in lease
    assert "Build and deploy reviewed Compose stack\n        timeout-minutes: 15" in apply
    assert "Release VM104 mutation lease\n        if: always() && steps.host_lock.outputs.owner-token" in apply


def test_vm104_workflow_enforces_runner_and_network_boundaries() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert text.count("group: portwyrm-deployment") == 2
    assert text.count("labels: [self-hosted, Linux, X64, vm104]") == 2
    assert "has(\"private\") and has(\"edge\")" in text
    assert 'lock-name: vm104' in text
    assert "PORTWYRM_NETWORK: portwyrm-edge" in text
    assert 'env-file: {type: string, required: false, default: ""}' in text
    assert 'test -r "$ENV_FILE"' in text


def test_vm104_workflow_preserves_reviewed_plan_boundary() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "sha256sum deployment-evidence/wyrmctl-plan.json" in text
    assert "sha256sum --check deployment-evidence/plan.sha256" in text
    assert "./.cobycloud-actions/actions/wyrmctl-plan" in text
    assert "./.cobycloud-actions/actions/wyrmctl-apply" in text
    assert "./.cobycloud-actions/actions/host-mutation-lock" in text


def test_vm104_workflow_checks_out_shared_actions_before_local_use() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert text.count("repository: cobycloud/actions") == 2
    assert text.count("path: .cobycloud-actions") == 2
    shared_ref = "8a2e558cfed9b64e4be4c656d9e3c436ed3156e1"
    assert text.count(f"ref: {shared_ref}") == 2
    assert re.fullmatch(r"[0-9a-f]{40}", shared_ref)
    assert "ref: ${{ github.workflow_sha }}" not in text
    assert text.count("persist-credentials: false") >= 2
    assert text.count("./.cobycloud-actions/actions/wyrmctl-setup") == 2


def test_vm104_workflow_supports_immutable_external_workload_source() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert 'source-repository: {type: string, required: false, default: ""}' in text
    assert 'source-ref: {type: string, required: false, default: ""}' in text
    assert text.count("Checkout immutable workload source") == 2
    assert text.count("repository: ${{ inputs.source-repository }}") == 2
    assert text.count("ref: ${{ inputs.source-ref }}") == 2
    assert "git -C '${{ inputs.source-path }}' rev-parse HEAD" in text


def test_vm104_workflow_materializes_portwyrm_runtime_context() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert text.count("Resolve Portwyrm runtime context") == 2
    assert text.count('eq .Destination "/etc/letsencrypt"') == 2
    assert text.count('echo "PUBLIC_HOST=$REQUESTED_PUBLIC_HOST" >> "$GITHUB_ENV"') == 2
    assert text.count('echo "PORTWYRM_CERT_PATH=$cert_path" >> "$GITHUB_ENV"') == 2


def test_vm104_workflow_validates_tls_coverage_before_plan_and_apply() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert text.count("actions/wyrmctl-tls-coverage") == 3
    assert text.count("desired-state: ${{ inputs.desired-state }}") == 5
    assert text.count("public-host: ${{ inputs.public-host }}") == 5
    assert 'verify-live: "true"' in text


def test_vm104_workflow_verifies_strict_https_and_served_san() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "--proto '=https' --tlsv1.2" in text
    assert "--insecure" not in text
    assert " -k " not in text
    assert 'grep -Fq "DNS:$PUBLIC_HOST"' in text


def test_vm104_workflow_collects_container_diagnostics_on_failure() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "Collect container diagnostics" in text
    assert 'docker inspect "$container"' in text
    assert 'docker logs --tail 300 "$container"' in text


def test_vm104_workflow_plan_only_skips_the_entire_apply_job() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "plan-only: {type: boolean, required: false, default: false}" in text
    assert "always() && !cancelled() && !inputs.plan-only" in text
    assert "(!inputs.sealed-promotion && needs.plan.result == 'success')" in text
    assert "(inputs.sealed-promotion && needs.plan.result == 'skipped')" in text


def test_sealed_apply_verifies_live_state_and_retains_rollback_before_recreate() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    apply = text.split("\n  apply:\n", 1)[1]
    assert "name: ${{ inputs.reviewed-artifact-name }}" in apply
    assert "artifact-out: deployment-evidence/live-plan.json" in apply
    assert "artifact: deployment-evidence/wyrmctl-plan.json" in apply
    positions = [apply.index(step) for step in (
        "Acquire VM104 mutation lease",
        "Compare with current VM104 state under the lease",
        "Verify exact reviewed plan and retain rollback image",
        "Apply exact verified no-op route artifact",
        "Build and deploy reviewed Compose stack",
    )]
    assert positions == sorted(positions)
