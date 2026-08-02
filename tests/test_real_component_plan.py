from __future__ import annotations

from pathlib import Path

from ch_stand.assets import initialize_project as initialize_stand
from ch_workload.assets import initialize_project as initialize_workload

from ch_play.service import ChPlayService


def test_real_components_validate_and_plan_without_docker(tmp_path: Path) -> None:
    stand = tmp_path / "stand"
    workload = tmp_path / "workload"
    initialize_stand(stand)
    initialize_workload(workload)
    manifest = tmp_path / "experiment.yml"
    manifest.write_text(
        """api_version: ch_play/v1
kind: ClickHouseExperiment
metadata:
  id: real-plan
spec:
  artifact_root: artifacts
  stand:
    config: stand/configs/sharded-replicated-8.yaml
    project: stand
  workload:
    project: workload
    profiles: [imdb_cluster]
    scale: 0.001
    duration_seconds: 2
  diagnostics:
    collection_mode: remote
    target_scope: cluster
    interval_seconds: 1
""",
        encoding="utf-8",
    )
    service = ChPlayService()
    validation = service.validate_experiment(manifest)
    plan = service.plan_experiment(manifest)
    assert validation["valid"] is True
    assert validation["stand"]["topology"]["nodes"] == 8
    assert isinstance(plan["executable"], bool)
    assert plan["stand"]["component_plan"]["required_action"] == "up"
    assert plan["workload"]["install_plan"]["operation"] == "install"
    assert plan["workload"]["run_plan"]["operation"] == "run"
    assert plan["diagnostics"]["component_plan"]["mode"] == "snapshots"
