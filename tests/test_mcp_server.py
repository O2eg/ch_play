from __future__ import annotations

import asyncio

from ch_play.mcp_server import mcp


def test_mcp_exposes_only_high_level_operations() -> None:
    tools = asyncio.run(mcp.list_tools())
    names = {tool.name for tool in tools}
    assert names == {
        "component_capabilities",
        "validate_experiment",
        "plan_experiment",
        "run_experiment",
        "start_experiment",
        "experiment_status",
        "experiment_events",
        "cancel_experiment",
        "teardown_experiment",
        "inspect_diagnostic_report",
        "compare_diagnostic_reports",
    }
    assert not {"shell", "sql", "ssh", "docker", "exec"}.intersection(names)


def test_mcp_publishes_contract_resources() -> None:
    resources = asyncio.run(mcp.list_resources())
    assert {str(resource.uri) for resource in resources} == {
        "chplay://component-contract",
        "chplay://experiment-schema",
        "chplay://run-event-schema",
        "chplay://run-state-schema",
    }
