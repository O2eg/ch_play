"""High-level ClickHouse experiment orchestration service."""

from __future__ import annotations

import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ch_stand.config import StandConfig, load_config
from ch_stand.credentials import credential_paths, read_credentials

from ch_play.contract import COMPONENTS, canonical_hash, validate_capabilities
from ch_play.manifest import ExperimentManifest, ManifestError, load_manifest
from ch_play.report import compare_reports, inspect_report
from ch_play.runner import (
    ComponentCancelledError,
    ComponentInvocation,
    ComponentRunner,
    terminate_recorded_process,
)
from ch_play.state import (
    RUN_STATE_SCHEMA_VERSION,
    TERMINAL_STATES,
    append_event,
    process_start_ticks,
    read_events,
    read_state,
    recorded_process_is_alive,
    utc_now,
    write_json,
    write_state,
    write_text,
)

_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
_REQUIRED_COMMANDS = {
    "ch_stand": {"active", "validate", "plan", "up", "apply", "down"},
    "ch_workload": {"validate", "plan", "install", "run"},
    "ch_diag": {"validate", "explain-plan", "snapshots", "summarize"},
}


class ChPlayError(RuntimeError):
    """A safe high-level experiment operation could not be completed."""


class ChPlayService:
    def __init__(self, runner: ComponentRunner | None = None) -> None:
        self.runner = runner or ComponentRunner()

    def _invoke(
        self,
        component: str,
        arguments: tuple[str, ...],
        request_id: str,
        *,
        cwd: Path | None = None,
        environment: dict[str, str] | None = None,
        timeout_seconds: float = 600,
        cancel_path: Path | None = None,
        active_process_path: Path | None = None,
    ) -> dict[str, Any]:
        return self.runner.run(
            ComponentInvocation(
                component=component,
                arguments=arguments,
                request_id=request_id,
                cwd=cwd,
                environment=environment,
                timeout_seconds=timeout_seconds,
                cancel_path=cancel_path,
                active_process_path=active_process_path,
            )
        )

    @staticmethod
    def _require_status(
        response: dict[str, Any],
        allowed: set[str],
        operation: str,
    ) -> dict[str, Any]:
        if response["status"] not in allowed:
            error = response.get("error") or {}
            detail = error.get("message") or f"component status is {response['status']}"
            raise ChPlayError(f"{operation} failed: {detail}")
        return response

    def component_capabilities(self, component: str | None = None) -> dict[str, Any]:
        if component is not None and component not in COMPONENTS:
            raise ChPlayError(f"unknown component: {component}")
        names = [component] if component else sorted(COMPONENTS)
        result: dict[str, Any] = {}
        for name in names:
            response = self._invoke(
                name,
                ("--component-capabilities",),
                f"capabilities-{name}",
            )
            self._require_status(response, {"succeeded"}, f"{name} capabilities")
            result[name] = validate_capabilities(
                response["result"],
                expected_component=name,
                required_commands=_REQUIRED_COMMANDS[name],
            )
        return {
            "schema_version": "ch_play/component-set-v1",
            "components": result,
        }

    @staticmethod
    def _stand_config(manifest: ExperimentManifest) -> StandConfig:
        return load_config(
            manifest.stand.config,
            project_directory=manifest.stand.project,
        )

    @staticmethod
    def _profile_arguments(profiles: tuple[str, ...]) -> list[str]:
        result: list[str] = []
        for profile in profiles:
            result.extend(("--profile", profile))
        return result

    def _workload_common_arguments(
        self,
        manifest: ExperimentManifest,
        config: StandConfig,
    ) -> list[str]:
        node = config.nodes[0]
        credentials = credential_paths(config.project_directory)
        arguments = [
            "--root",
            str(manifest.workload.project),
            "--host",
            "127.0.0.1",
            "--port",
            str(node.http_port),
            "--user",
            config.clickhouse.user,
            "--password-file",
            str(credentials.database),
            "--database",
            manifest.workload.database,
            "--cluster",
            config.clickhouse.cluster_name,
            "--scale",
            str(manifest.workload.scale),
            "--seed",
            str(manifest.workload.seed),
            "--duration",
            str(manifest.workload.duration_seconds),
        ]
        if manifest.workload.workers is not None:
            arguments.extend(("--workers", str(manifest.workload.workers)))
        if not manifest.workload.resource_monitor:
            arguments.append("--no-resource-monitor")
        arguments.extend(self._profile_arguments(manifest.workload.profiles))
        return arguments

    def _workload_plan_arguments(
        self,
        manifest: ExperimentManifest,
        config: StandConfig,
        operation: str,
    ) -> tuple[str, ...]:
        arguments = ["plan", "--operation", operation]
        arguments.extend(self._workload_common_arguments(manifest, config))
        if operation == "install" and manifest.workload.recreate:
            arguments.append("--recreate")
        return tuple(arguments)

    def _validate_components(
        self,
        manifest: ExperimentManifest,
        config: StandConfig,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        capabilities = self.component_capabilities()
        stand_response = self._invoke(
            "ch_stand",
            ("-c", str(manifest.stand.config), "validate"),
            f"{manifest.experiment_id}-validate-stand",
            cwd=manifest.stand.project,
        )
        self._require_status(stand_response, {"succeeded"}, "stand validation")
        workload_arguments = (
            "validate",
            "--root",
            str(manifest.workload.project),
            *self._profile_arguments(manifest.workload.profiles),
        )
        workload_response = self._invoke(
            "ch_workload",
            workload_arguments,
            f"{manifest.experiment_id}-validate-workload",
        )
        self._require_status(workload_response, {"succeeded"}, "workload validation")
        diag_response = self._invoke(
            "ch_diag",
            ("validate",),
            f"{manifest.experiment_id}-validate-diag",
        )
        self._require_status(diag_response, {"succeeded"}, "diagnostic content validation")

        expected_topology = {
            "shards": config.topology.shards,
            "replicas": config.topology.replicas,
        }
        for profile in workload_response["result"].get("profiles", []):
            required = profile.get("topology")
            if required != expected_topology:
                raise ManifestError(
                    f"profile {profile.get('name')} requires topology {required}, "
                    f"but the stand provides {expected_topology}"
                )
        return capabilities, workload_response

    def validate_experiment(self, manifest_path: str | Path) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        config = self._stand_config(manifest)
        capabilities, workload_response = self._validate_components(manifest, config)
        return {
            "schema_version": "ch_play/validation-v1",
            "valid": True,
            "manifest": str(manifest.source),
            "manifest_hash": manifest.document_hash,
            "experiment_id": manifest.experiment_id,
            "stand": {
                "config_hash": config.config_hash,
                "clickhouse_version": config.clickhouse.version,
                "cluster": config.clickhouse.cluster_name,
                "topology": {
                    "shards": config.topology.shards,
                    "replicas": config.topology.replicas,
                    "nodes": config.topology.node_count,
                },
            },
            "profiles": workload_response["result"]["profiles"],
            "components": {
                name: value["component_version"]
                for name, value in capabilities["components"].items()
            },
        }

    def plan_experiment(self, manifest_path: str | Path) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        config = self._stand_config(manifest)
        capabilities, _workload_validation = self._validate_components(manifest, config)
        active_response = self._invoke(
            "ch_stand",
            ("active",),
            f"{manifest.experiment_id}-plan-active-lease",
        )
        self._require_status(
            active_response,
            {"succeeded", "partial"},
            "active stand lease discovery",
        )
        stand_response = self._invoke(
            "ch_stand",
            ("-c", str(manifest.stand.config), "plan"),
            f"{manifest.experiment_id}-plan-stand",
            cwd=manifest.stand.project,
        )
        self._require_status(
            stand_response,
            {"succeeded", "blocked"},
            "stand planning",
        )
        install_response = self._invoke(
            "ch_workload",
            self._workload_plan_arguments(manifest, config, "install"),
            f"{manifest.experiment_id}-plan-install",
        )
        self._require_status(install_response, {"planned"}, "workload install planning")
        run_response = self._invoke(
            "ch_workload",
            self._workload_plan_arguments(manifest, config, "run"),
            f"{manifest.experiment_id}-plan-run",
        )
        self._require_status(run_response, {"planned"}, "workload run planning")
        diagnostic_response = self._invoke(
            "ch_diag",
            (
                "explain-plan",
                "--ch-version",
                config.clickhouse.version,
                "--run-mode",
                "snapshots",
                "--collection-mode",
                manifest.diagnostics.collection_mode,
                "--target-scope",
                manifest.diagnostics.target_scope,
            ),
            f"{manifest.experiment_id}-plan-diag",
        )
        self._require_status(diagnostic_response, {"succeeded"}, "diagnostic planning")
        stand_plan = stand_response["result"]
        active_lease = active_response["result"]
        lease_conflict = bool(
            active_lease.get("active") and active_lease.get("instance_id") != config.instance_id
        )
        plan = {
            "schema_version": "ch_play/plan-v1",
            "manifest": str(manifest.source),
            "manifest_hash": manifest.document_hash,
            "experiment_id": manifest.experiment_id,
            "artifact_root": str(manifest.artifact_root),
            "components": {
                name: value["component_version"]
                for name, value in capabilities["components"].items()
            },
            "stand": {
                "config_hash": config.config_hash,
                "version": config.clickhouse.version,
                "cluster": config.clickhouse.cluster_name,
                "topology": {
                    "shards": config.topology.shards,
                    "replicas": config.topology.replicas,
                    "nodes": config.topology.node_count,
                },
                "component_plan": stand_plan,
                "active_lease": active_lease,
                "lease_conflict": lease_conflict,
            },
            "workload": {
                "install": manifest.workload.install,
                "install_plan": install_response["result"],
                "run_plan": run_response["result"],
            },
            "diagnostics": {
                "duration_seconds": manifest.workload.duration_seconds,
                "interval_seconds": manifest.diagnostics.interval_seconds,
                "report_name": manifest.diagnostics.report_name,
                "component_plan": diagnostic_response["result"],
            },
            "steps": [
                "activate stand",
                *(["install workload profiles"] if manifest.workload.install else []),
                "run workload and diagnostic snapshots concurrently",
                "retain stand until explicit teardown",
            ],
            "executable": stand_response["status"] != "blocked" and not lease_conflict,
        }
        plan["plan_hash"] = canonical_hash(plan)
        return plan

    @staticmethod
    def _run_directory(manifest: ExperimentManifest, run_id: str) -> Path:
        if not _RUN_ID_RE.fullmatch(run_id):
            raise ChPlayError(f"run_id must match {_RUN_ID_RE.pattern}")
        root = manifest.artifact_root.resolve()
        run_directory = (root / run_id).resolve()
        if root not in run_directory.parents:
            raise ChPlayError("run directory escaped artifact_root")
        return run_directory

    @staticmethod
    def _state_document(
        manifest: ExperimentManifest,
        plan: dict[str, Any],
        run_id: str,
        *,
        execution_mode: str,
    ) -> dict[str, Any]:
        timestamp = utc_now()
        return {
            "schema_version": RUN_STATE_SCHEMA_VERSION,
            "experiment_id": manifest.experiment_id,
            "run_id": run_id,
            "state": "queued",
            "current_step": "queued",
            "execution_mode": execution_mode,
            "manifest": str(manifest.source),
            "manifest_hash": manifest.document_hash,
            "plan_hash": plan["plan_hash"],
            "plan": plan,
            "component_versions": plan["components"],
            "artifacts": [],
            "warnings": [],
            "error": None,
            "created_at": timestamp,
            "updated_at": timestamp,
        }

    @staticmethod
    def _transition(
        run_directory: Path,
        state: dict[str, Any],
        value: str,
        *,
        step: str,
        event_type: str = "state_changed",
        data: dict[str, Any] | None = None,
    ) -> None:
        state["state"] = value
        state["current_step"] = step
        write_state(run_directory / "state.json", state)
        append_event(
            run_directory / "events.jsonl",
            run_id=state["run_id"],
            event_type=event_type,
            state=value,
            step=step,
            data=data,
        )

    def _ensure_stand(
        self,
        manifest: ExperimentManifest,
        run_directory: Path,
        cancel_path: Path,
    ) -> dict[str, Any]:
        common = ("-c", str(manifest.stand.config))
        current = self._invoke(
            "ch_stand",
            (*common, "plan"),
            f"{run_directory.name}-stand-plan",
            cwd=manifest.stand.project,
            timeout_seconds=manifest.stand.timeout_seconds,
            cancel_path=cancel_path,
            active_process_path=run_directory / "active-stand.json",
        )
        self._require_status(current, {"succeeded", "blocked"}, "stand planning")
        if current["status"] == "blocked":
            raise ChPlayError("stand plan is blocked: " + current["result"].get("reason", ""))
        action = current["result"]["required_action"]
        if action == "restart":
            arguments = (
                *common,
                "apply",
                "--restart",
                "--plan-hash",
                current["result"]["plan_hash"],
                "--timeout",
                str(manifest.stand.timeout_seconds),
            )
        else:
            arguments = (
                *common,
                "up",
                "--timeout",
                str(manifest.stand.timeout_seconds),
            )
        response = self._invoke(
            "ch_stand",
            arguments,
            f"{run_directory.name}-stand-activate",
            cwd=manifest.stand.project,
            timeout_seconds=manifest.stand.timeout_seconds + 60,
            cancel_path=cancel_path,
            active_process_path=run_directory / "active-stand.json",
        )
        self._require_status(response, {"succeeded"}, "stand activation")
        return response

    @staticmethod
    def _capture_ssh_host_key(config: StandConfig, output: Path) -> None:
        node = config.nodes[0]
        try:
            completed = subprocess.run(
                ["ssh-keyscan", "-p", str(node.ssh_port), "127.0.0.1"],
                text=True,
                capture_output=True,
                check=False,
                timeout=15,
            )
        except FileNotFoundError as exc:
            raise ChPlayError("ssh-keyscan is required for remote diagnostics") from exc
        if completed.returncode != 0 or not completed.stdout.strip():
            detail = completed.stderr.strip()[-300:]
            raise ChPlayError(
                "cannot capture stand SSH host key" + (f": {detail}" if detail else "")
            )
        write_text(output, completed.stdout, mode=0o600)

    def _run_workload_and_diagnostics(
        self,
        manifest: ExperimentManifest,
        config: StandConfig,
        plan: dict[str, Any],
        run_directory: Path,
        cancel_path: Path,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        credentials = read_credentials(
            config.project_directory,
            expected_user=config.clickhouse.user,
        )
        workload_arguments = ["run", *self._workload_common_arguments(manifest, config)]
        workload_arguments.extend(("--plan-hash", plan["workload"]["run_plan"]["plan_hash"]))
        report_json = run_directory / f"{manifest.diagnostics.report_name}.json"
        report_html = run_directory / f"{manifest.diagnostics.report_name}.html"
        node = config.nodes[0]
        diagnostic_arguments = [
            "snapshots",
            "--host",
            "127.0.0.1",
            "--port",
            str(node.native_port),
            "--database",
            manifest.workload.database,
            "--user",
            config.clickhouse.user,
            "--password-env",
            "CH_DIAG_PASSWORD",
            "--collection-mode",
            manifest.diagnostics.collection_mode,
            "--target-scope",
            manifest.diagnostics.target_scope,
            "--cluster-name",
            config.clickhouse.cluster_name,
            "--duration",
            str(manifest.workload.duration_seconds),
            "--interval",
            str(manifest.diagnostics.interval_seconds),
            "--out-dir",
            str(run_directory),
            "--json-out",
            str(report_json),
            "--html-out",
            str(report_html),
            "--log-file",
            str(run_directory / "ch_diag.log"),
        ]
        if manifest.diagnostics.collection_mode == "remote":
            known_hosts = run_directory / "ssh_known_hosts"
            self._capture_ssh_host_key(config, known_hosts)
            diagnostic_arguments.extend(
                (
                    "--ssh-host",
                    "127.0.0.1",
                    "--ssh-port",
                    str(node.ssh_port),
                    "--ssh-user",
                    "root",
                    "--ssh-key",
                    str(credentials.ssh_private),
                    "--ssh-known-hosts",
                    str(known_hosts),
                )
            )
        timeout = manifest.workload.duration_seconds + 600
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="ch-play") as executor:
            workload_future = executor.submit(
                self._invoke,
                "ch_workload",
                tuple(workload_arguments),
                f"{run_directory.name}-workload",
                timeout_seconds=timeout,
                cancel_path=cancel_path,
                active_process_path=run_directory / "active-workload.json",
            )
            diagnostic_future = executor.submit(
                self._invoke,
                "ch_diag",
                tuple(diagnostic_arguments),
                f"{run_directory.name}-diag",
                environment={"CH_DIAG_PASSWORD": credentials.password},
                timeout_seconds=timeout,
                cancel_path=cancel_path,
                active_process_path=run_directory / "active-diag.json",
            )
            return workload_future.result(), diagnostic_future.result()

    def _execute(
        self,
        manifest_path: str | Path,
        *,
        plan_hash: str,
        run_id: str,
        queued: bool,
    ) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        plan = self.plan_experiment(manifest.source)
        if plan["plan_hash"] != plan_hash:
            raise ChPlayError(
                f"stale plan: expected {plan_hash}, current plan is {plan['plan_hash']}"
            )
        if not plan["executable"]:
            raise ChPlayError("the reviewed stand plan is blocked")
        run_directory = self._run_directory(manifest, run_id)
        state_path = run_directory / "state.json"
        if queued:
            state = read_state(state_path)
            if state.get("state") != "queued" or state.get("plan_hash") != plan_hash:
                raise ChPlayError("detached run is not bound to the reviewed queued state")
        else:
            try:
                run_directory.mkdir(parents=True, exist_ok=False)
            except FileExistsError as exc:
                raise ChPlayError(f"run already exists: {run_directory}") from exc
            state = self._state_document(
                manifest,
                plan,
                run_id,
                execution_mode="synchronous",
            )
            write_state(state_path, state)
            append_event(
                run_directory / "events.jsonl",
                run_id=run_id,
                event_type="run_queued",
                state="queued",
                step="queued",
            )
        cancel_path = run_directory / "cancel.json"
        try:
            self._transition(run_directory, state, "running", step="activate_stand")
            stand_response = self._ensure_stand(manifest, run_directory, cancel_path)
            config = self._stand_config(manifest)
            state["stand"] = stand_response["result"]
            if manifest.workload.install:
                self._transition(run_directory, state, "running", step="install_workload")
                install_arguments = [
                    "install",
                    *self._workload_common_arguments(manifest, config),
                    "--plan-hash",
                    plan["workload"]["install_plan"]["plan_hash"],
                ]
                if manifest.workload.recreate:
                    install_arguments.append("--recreate")
                install_response = self._invoke(
                    "ch_workload",
                    tuple(install_arguments),
                    f"{run_id}-install",
                    timeout_seconds=manifest.stand.timeout_seconds + 600,
                    cancel_path=cancel_path,
                    active_process_path=run_directory / "active-install.json",
                )
                self._require_status(
                    install_response,
                    {"succeeded"},
                    "workload installation",
                )
                state["workload_install"] = install_response["result"]
            self._transition(
                run_directory,
                state,
                "running",
                step="workload_with_diagnostics",
            )
            workload_response, diagnostic_response = self._run_workload_and_diagnostics(
                manifest,
                config,
                plan,
                run_directory,
                cancel_path,
            )
            self._require_status(workload_response, {"succeeded"}, "workload execution")
            self._require_status(
                diagnostic_response,
                {"succeeded", "partial"},
                "diagnostic collection",
            )
            state["workload"] = workload_response["result"]
            state["diagnostics"] = diagnostic_response["result"]
            state["artifacts"] = diagnostic_response["artifacts"]
            state["warnings"] = [
                *workload_response["warnings"],
                *diagnostic_response["warnings"],
            ]
            final_state = "partial" if diagnostic_response["status"] == "partial" else "succeeded"
            self._transition(
                run_directory,
                state,
                final_state,
                step="complete",
                event_type="run_completed",
            )
        except ComponentCancelledError as exc:
            state["error"] = {"code": "cancelled", "message": str(exc)}
            self._transition(
                run_directory,
                state,
                "cancelled",
                step="cancelled",
                event_type="run_cancelled",
            )
        except BaseException as exc:
            if cancel_path.exists():
                state["error"] = {"code": "cancelled", "message": "cancellation requested"}
                final_state = "cancelled"
                event_type = "run_cancelled"
            else:
                state["error"] = {"code": "execution_error", "message": str(exc)}
                final_state = "failed"
                event_type = "run_failed"
            self._transition(
                run_directory,
                state,
                final_state,
                step=final_state,
                event_type=event_type,
            )
        return read_state(state_path)

    def run_experiment(
        self,
        manifest_path: str | Path,
        *,
        plan_hash: str,
        run_id: str,
    ) -> dict[str, Any]:
        return self._execute(
            manifest_path,
            plan_hash=plan_hash,
            run_id=run_id,
            queued=False,
        )

    def start_experiment(
        self,
        manifest_path: str | Path,
        *,
        plan_hash: str,
        run_id: str,
    ) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        plan = self.plan_experiment(manifest.source)
        if plan["plan_hash"] != plan_hash:
            raise ChPlayError(
                f"stale plan: expected {plan_hash}, current plan is {plan['plan_hash']}"
            )
        if not plan["executable"]:
            raise ChPlayError("the reviewed stand plan is blocked")
        run_directory = self._run_directory(manifest, run_id)
        try:
            run_directory.mkdir(parents=True, exist_ok=False)
        except FileExistsError as exc:
            raise ChPlayError(f"run already exists: {run_directory}") from exc
        state = self._state_document(manifest, plan, run_id, execution_mode="detached")
        write_state(run_directory / "state.json", state)
        append_event(
            run_directory / "events.jsonl",
            run_id=run_id,
            event_type="run_queued",
            state="queued",
            step="queued",
        )
        log_path = run_directory / "worker.log"
        with log_path.open("a", encoding="utf-8") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "ch_play.worker",
                    str(manifest.source),
                    plan_hash,
                    run_id,
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        worker = {
            "schema_version": "ch_play/worker-v1",
            "pid": process.pid,
            "process_start_ticks": process_start_ticks(process.pid),
            "started_at": utc_now(),
        }
        write_json(run_directory / "worker.json", worker)
        state["worker"] = worker
        state["worker_log"] = str(log_path)
        write_state(run_directory / "state.json", state)
        return state

    def execute_queued(
        self,
        manifest_path: str | Path,
        *,
        plan_hash: str,
        run_id: str,
    ) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        run_directory = self._run_directory(manifest, run_id)
        worker_path = run_directory / "worker.json"
        for _attempt in range(100):
            if worker_path.is_file():
                break
            import time

            time.sleep(0.05)
        if not worker_path.is_file():
            raise ChPlayError("detached worker identity was not recorded")
        return self._execute(
            manifest.source,
            plan_hash=plan_hash,
            run_id=run_id,
            queued=True,
        )

    def experiment_status(self, manifest_path: str | Path, run_id: str) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        run_directory = self._run_directory(manifest, run_id)
        state_path = run_directory / "state.json"
        state = read_state(state_path)
        if state.get("state") == "not_found":
            return state
        if state.get("execution_mode") == "detached" and state.get("state") not in TERMINAL_STATES:
            worker = read_state(run_directory / "worker.json")
            if not recorded_process_is_alive(worker):
                state["state"] = "interrupted"
                state["current_step"] = "worker_lost"
                state["error"] = {
                    "code": "worker_lost",
                    "message": "detached worker is no longer running",
                }
                write_state(state_path, state)
                append_event(
                    run_directory / "events.jsonl",
                    run_id=run_id,
                    event_type="worker_lost",
                    state="interrupted",
                    step="worker_lost",
                )
        return state

    def experiment_events(
        self,
        manifest_path: str | Path,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int = 1000,
    ) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        run_directory = self._run_directory(manifest, run_id)
        result = read_events(
            run_directory / "events.jsonl",
            after_sequence=after_sequence,
            limit=limit,
        )
        result["run_id"] = run_id
        return result

    def cancel_experiment(
        self,
        manifest_path: str | Path,
        run_id: str,
        *,
        reason: str | None = None,
    ) -> dict[str, Any]:
        manifest = load_manifest(manifest_path)
        run_directory = self._run_directory(manifest, run_id)
        state = read_state(run_directory / "state.json")
        if state.get("state") == "not_found" or state.get("state") in TERMINAL_STATES:
            return state
        write_json(
            run_directory / "cancel.json",
            {"schema_version": "ch_play/cancel-v1", "requested_at": utc_now(), "reason": reason},
        )
        terminated_components = []
        for name in ("stand", "install", "workload", "diag"):
            if terminate_recorded_process(run_directory / f"active-{name}.json"):
                terminated_components.append(name)
        state["state"] = "cancelling"
        state["current_step"] = "cancellation_requested"
        write_state(run_directory / "state.json", state)
        append_event(
            run_directory / "events.jsonl",
            run_id=run_id,
            event_type="cancellation_requested",
            state="cancelling",
            step="cancellation_requested",
            data={
                **({"reason": reason} if reason else {}),
                "terminated_components": terminated_components,
            },
        )
        return state

    def teardown_experiment(
        self,
        manifest_path: str | Path,
        run_id: str,
        *,
        clear_data: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        if clear_data and not force:
            raise ChPlayError("clear_data requires force=true")
        manifest = load_manifest(manifest_path)
        run_directory = self._run_directory(manifest, run_id)
        state = self.experiment_status(manifest.source, run_id)
        if state.get("state") not in TERMINAL_STATES | {"interrupted"}:
            raise ChPlayError("cannot tear down a running experiment")
        arguments = ["-c", str(manifest.stand.config), "down", "--timeout", "30"]
        if clear_data:
            arguments.extend(("--clear-data", "--force"))
        response = self._invoke(
            "ch_stand",
            tuple(arguments),
            f"{run_id}-teardown",
            cwd=manifest.stand.project,
            timeout_seconds=120,
        )
        self._require_status(response, {"succeeded"}, "stand teardown")
        state["stand_teardown"] = response["result"]
        write_state(run_directory / "state.json", state)
        append_event(
            run_directory / "events.jsonl",
            run_id=run_id,
            event_type="stand_torn_down",
            state=state["state"],
            step="teardown",
            data={"clear_data": clear_data},
        )
        return state

    @staticmethod
    def inspect_diagnostic_report(path: str | Path) -> dict[str, Any]:
        return inspect_report(path)

    @staticmethod
    def compare_diagnostic_reports(
        baseline: str | Path,
        candidate: str | Path,
    ) -> dict[str, Any]:
        return compare_reports(baseline, candidate)
