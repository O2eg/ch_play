from __future__ import annotations

import pytest

from ch_play.contract import (
    CAPABILITY_SCHEMA_VERSION,
    CONTRACT_VERSION,
    EXIT_CODES,
    MACHINE_INTERFACE,
    ContractError,
    canonical_hash,
    validate_capabilities,
    validate_envelope,
)


def test_canonical_hash_is_order_independent() -> None:
    assert canonical_hash({"b": 2, "a": 1}) == canonical_hash({"a": 1, "b": 2})


def test_envelope_requires_exact_fields() -> None:
    value = {
        "contract_version": CONTRACT_VERSION,
        "component": "ch_diag",
        "component_version": "1.0",
        "command": "validate",
        "request_id": "request-1",
        "status": "succeeded",
        "result": {},
        "artifacts": [],
        "warnings": [],
        "error": None,
    }
    assert validate_envelope(value, expected_component="ch_diag") is value
    with pytest.raises(ContractError, match="extra"):
        validate_envelope({**value, "stdout": "unexpected"})


def test_capabilities_require_safe_machine_commands() -> None:
    value = {
        "capability_schema_version": CAPABILITY_SCHEMA_VERSION,
        "contract_version": CONTRACT_VERSION,
        "component": "ch_workload",
        "component_version": "1.0",
        "machine_interface": MACHINE_INTERFACE,
        "commands": {
            "run": {
                "mutates_target": True,
                "machine_output": True,
                "accepts_plan_hash": True,
            }
        },
        "exit_codes": EXIT_CODES,
        "secret_policy": {},
    }
    assert (
        validate_capabilities(
            value,
            expected_component="ch_workload",
            required_commands={"run"},
        )
        is value
    )
    value["commands"]["run"]["machine_output"] = False
    with pytest.raises(ContractError, match="lacks machine output"):
        validate_capabilities(value, expected_component="ch_workload")
