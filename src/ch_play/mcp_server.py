"""MCP transport exposing only typed high-level ch_play operations."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from mcp.server.fastmcp import FastMCP

from ch_play.service import ChPlayService

mcp = FastMCP(
    "ch_play",
    instructions=(
        "Plan and run reproducible ClickHouse experiments. Always call "
        "validate_experiment and plan_experiment before start_experiment, and pass the "
        "unchanged plan_hash. Observe detached work through status and events. The stand is "
        "retained after collection and is removed only by teardown_experiment."
    ),
    json_response=True,
)


def _service() -> ChPlayService:
    return ChPlayService()


@mcp.tool()
def component_capabilities(component: str | None = None) -> dict[str, Any]:
    """Return installed ch_stand, ch_workload, and ch_diag contracts."""
    return _service().component_capabilities(component)


@mcp.tool()
def validate_experiment(manifest_path: str) -> dict[str, Any]:
    """Validate a manifest and all non-mutating component inputs."""
    return _service().validate_experiment(manifest_path)


@mcp.tool()
def plan_experiment(manifest_path: str) -> dict[str, Any]:
    """Build a read-only plan and return the hash required for execution."""
    return _service().plan_experiment(manifest_path)


@mcp.tool()
def run_experiment(manifest_path: str, plan_hash: str, run_id: str) -> dict[str, Any]:
    """Execute synchronously; prefer start_experiment for MCP clients."""
    return _service().run_experiment(manifest_path, plan_hash=plan_hash, run_id=run_id)


@mcp.tool()
def start_experiment(manifest_path: str, plan_hash: str, run_id: str) -> dict[str, Any]:
    """Start an unchanged plan in a detached durable worker."""
    return _service().start_experiment(manifest_path, plan_hash=plan_hash, run_id=run_id)


@mcp.tool()
def experiment_status(manifest_path: str, run_id: str) -> dict[str, Any]:
    """Read durable state and detect a lost detached worker."""
    return _service().experiment_status(manifest_path, run_id)


@mcp.tool()
def experiment_events(
    manifest_path: str,
    run_id: str,
    after_sequence: int = 0,
    limit: int = 1000,
) -> dict[str, Any]:
    """Read ordered experiment events after a sequence cursor."""
    return _service().experiment_events(
        manifest_path,
        run_id,
        after_sequence=after_sequence,
        limit=limit,
    )


@mcp.tool()
def cancel_experiment(
    manifest_path: str,
    run_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Request cooperative cancellation without targeting unrelated processes."""
    return _service().cancel_experiment(manifest_path, run_id, reason=reason)


@mcp.tool()
def teardown_experiment(
    manifest_path: str,
    run_id: str,
    clear_data: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Remove the retained stand; clearing data additionally requires force."""
    return _service().teardown_experiment(
        manifest_path,
        run_id,
        clear_data=clear_data,
        force=force,
    )


@mcp.tool()
def inspect_diagnostic_report(path: str) -> dict[str, Any]:
    """Validate and summarize one ch_diag JSON artifact."""
    return _service().inspect_diagnostic_report(path)


@mcp.tool()
def compare_diagnostic_reports(baseline: str, candidate: str) -> dict[str, Any]:
    """Compare normalized diagnostics and report comparability mismatches."""
    return _service().compare_diagnostic_reports(baseline, candidate)


@mcp.resource("chplay://experiment-schema")
def experiment_schema() -> str:
    """The strict ch_play/v1 experiment manifest schema."""
    return files("ch_play").joinpath("schema/ch_play-v1.schema.json").read_text(encoding="utf-8")


@mcp.resource("chplay://run-state-schema")
def run_state_schema() -> str:
    """The durable ch_play/run-state-v1 schema."""
    return files("ch_play").joinpath("schema/run-state-v1.schema.json").read_text(encoding="utf-8")


@mcp.resource("chplay://run-event-schema")
def run_event_schema() -> str:
    """The append-only ch_play/run-event-v1 schema."""
    return files("ch_play").joinpath("schema/run-event-v1.schema.json").read_text(encoding="utf-8")


@mcp.resource("chplay://component-contract")
def component_contract() -> str:
    """Machine envelope required from every ClickHouse component."""
    return json.dumps(
        {
            "contract_version": "ch_play/component/v1",
            "capability_schema_version": "ch_play/capabilities/v1",
            "machine_interface": {
                "machine_flag": "--machine",
                "request_id_option": "--request-id",
                "capabilities_option": "--component-capabilities",
            },
            "required_fields": [
                "contract_version",
                "component",
                "component_version",
                "command",
                "request_id",
                "status",
                "result",
                "artifacts",
                "warnings",
                "error",
            ],
        },
        indent=2,
        sort_keys=True,
    )


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
