from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from ch_play.contract import (
    CAPABILITY_SCHEMA_VERSION,
    CONTRACT_VERSION,
    EXIT_CODES,
    MACHINE_INTERFACE,
    canonical_hash,
)
from ch_play.runner import ComponentInvocation
from ch_play.service import ChPlayError, ChPlayService


def _envelope(
    component: str,
    command: str,
    request_id: str,
    *,
    status: str = "succeeded",
    result: Any = None,
    artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "contract_version": CONTRACT_VERSION,
        "component": component,
        "component_version": "test-1",
        "command": command,
        "request_id": request_id,
        "status": status,
        "result": result,
        "artifacts": artifacts or [],
        "warnings": [],
        "error": None,
    }


class FakeRunner:
    def __init__(
        self,
        topology: dict[str, int] | None = None,
        active_lease: dict[str, Any] | None = None,
    ) -> None:
        self.topology = topology or {"shards": 4, "replicas": 2}
        self.active_lease = active_lease or {"active": False}
        self.invocations: list[ComponentInvocation] = []

    def run(self, invocation: ComponentInvocation) -> dict[str, Any]:
        self.invocations.append(invocation)
        component = invocation.component
        arguments = invocation.arguments
        if "--component-capabilities" in arguments:
            command_names = {
                "ch_stand": {"active", "validate", "plan", "up", "apply", "down"},
                "ch_workload": {"validate", "plan", "install", "run"},
                "ch_diag": {"validate", "explain-plan", "snapshots", "summarize"},
            }[component]
            commands = {
                command: {
                    "mutates_target": command in {"up", "apply", "down", "install", "run"},
                    "machine_output": True,
                    "accepts_plan_hash": command in {"apply", "install", "run"},
                }
                for command in command_names
            }
            result = {
                "capability_schema_version": CAPABILITY_SCHEMA_VERSION,
                "contract_version": CONTRACT_VERSION,
                "component": component,
                "component_version": "test-1",
                "machine_interface": MACHINE_INTERFACE,
                "commands": commands,
                "exit_codes": EXIT_CODES,
                "secret_policy": {},
            }
            return _envelope(component, "capabilities", invocation.request_id, result=result)
        command = next(
            (
                value
                for value in arguments
                if value
                in {
                    "validate",
                    "active",
                    "plan",
                    "up",
                    "apply",
                    "down",
                    "install",
                    "run",
                    "explain-plan",
                    "snapshots",
                    "summarize",
                }
            ),
            "unknown",
        )
        if component == "ch_stand" and command == "plan":
            result = {
                "required_action": "up",
                "plan_hash": canonical_hash({"stand": "up"}),
                "reason": "stand is absent",
            }
            return _envelope(component, command, invocation.request_id, result=result)
        if component == "ch_stand" and command == "active":
            return _envelope(
                component,
                command,
                invocation.request_id,
                result=self.active_lease,
            )
        if component == "ch_stand" and command in {"up", "apply"}:
            return _envelope(
                component,
                command,
                invocation.request_id,
                result={"project": "test-stand", "state": "ready"},
            )
        if component == "ch_stand" and command == "down":
            return _envelope(
                component,
                command,
                invocation.request_id,
                result={"state": "removed"},
            )
        if component == "ch_workload" and command == "validate":
            return _envelope(
                component,
                command,
                invocation.request_id,
                result={
                    "valid": True,
                    "profiles": [
                        {
                            "name": "imdb_cluster",
                            "topology": self.topology,
                            "profile_hash": canonical_hash({"profile": "imdb_cluster"}),
                        }
                    ],
                },
            )
        if component == "ch_workload" and command == "plan":
            operation = arguments[arguments.index("--operation") + 1]
            return _envelope(
                component,
                command,
                invocation.request_id,
                status="planned",
                result={
                    "operation": operation,
                    "plan_hash": canonical_hash({"operation": operation}),
                },
            )
        if component == "ch_workload" and command in {"install", "run"}:
            return _envelope(
                component,
                command,
                invocation.request_id,
                result={"operation": command},
            )
        if component == "ch_diag" and command == "explain-plan":
            return _envelope(
                component,
                command,
                invocation.request_id,
                result={"plan_hash": canonical_hash({"diag": "snapshots"})},
            )
        if component == "ch_diag" and command == "snapshots":
            return _envelope(
                component,
                command,
                invocation.request_id,
                result={"summary": {"snapshot_count": 2}},
            )
        return _envelope(component, command, invocation.request_id, result={"valid": True})


