from __future__ import annotations

import json

from ch_diag.cli import main as ch_diag_main
from ch_stand.cli import main as ch_stand_main
from ch_workload.cli import main as ch_workload_main


def test_clickhouse_components_advertise_the_same_machine_contract(capsys) -> None:
    calls = (
        ("ch_stand", ch_stand_main),
        ("ch_workload", ch_workload_main),
        ("ch_diag", ch_diag_main),
    )
    for component, main in calls:
        assert main(["--machine", "--request-id", component, "--component-capabilities"]) == 0
        document = json.loads(capsys.readouterr().out)
        assert document["contract_version"] == "ch_play/component/v1"
        assert document["component"] == component
        assert document["request_id"] == component
        assert document["result"]["capability_schema_version"] == "ch_play/capabilities/v1"