@pytest.fixture
def experiment(tmp_path: Path) -> Path:
    stand = tmp_path / "stand"
    workload = tmp_path / "workload"
    stand.mkdir()
    workload.mkdir()
    (stand / "stand.yml").write_text(
        """api_version: ch_stand/v1
kind: ClickHouseStand
metadata:
  name: test-stand
spec:
  clickhouse:
    version: 25.8.28.1
    database: ch_workload
    user: default
    cluster_name: ch_stand_4s2r
  topology:
    shards: 4
    replicas: 2
    keeper_nodes: 3
  storage:
    root_directory: .ch_stand/test-stand
  ports:
    http_base: 18160
    native_base: 19040
    ssh_base: 12260
    keeper_base: 19220
""",
        encoding="utf-8",
    )
    credentials = stand / ".ch_stand" / "credentials"
    ssh = credentials / "ssh"
    ssh.mkdir(parents=True)
    database = credentials / "clickhouse.json"
    database.write_text(
        json.dumps({"version": 1, "user": "default", "password": "test-secret"}),
        encoding="utf-8",
    )
    private = ssh / "ch_stand_test"
    public = ssh / "ch_stand_test.pub"
    private.write_text("private", encoding="utf-8")
    public.write_text("public", encoding="utf-8")
    os.chmod(database, 0o600)
    os.chmod(private, 0o600)
    os.chmod(public, 0o644)
    manifest = tmp_path / "experiment.yml"
    manifest.write_text(
        """api_version: ch_play/v1
kind: ClickHouseExperiment
metadata:
  id: imdb-test
spec:
  artifact_root: artifacts
  stand:
    config: stand/stand.yml
    project: stand
  workload:
    project: workload
    profiles: [imdb_cluster]
    duration_seconds: 1
    install: true
  diagnostics:
    collection_mode: remote-db-only
    target_scope: cluster
    interval_seconds: 0.2
    report_name: during-workload
""",
        encoding="utf-8",
    )
    return manifest


def test_plan_is_deterministic_and_binds_component_versions(experiment: Path) -> None:
    service = ChPlayService(FakeRunner())
    first = service.plan_experiment(experiment)
    second = service.plan_experiment(experiment)
    assert first == second
    assert first["plan_hash"].startswith("sha256:")
    assert first["components"] == {
        "ch_diag": "test-1",
        "ch_stand": "test-1",
        "ch_workload": "test-1",
    }
    assert first["stand"]["topology"] == {"shards": 4, "replicas": 2, "nodes": 8}


def test_plan_rejects_workload_topology_mismatch(experiment: Path) -> None:
    service = ChPlayService(FakeRunner({"shards": 2, "replicas": 2}))
    with pytest.raises(ValueError, match="requires topology"):
        service.plan_experiment(experiment)


def test_plan_blocks_a_lease_owned_by_another_project(experiment: Path) -> None:
    service = ChPlayService(
        FakeRunner(
            active_lease={
                "active": True,
                "project": "other-stand",
                "instance_id": "different",
            }
        )
    )
    plan = service.plan_experiment(experiment)
    assert plan["executable"] is False
    assert plan["stand"]["lease_conflict"] is True


def test_synchronous_run_retains_stand_and_writes_durable_state(experiment: Path) -> None:
    runner = FakeRunner()
    service = ChPlayService(runner)
    plan = service.plan_experiment(experiment)
    result = service.run_experiment(
        experiment,
        plan_hash=plan["plan_hash"],
        run_id="run-001",
    )
    assert result["state"] == "succeeded"
    assert result["current_step"] == "complete"
    assert result["workload"]["operation"] == "run"
    assert result["diagnostics"]["summary"]["snapshot_count"] == 2
    assert not any("down" in invocation.arguments for invocation in runner.invocations)
    events = service.experiment_events(experiment, "run-001")
    assert [event["type"] for event in events["events"]][-1] == "run_completed"
    teardown = service.teardown_experiment(experiment, "run-001")
    assert teardown["stand_teardown"] == {"state": "removed"}
    assert any("down" in invocation.arguments for invocation in runner.invocations)


def test_stale_plan_is_rejected_before_creating_run_directory(experiment: Path) -> None:
    service = ChPlayService(FakeRunner())
    with pytest.raises(ChPlayError, match="stale plan"):
        service.run_experiment(
            experiment,
            plan_hash="sha256:stale",
            run_id="run-stale",
        )
    assert not (experiment.parent / "artifacts" / "run-stale").exists()


def test_teardown_requires_force_to_clear_data(experiment: Path) -> None:
    service = ChPlayService(FakeRunner())
    with pytest.raises(ChPlayError, match="requires force"):
        service.teardown_experiment(experiment, "missing", clear_data=True)
